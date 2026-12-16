"""Offline contract tests. All WeChat requests are intercepted."""
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import requests
from bs4 import BeautifulSoup
from PIL import Image
from imageio_ffmpeg import get_ffmpeg_exe

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from article import Article
from media import Asset, MB, image
from push import main, parse_args
from wechat import WeChat, credentials


def response(payload):
    res = requests.Response()
    res.status_code = 200
    res._content = json.dumps(payload).encode()
    return res


class TestPush(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.file = self.dir / "article.html"
        self.png = (ROOT / "examples/hills.png").read_bytes()
        (self.dir / "图.png").write_bytes(self.png)
        self.file.write_text('<title>预览</title><img src="图.png">', encoding="utf8")
        self.post = self.enter_patch(patch("requests.post"))
        self.enter_patch(patch.dict(os.environ, {}, clear=True))
        self.enter_patch(patch("wechat.ROOT", self.dir))
        self.enter_patch(patch("media.socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")))

    def enter_patch(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            main([str(self.file), *args])
        return json.loads(out.getvalue())

    def test_preview(self):
        self.file.write_text('''<title>预览</title><link rel="stylesheet" href="css/theme.css">
            <script>bad()</script><p onclick="bad()">你好</p>
            <img data-src="图.png"><img src="图.png">''', encoding="utf8")
        (self.dir / "css").mkdir()
        (self.dir / "css/theme.css").write_text(
            ':root{--c:#abc}p{color:var(--c);background:url("../图.png")}img{max-width:70%}', encoding="utf8")
        path = self.dir / "out.html"
        result = self.run_cli("--preview", str(path))
        self.assertEqual(result["images"], 1)
        preview = path.read_text("utf8")
        self.assertNotIn("bad()", preview)
        self.assertIn("#abc", preview)
        self.assertIn("70%", preview)
        self.assertNotIn("100%", preview)
        self.assertEqual(preview.count("data:image/png;base64,"), 3)
        with self.assertRaises(FileExistsError):
            self.run_cli("--preview", str(path))
        self.post.assert_not_called()

    def test_markdown(self):
        self.file = self.file.with_suffix(".md")
        self.file.write_text("# 标题\n\n**段落**\n\n![图](图.png)", encoding="utf8")
        article = Article(parse_args([str(self.file)]))
        self.assertEqual(article.fields["title"], "标题")
        self.assertIn("<strong>段落</strong>", article.template)
        self.assertTrue(article.cover)

    def test_credentials(self):
        with self.assertRaisesRegex(ValueError, "WECHAT_APPID、WECHAT_APPSECRET"):
            self.run_cli("--push")
        env = self.dir / ".env"
        env.write_text("WECHAT_APPID=file\nWECHAT_APPSECRET=test-only")
        self.assertEqual(credentials(), ("file", "test-only"))
        os.environ["WECHAT_APPID"] = "environment"
        with self.assertRaisesRegex(ValueError, "WECHAT_APPSECRET"):
            credentials()
        os.environ["WECHAT_APPSECRET"] = "environment-only"
        self.assertEqual(credentials(), ("environment", "environment-only"))
        self.assertEqual(credentials(env), ("file", "test-only"))
        env.write_text("WECHAT_APPID=file")
        with self.assertRaisesRegex(ValueError, "WECHAT_APPSECRET"):
            credentials(env)
        self.post.assert_not_called()

    def test_check_auth_has_no_side_effects_or_secrets_in_output(self):
        os.environ.update(WECHAT_APPID="wrong-account", WECHAT_APPSECRET="wrong-secret")
        env = self.dir / "account.env"
        env.write_text("WECHAT_APPID=chosen-account\nWECHAT_APPSECRET=chosen-secret")
        self.post.return_value = response({"access_token": "private-token"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            main(["--check-auth", "--env-file", str(env)])
        self.post.assert_called_once()
        call = self.post.call_args
        self.assertTrue(call.args[0].endswith("/stable_token"))
        self.assertEqual(json.loads(call.kwargs["data"])["appid"], "chosen-account")
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertNotRegex(out.getvalue(), "chosen-|private-token|wrong-")

    def test_no_implicit_upload(self):
        for flags in [["--pu"], ["--preview", "x", "--push"], ["--check-auth", "--push"]]:
            with self.assertRaises(SystemExit):
                self.run_cli(*flags)
        self.post.assert_not_called()

    def test_cover_optional_for_preview_only(self):
        self.file.write_text('<h1>Photo <b>Diary</b></h1><p>story</p>')
        result = self.run_cli("--preview", str(self.dir / "preview.html"))
        self.assertEqual(result["title"], "Photo Diary")
        self.assertTrue(any("--cover" in w for w in result["warnings"]))
        with self.assertRaisesRegex(ValueError, "缺少封面"):
            self.run_cli("--push")
        self.post.assert_not_called()

    def test_reused_local_paths_and_anchors(self):
        self.file.write_text('''<h1>标题</h1><a href="#fig">跳转</a>
            <div id="fig" style="background:url(./图.png)"><img src="图.png?v=2">
            <img src="%E5%9B%BE.png"></div>''', encoding="utf8")
        article = Article(parse_args([str(self.file)]))
        self.assertEqual(len(article.assets), 1)
        self.assertIn('id="fig"', article.template)
        self.assertEqual(article.template.count(next(iter(article.assets))), 3)

    def test_image_orientation_and_exif(self):
        buf = io.BytesIO()
        exif = Image.Exif()
        exif[274], exif[315] = 6, "private-author"
        Image.new("RGB", (20, 10)).save(buf, "JPEG", exif=exif)
        photo = image(buf.getvalue(), set())
        with Image.open(io.BytesIO(photo.data)) as result:
            self.assertEqual(result.size, (10, 20))
            self.assertFalse(result.getexif())

    def test_dependency_lists_match(self):
        lines = (ROOT / "scripts/push.py").read_text("utf8").splitlines()
        meta = tomllib.loads("\n".join(line[2:] for line in lines[1:lines.index("# ///")]))
        requirements = (ROOT / "requirements.txt").read_text().splitlines()
        self.assertCountEqual(meta["dependencies"], requirements)

    def test_preflight_errors(self):
        for body, msg in [
            ('<img src="不存在.png">', "不存在.png"),
            ('<img src="../outside.png">', "超出文章目录"),
            ('<img src="https://example.org/test.png">', "allow-remote"),
            ('<img src="data:image/png;base64,YQ==">', "图片"),
            ('<video src="图.png"></video>', "MP4"),
            ('<p>正文</p>', "缺少封面"),
            ("x" * 20000, "2 万字符"),
            ('<a href="https://example.org/?access_token=">link</a>', "敏感参数"),
            ('<a href="https://example.org/?access%5Ftoken=example">link</a>', "敏感参数"),
        ]:
            with self.subTest(msg=msg):
                self.file.write_text("<title>标题</title>" + body, encoding="utf8")
                with self.assertRaisesRegex(ValueError, msg):
                    self.run_cli("--push")
        self.post.assert_not_called()

    def test_conversion_and_base64(self):
        buf = io.BytesIO()
        Image.effect_noise((1600, 1600), 80).save(buf, "BMP")
        asset = image(buf.getvalue(), set())
        self.assertLess(len(asset.data), MB)
        self.assertEqual(asset.ext, "jpg")
        self.file.write_text('<h1>X</h1><img src="data:image/png;base64,' +
                             base64.b64encode(self.png).decode() + '">')
        self.assertEqual(self.run_cli()["images"], 1)

    def make_video(self, size="320x180"):
        path = self.dir / "demo.mp4"
        subprocess.run([get_ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi",
                        "-i", "color=c=blue:size=" + size, "-frames:v", "3",
                        "-c:v", "mpeg4", str(path)], check=True)
        return path.read_bytes()

    def test_full_request_and_filtered_video(self):
        os.environ.update(WECHAT_APPID="test-id", WECHAT_APPSECRET="test-only")
        self.make_video()
        self.file.write_text('''<title>中文标题</title><meta name="author" content="姓名">
            <img src="图.png"><img src="图.png">
            <video title="演示"><source src="unused.webm"><source src="demo.mp4"></video>''', encoding="utf8")
        pic = "https://mmbiz.qpic.cn/test?x=1&y=2"
        video = "https://video.example.org/file?a=b&c=d"
        self.post.side_effect = map(response, [
            {"access_token": "test-only"}, {"media_id": "video"}, {"down_url": video, "vid": "apiv_demo"},
            {"url": "https://mmbiz.qpic.cn/poster"}, {"url": pic},
            {"media_id": "cover"}, {"media_id": "draft"},
            {"news_item": [{"content": f'<img src="{pic}"><p>{video}</p>'}]},
        ])
        result = self.run_cli("--push")
        self.assertEqual(result["media_id"], "draft")
        self.assertEqual(result["videos"][0]["down_url"], video)
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["videos_uploaded"], 1)
        self.assertEqual(result["videos_embedded"], 1)
        self.assertEqual(result["videos_verified"], 0)
        self.assertTrue(any("apiv_demo" in w for w in result["warnings"]))
        calls = self.post.call_args_list
        self.assertEqual([c.args[0].split("cgi-bin/")[1] for c in calls], [
            "stable_token", "material/add_material", "material/get_material",
            "media/uploadimg", "media/uploadimg", "material/add_material", "draft/add", "draft/get"])
        self.assertEqual(calls[1].kwargs["params"]["type"], "video")
        self.assertEqual(json.loads(calls[1].kwargs["data"]["description"])["title"], "演示")
        self.assertEqual(calls[5].kwargs["params"]["type"], "image")
        data = calls[6].kwargs["data"]
        self.assertIn("中文标题".encode(), data)
        article = json.loads(data)["articles"][0]
        self.assertEqual(article["thumb_media_id"], "cover")
        self.assertEqual(article["author"], "姓名")
        doc = BeautifulSoup(article["content"], "html.parser")
        self.assertEqual([img["src"] for img in doc.select("img")], [pic, pic])
        self.assertIsNone(doc.a)
        self.assertNotIn(video, article["content"])
        self.assertEqual(doc.iframe["data-mpvid"], "apiv_demo")
        self.assertEqual(doc.iframe["data-cover"], "https://mmbiz.qpic.cn/poster")
        self.assertIn("action=mpvideo&auto=0&vid=apiv_demo", doc.iframe["data-src"])
        self.assertNotIn("test-only", str(doc))

    def test_serialized_media_requests(self):
        # Exercise requests' real multipart encoder, intercepting just before I/O.
        with patch("requests.post", requests.api.post), patch("requests.Session.send") as send:
            send.side_effect = map(response, [
                {"access_token": "temporary"}, {"url": "https://mmbiz.qpic.cn/photo"},
                {"media_id": "video-id", "vid": "apiv_upload"}, {"down_url": "https://example.org/video"},
            ])
            client = WeChat("test-id", "test-only")
            client.image(Asset(self.png, "png"))
            self.assertEqual(client.video(Asset(b"sample-video", "mp4", "短片"))["vid"], "apiv_upload")
        auth, photo, video, lookup = [call.args[0] for call in send.call_args_list]
        self.assertEqual(auth.url, "https://api.weixin.qq.com/cgi-bin/stable_token")
        self.assertFalse(json.loads(auth.body)["force_refresh"])
        self.assertIn("multipart/form-data", photo.headers["Content-Type"])
        self.assertIn(b'name="media"; filename="image.png"', photo.body)
        self.assertIn(self.png, photo.body)
        self.assertIn("type=video", video.url)
        self.assertIn(b'name="description"', video.body)
        self.assertIn("短片".encode(), video.body)
        self.assertIn(b"Content-Type: video/mp4", video.body)
        self.assertEqual(json.loads(lookup.body), {"media_id": "video-id"})

    def test_invalid_response_is_safe(self):
        res = response({})
        res._content = b"<html>private-details</html>"
        self.post.return_value = res
        with self.assertRaisesRegex(ValueError, "非 JSON") as error:
            WeChat("test-id", "test-only")
        self.assertNotIn("private-details", str(error.exception))

    def test_reuse_and_read_failure(self):
        os.environ.update(WECHAT_APPID="test-id", WECHAT_APPSECRET="test-only")
        self.file.write_text('<h1>T</h1><video data-media-id="existing"></video>')
        self.post.side_effect = [response({"access_token": "test-only"}),
                                 response({"vid": "apiv_a", "cover_url": "https://mmbiz.qpic.cn/1"}),
                                 response({"media_id": "saved"}), requests.Timeout()]
        result = self.run_cli("--push", "--cover-id", "existing-cover")
        self.assertEqual(result["media_id"], "saved")
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["videos_verified"], 0)
        self.assertTrue(any("无需重复推送" in w for w in result["warnings"]))
        self.assertEqual(self.post.call_count, 4)

    def test_api_error_safety(self):
        self.post.return_value = response({"errcode": 40164, "errmsg": "private-value"})
        with self.assertRaisesRegex(ValueError, "40164.*白名单") as err:
            WeChat("test-id", "test-only")
        self.assertNotIn("private-value", str(err.exception))
        self.post.side_effect = [response({"access_token": "test-only"}),
                                 requests.Timeout("private-value")]
        with self.assertRaisesRegex(ValueError, "超时.*避免重复") as err:
            WeChat("test-id", "test-only").draft({})
        self.assertNotIn("private-value", str(err.exception))
        self.assertEqual(self.post.call_count, 3)

    def test_remote_media(self):
        self.file.write_text('<h1>X</h1><img src="https://example.org/photo.png">')
        with patch("media.socket.getaddrinfo", return_value=[(None, None, None, None, ("127.0.0.1", 443))]):
            with self.assertRaisesRegex(ValueError, "内网"):
                self.run_cli("--allow-remote")
        with patch("media.socket.getaddrinfo", return_value=[(None, None, None, None, ("1.1.1.1", 443))]), \
                patch("media.urllib3.HTTPSConnectionPool") as pool:
            get = pool.return_value.__enter__.return_value.urlopen
            res = get.return_value.__enter__.return_value
            res.status = 302
            with self.assertRaisesRegex(ValueError, "302"):
                self.run_cli("--allow-remote")
            res.status = 200
            res.read.return_value = self.png
            self.assertEqual(self.run_cli("--allow-remote")["images"], 1)
            self.assertFalse(get.call_args.kwargs["redirect"])
            self.assertEqual(pool.call_args.kwargs["assert_hostname"], "example.org")
        self.post.assert_not_called()

    def test_video_pending(self):
        os.environ.update(WECHAT_APPID="test-id", WECHAT_APPSECRET="test-only")
        self.file.write_text('<h1>T</h1><video data-media-id="existing"></video>')
        self.post.side_effect = [response({"access_token": "test-only"}), response({"down_url": "https://example.org/file"})]
        with self.assertRaisesRegex(ValueError, "vid.*existing"):
            self.run_cli("--push", "--cover-id", "existing-cover")
        self.assertEqual(self.post.call_count, 2)

    def test_three_existing_videos_missing_covers(self):
        os.environ.update(WECHAT_APPID="test-id", WECHAT_APPSECRET="test-only")
        self.file.write_text('<h1>示例</h1><iframe src="https://example.org"></iframe>' + "".join(
            f'<p>段落{i}</p><video data-media-id="old{i}"></video>' for i in range(3)), encoding="utf8")
        sizes = [(320, 180), (180, 320), (240, 240)]
        clips = [self.make_video(f"{w}x{h}") for w, h in sizes]
        posters = []
        saved = []

        def api(url, **opts):
            if url.endswith("/stable_token"):
                return response({"access_token": "test-only"})
            if url.endswith("/get_material"):
                media_id = json.loads(opts["data"])["media_id"]
                return response({"vid": f"apiv_{media_id}", "cover_url": "",
                                 "down_url": f"http://mpvideo.qpic.cn/{media_id}?sig=temporary"})
            if url.endswith("/uploadimg"):
                with Image.open(io.BytesIO(opts["files"]["media"][1])) as poster:
                    posters.append(poster.size)
                return response({"url": f"https://mmbiz.qpic.cn/{len(posters)}?a=1&b=2"})
            if url.endswith("/draft/add"):
                saved.append(json.loads(opts["data"])["articles"][0]["content"])
                return response({"media_id": "saved-three"})
            if url.endswith("/draft/get"):
                return response({"news_item": [{"content": saved[0]}]})
            self.fail("Unexpected upload or API call")

        self.post.side_effect = api
        with patch("media.download", side_effect=clips) as fetch:
            result = self.run_cli("--push", "--cover-id", "new-article-cover")
        self.assertEqual(fetch.call_count, 3)
        self.assertTrue(all(c.args[0].startswith("https://mpvideo.qpic.cn/") for c in fetch.call_args_list))
        self.assertEqual(posters, sizes)
        self.assertEqual(result["draft_media_id"], "saved-three")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["videos_uploaded"], 0)
        self.assertEqual(result["videos_reused"], 3)
        self.assertEqual(result["videos_embedded"], 3)
        self.assertEqual(result["videos_verified"], 3)
        self.assertEqual(result["mobile_playback"], "pending")
        self.assertTrue(any("已通过" in w and "正文播放" in w for w in result["warnings"]))
        self.assertNotIn("temporary", saved[0])
        self.assertNotIn("example.org", saved[0])
        self.assertNotIn("wxasset-", saved[0])
        doc = BeautifulSoup(saved[0], "html.parser")
        self.assertEqual(len(doc.select("iframe.video_iframe.rich_pages")), 3)
        for i, frame in enumerate(doc.select("iframe")):
            self.assertEqual(frame.find_previous("p").text, f"段落{i}")
            self.assertEqual(frame["data-mpvid"], f"apiv_old{i}")
            self.assertEqual(frame["data-vidtype"], "2")
            self.assertEqual(frame["data-cover"], f"https://mmbiz.qpic.cn/{i+1}?a=1&b=2")
            self.assertAlmostEqual(float(frame["data-ratio"]), sizes[i][0] / sizes[i][1])

    def test_duplicate_slots_and_wrong_id(self):
        os.environ.update(WECHAT_APPID="test-id", WECHAT_APPSECRET="test-only")
        self.file.write_text('<h1>test</h1>' + '<video data-media-id="old"></video>' * 2)
        self.post.side_effect = map(response, [
            {"access_token": "test-only"},
            {"vid": "apiv_old", "cover_url": "https://mmbiz.qpic.cn/1", "width": 360, "height": 640},
            {"media_id": "draft"}, {"news_item": [{"content": "".join(
                f'<iframe class="video_iframe" data-mpvid="apiv_old" src="https://mp.weixin.qq.com/mp/readtemplate?t=pages/video_player_tmpl&amp;action=mpvideo&amp;vid={vid}"></iframe>'
                for vid in ("apiv_old", "wrong"))}]},
        ])
        result = self.run_cli("--push", "--cover-id", "cover")
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["videos_reused"], 1)
        self.assertEqual(result["videos_embedded"], 2)
        self.assertEqual(result["videos_verified"], 1)
        self.assertEqual(self.post.call_count, 4)

    def test_local_video_with_existing_id_and_preview(self):
        os.environ.update(WECHAT_APPID="test-id", WECHAT_APPSECRET="test-only")
        self.make_video("180x320")
        self.file.write_text('<h1>T</h1><video src="demo.mp4" data-media-id="reuse"></video>')
        preview = self.dir / "preview.html"
        result = self.run_cli("--preview", str(preview))
        self.assertTrue(any("公众号后台" in w for w in result["warnings"]))
        self.assertIn("data:video/mp4;base64,", preview.read_text("utf8"))
        self.post.assert_not_called()
        self.post.side_effect = map(response, [
            {"access_token": "test-only"}, {"vid": "apiv_local"},
            {"url": "https://mmbiz.qpic.cn/poster"}, {"media_id": "draft"},
            {"news_item": [{"content": "<p>filtered</p>"}]},
        ])
        result = self.run_cli("--push", "--cover-id", "cover")
        self.assertEqual(result["videos"][0]["height"], 320)
        self.assertEqual(result["videos_uploaded"], 0)
        self.assertEqual(result["videos_verified"], 0)
        self.assertFalse(any(c.args[0].endswith("add_material") for c in self.post.call_args_list))

    def test_missing_or_untrusted_material_source_stops_before_draft(self):
        os.environ.update(WECHAT_APPID="test-id", WECHAT_APPSECRET="test-only")
        self.file.write_text('<h1>T</h1><video data-media-id="old"></video>')
        for url in ("", "https://mpvideo.qpic.cn.example.org/clip.mp4"):
            self.post.reset_mock()
            self.post.side_effect = map(response, [
                {"access_token": "test-only"}, {"vid": "apiv_old", "down_url": url}])
            with self.assertRaisesRegex(ValueError, "本地 MP4.*old"):
                self.run_cli("--push", "--cover-id", "cover")
            self.assertEqual(self.post.call_count, 2)
