# /// script
# requires-python = ">=3.11.5"
# dependencies = [
#   "imageio-ffmpeg>=0.6,<1",
#   "beautifulsoup4>=4.12,<5", "css-inline>=0.28,<1", "markdown-it-py>=3,<5",
#   "Pillow>=11.3,<14", "python-dotenv>=1.1,<2", "requests>=2.32.5,<3",
#   "tinycss2>=1.4,<2", "urllib3>=2.5,<3",
# ]
# ///
"""CLI for previewing and uploading one WeChat article."""
import argparse
import json
import sys
from collections import Counter
from urllib.parse import parse_qs, urlsplit
from html import escape
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("需要 Python 3.11 或更高版本，请按 README 使用 uv 或升级 Python 环境")

try:
    from bs4 import BeautifulSoup
    from article import Article
    from media import video_frame
    from wechat import WeChat, credentials
except ModuleNotFoundError as error:
    sys.exit(f"缺少依赖 {error.name}，请在 Skill 目录运行 python -m pip install -r requirements.txt")


def parse_args(argv):
    parser = argparse.ArgumentParser(allow_abbrev=False, description="检查公众号文章，只有指定 --push 才会上传并创建草稿")
    parser.add_argument("article", type=Path, nargs="?", help="UTF-8 格式的 HTML 或 Markdown 文件")
    parser.add_argument("--title", help="标题，默认读取 title 或 h1")
    parser.add_argument("--author", help="作者")
    parser.add_argument("--digest", help="摘要")
    parser.add_argument("--source-url", help="阅读原文链接")
    covers = parser.add_mutually_exclusive_group()
    covers.add_argument("--cover", type=Path, help="本地封面路径，相对于命令运行目录")
    covers.add_argument("--cover-id", help="已有永久图片素材 ID")
    parser.add_argument("--asset-root", type=Path, help="允许读取素材的根目录，默认文章所在目录")
    parser.add_argument("--allow-remote", action="store_true", help="允许下载公网 HTTPS 素材直链")
    parser.add_argument("--env-file", type=Path, help="仅使用指定文件中的微信凭证，忽略进程环境变量")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", type=Path, help="生成本地预览 HTML，不覆盖文件")
    mode.add_argument("--push", action="store_true", help="上传素材并新建一篇公众号草稿")
    mode.add_argument("--check-auth", action="store_true", help="联网验证微信凭证，不上传素材、不创建草稿")
    args = parser.parse_args(argv)
    if args.check_auth and args.article:
        parser.error("--check-auth 无需文章，请单独使用，可搭配 --env-file")
    if not args.check_auth and not args.article:
        parser.error("请指定 HTML 或 Markdown 文章路径")
    return args


def prepare_video(asset, client, warnings):
    info = client.video(asset)
    media_id = info["media_id"]
    print(f"已获取视频素材信息，media_id = {media_id}", file=sys.stderr)
    size = asset.size
    if not size and all(str(info.get(k, "")).isdigit() for k in ("width", "height")):
        w, h = int(info["width"]), int(info["height"])
        if 0 < w <= 99999 and 0 < h <= 99999:
            size = w, h
    try:
        if not info["cover_url"] or (not size and asset.data):
            poster, size = video_frame(asset, info["down_url"], warnings)
            if not info["cover_url"]:
                info["cover_url"] = client.image(poster)
    except ValueError as error:
        raise ValueError(f'{error}。请保留视频素材 data-media-id="{media_id}"，避免重复上传') from None
    if not size:
        warnings.add("已有视频缺少尺寸，暂按横屏显示。竖屏可在 video 指定 width 和 height")
        size = 640, 360
    info["width"], info["height"] = size
    return info


def player_id(frame):
    """A matching text string or an unrelated iframe is not a retained player."""
    vid = frame.get("data-mpvid")
    if not vid or frame.get("data-vidtype", "2") != "2":
        return None
    src = frame.get("data-src") or frame.get("src", "")
    try:
        url = urlsplit(src)
    except ValueError:
        return None
    query = parse_qs(url.query)
    if (url.netloc == "mp.weixin.qq.com" and url.path == "/mp/readtemplate"
            and url.scheme in ("", "https", "http") and query.get("vid") == [vid]
            and query.get("action") == ["mpvideo"] and query.get("t") == ["pages/video_player_tmpl"]):
        return vid
    return None


