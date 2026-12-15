# /// script
# requires-python = ">=3.11.5"
# dependencies = [
#   "beautifulsoup4>=4.12,<5", "css-inline>=0.28,<1", "markdown-it-py>=3,<5",
#   "Pillow>=11.3,<14", "python-dotenv>=1.1,<2", "requests>=2.32.5,<3",
#   "tinycss2>=1.4,<2", "urllib3>=2.5,<3",
# ]
# ///
"""CLI for previewing and uploading one WeChat article."""
import argparse
import json
import sys
from html import escape
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("需要 Python 3.11 或更高版本，请按 README 使用 uv 或升级 Python 环境")

try:
    from bs4 import BeautifulSoup
    from article import Article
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


def push(article, client):
    urls, videos = {}, []
    for marker, asset in article.assets.items():
        if asset.ext == "mp4":
            media_id, url = client.video(asset)
            videos.append({"media_id": media_id, "down_url": url})
            print(f"视频素材已就绪，media_id = {media_id}", file=sys.stderr)
        else:
            url = client.image(asset)
        urls[marker] = url
    content = article.render(urls)
    cover_id = article.cover_id or client.image(article.cover, cover=True)
    if not article.cover_id:
        print(f"封面已上传，可用 --cover-id {cover_id} 复用", file=sys.stderr)
    draft_id = client.draft(dict(article.fields, content=content, thumb_media_id=cover_id))
    print(f"草稿已创建，media_id = {draft_id}，正在回读检查", file=sys.stderr)
    try:
        saved = client.read(draft_id)
        doc = BeautifulSoup(saved, "html.parser")
        links = {a["href"] for a in doc.select("a[href]")}
        images = {img.get("data-src") or img.get("src") for img in doc.select("img")}
        styles = " ".join(t["style"] for t in doc.select("[style]"))
        for marker, url in urls.items():
            video = article.assets[marker].ext == "mp4"
            found = url in links if video else (url in images or url in styles)
            if not found:
                kind = "视频链接" if video else "图片地址"
                article.warnings.add(f"回读未找到原{kind}，微信可能已改写或过滤，请在草稿箱核对")
    except (ValueError, TypeError, LookupError) as error:
        detail = str(error) if isinstance(error, ValueError) else "回读数据格式异常"
        article.warnings.add(f"草稿已创建，{detail}，请在后台核对，无需重复推送")
    return {"status": "已保存到草稿箱", "media_id": draft_id, "thumb_media_id": cover_id,
            "images": [url for k, url in urls.items() if article.assets[k].ext != "mp4"],
            "videos": videos}


def main(argv=None):
    args = parse_args(argv)
    if args.check_auth:
        WeChat(*credentials(args.env_file))
        print(json.dumps({"status": "微信凭证验证通过，未上传素材或创建草稿"}, ensure_ascii=False))
        return
    article = Article(args)
    info = {"title": article.fields["title"]}
    if args.push:
        info.update(push(article, WeChat(*credentials(args.env_file))))
    else:
        count = sum(a.ext == "mp4" for a in article.assets.values())
        status = "预览已生成，未推送" if args.preview else "本地检查通过，未推送"
        info.update(status=status, images=len(article.assets) - count, videos=count)
        if args.preview:
            content = article.render({k: a.preview() for k, a in article.assets.items()}, preview=True)
            with args.preview.open("x", encoding="utf-8") as out:
                out.write('<!doctype html><meta charset="utf-8"><meta name="viewport" '
                          'content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" '
                          'content="default-src \'none\'; img-src data: https://mmbiz.qpic.cn https://mmbiz.qlogo.cn; '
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