def push(article, client):
    urls, videos = {}, {}
    for marker, asset in article.assets.items():
        if asset.ext == "mp4":
            videos[marker] = prepare_video(asset, client, article.warnings)
        else:
            urls[marker] = client.image(asset)
    content = article.render(urls, videos)
    expected = [videos[k]["vid"] for k in article.video_slots]
    reused = sum(bool(article.assets[k].media_id) for k in videos)
    cover_id = article.cover_id or client.image(article.cover, cover=True)
    if not article.cover_id:
        print(f"封面已上传，可用 --cover-id {cover_id} 复用", file=sys.stderr)
    draft_id = client.draft(dict(article.fields, content=content, thumb_media_id=cover_id))
    print(f"草稿已创建，media_id = {draft_id}，正在回读检查", file=sys.stderr)
    status, verified = "success", 0
    try:
        doc = BeautifulSoup(client.read(draft_id), "html.parser")
        images = {img.get("data-src") or img.get("src") for img in doc.select("img")}
        styles = " ".join(t["style"] for t in doc.select("[style]"))
        if any(url not in images and url not in styles for url in urls.values()):
            article.warnings.add("回读未找到原图片地址，微信可能已改写或过滤，请在草稿箱核对")
            status = "needs_review"
        retained = [player_id(frame) for frame in doc.select("iframe.video_iframe")]
        verified = (Counter(expected) & Counter(retained)).total()
        if retained != expected:
            status = "needs_review"
            missing = list((Counter(expected) - Counter(retained)).elements())
            detail = "缺失或不匹配的 vid 为 " + "、".join(missing) if missing else "播放器数量或顺序发生变化"
            article.warnings.add(f"草稿已创建，播放器核验通过 {verified}/{len(expected)}，{detail}。请检查原草稿，不要自动重推")
    except (ValueError, TypeError, LookupError) as error:
        status = "unverified"
        detail = str(error) if isinstance(error, ValueError) else "回读数据格式异常"
        article.warnings.add(f"草稿已创建，{detail}，请在后台核对，无需重复推送")
    return {"status": status, "draft_media_id": draft_id, "media_id": draft_id,
            "thumb_media_id": cover_id, "images": len(urls), "image_urls": list(urls.values()),
            "videos_uploaded": len(videos) - reused, "videos_reused": reused,
            "videos_embedded": len(expected), "videos_verified": verified,
            "mobile_playback": "pending" if videos else "not_applicable",
            "videos": list(videos.values())}


def main(argv=None):
    args = parse_args(argv)
    if args.check_auth:
        WeChat(*credentials(args.env_file))
        print(json.dumps({"status": "微信凭证验证通过，未上传素材或创建草稿"}, ensure_ascii=False))
        return
    article = Article(args)
    if article.video_slots:
        article.warnings.add(
            "API 上传的视频不能直接用于正文播放。回读只检查播放器标签和 ID。"
            "请在公众号后台手动上传视频，待「已通过」后在草稿编辑器中插入，再用手机微信试播。"
        )
    info = {"title": article.fields["title"]}
    if args.push:
        info.update(push(article, WeChat(*credentials(args.env_file))))
    else:
        count = sum(a.ext == "mp4" for a in article.assets.values())
        status = "预览已生成，未推送" if args.preview else "本地检查通过，未推送"
        info.update(status=status, images=len(article.assets) - count, videos=count)
        if args.preview:
            content = article.render({k: a.preview() for k, a in article.assets.items()
                                      if a.ext != "mp4"}, preview=True)
            with args.preview.open("x", encoding="utf-8") as out:
                out.write('<!doctype html><meta charset="utf-8"><meta name="viewport" '
                          'content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" '
                          'content="default-src \'none\'; img-src data: https://mmbiz.qpic.cn https://mmbiz.qlogo.cn; media-src data:; '
                          'style-src \'unsafe-inline\'"><title>' + escape(info["title"]) +
                          '</title><main style="max-width:677px;margin:auto">' + content + '</main>')
            info["preview"] = str(args.preview)
    info["warnings"] = sorted(article.warnings)
    print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except UnicodeDecodeError:
        sys.exit("错误：文章、样式表和配置文件应使用 UTF-8 编码")
    except FileExistsError:
        sys.exit("错误：预览文件已存在，请更换 --preview 输出路径")
    except FileNotFoundError as error:
        sys.exit(f"错误：找不到文件或目录 {error.filename}，请检查路径")
    except PermissionError as error:
        sys.exit(f"错误：没有权限读写 {error.filename}，请检查文件权限")
    except OSError as error:
        sys.exit(f"错误：无法读写 {error.filename or '文件'}，{error.strerror}")
    except ValueError as error:
        sys.exit(f"错误：{error}")
