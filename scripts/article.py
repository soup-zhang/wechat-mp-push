"""Prepare a single styled article and resolve its media references."""
import html
import re
import secrets
from urllib.parse import urljoin, urlsplit

import css_inline
import tinycss2
from bs4 import BeautifulSoup, Comment
from markdown_it import MarkdownIt

from media import Asset, MB, image, load, local_path
from wechat import check_url

MARKDOWN_STYLE = """
body{font-size:16px;line-height:1.8;color:#272b30;padding:0 8px}
h1,h2,h3{line-height:1.4;color:#164c45} h2{font-size:21px;margin-top:1.6em}
blockquote{margin:16px 0;padding:4px 16px;border-left:3px solid #30806c;background:#f4f8f7}
pre{white-space:pre-wrap;overflow-wrap:anywhere;padding:12px;background:#f5f5f5}
table{border-collapse:collapse} td,th{padding:6px;border:1px solid #ddd}
"""
TAGS = set("section p span h1 h2 h3 h4 h5 h6 blockquote ol ul li hr br pre code strong em b i "
           "u s del ins sup sub small mark a img table thead tbody tfoot tr th td caption colgroup "
           "col figure figcaption dl dt dd ruby rt rp abbr cite q kbd".split())


def player(info):
    """Generate only from resolved WeChat metadata after sanitizing the input."""
    width, height = info["width"], info["height"]
    vid = html.escape(info["vid"], quote=True)
    cover = html.escape(info["cover_url"], quote=True)
    return (
        f'<iframe class="video_iframe rich_pages" data-vidtype="2" data-mpvid="{vid}" '
        f'data-cover="{cover}" data-ratio="{width / height:.8f}" data-w="{width}" '
        f'data-src="https://mp.weixin.qq.com/mp/readtemplate?t=pages/video_player_tmpl'
        f'&amp;action=mpvideo&amp;auto=0&amp;vid={vid}" allowfullscreen="" frameborder="0" '
        f'style="display:block;width:100%;height:auto;aspect-ratio:{width}/{height}"></iframe>'
    )


def css_urls(value, replace):
    """Walk CSS tokens so quoted filenames and multiple background layers work."""
    tokens = tinycss2.parse_component_value_list(value)
    for index, token in enumerate(tokens):
        if token.type == "url":
            src = token.value
        elif token.type == "function" and token.lower_name == "url":
            args = [a for a in token.arguments if a.type not in ("whitespace", "comment")]
            if len(args) != 1 or args[0].type != "string":
                raise ValueError("CSS 图片地址无效，请检查 url()")
            src = args[0].value
        elif token.type == "error":
            raise ValueError("CSS 语法错误，请检查括号与图片地址")
        else:
            if token.type == "function":
                token.arguments = css_urls(tinycss2.serialize(token.arguments), replace)
            elif token.type == "{} block":
                token.content = css_urls(tinycss2.serialize(token.content), replace)
            continue
        escaped = tinycss2.serializer.serialize_string_value(replace(src))
        tokens[index] = tinycss2.parse_component_value_list(f'url("{escaped}")')[0]
    return tokens


def inline(source, base, root, warnings):
    doc = BeautifulSoup(source, "html.parser")
    for link in doc.select("link"):
        if "stylesheet" not in link.get("rel", []):
            link.decompose()
            continue
        href = link.get("href", "")
        if urlsplit(href).scheme or href.startswith("//"):
            raise ValueError("请将外部样式表下载到文章目录后再引用")
        path = local_path(href, base, root)
        if path.suffix.lower() != ".css":
            raise ValueError("本地样式表必须是 .css 文件")
        css = path.read_text("utf-8-sig")
        tag = doc.new_tag("style")
        tag.string = tinycss2.serialize(css_urls(css, lambda s: urljoin(href, s)))
        link.replace_with(tag)
    for tag in doc.select("script, iframe, object, embed, form, audio, svg, canvas, template, noscript, base"):
        warnings.add("已移除脚本或不兼容的嵌入内容，请检查预览")
        tag.decompose()
    for tag in doc.select("style"):
        if re.search(r"@import\b", tag.get_text(), re.I):
            raise ValueError("请将 @import 样式合并进本地 CSS")
        if re.search(r"@media|@keyframes|::?(before|after)", tag.get_text(), re.I):
            warnings.add("媒体查询、动画和伪元素可能无法保留")
    try:
        result = css_inline.inline(str(doc), load_remote_stylesheets=False,
                                   resolve_css_variables=True, minify_css=True)
    except css_inline.InlineError:
        raise ValueError("CSS 内联失败，请检查样式表语法") from None
    return BeautifulSoup(result, "html.parser")


class Article:
    def __init__(self, args):
        path = args.article.resolve()
        self.base = path.parent
        self.root = args.asset_root.resolve() if args.asset_root else self.base
        self.remote = args.allow_remote
        self.warnings = set()
        self.assets = {}
        self.video_slots = []
        self.keys = {}
        self.first = None
        source = path.read_text("utf-8-sig")
        if path.suffix.lower() in (".md", ".markdown"):
            source = f"<style>{MARKDOWN_STYLE}</style>" + MarkdownIt().enable("table").render(source)
        elif path.suffix.lower() not in (".htm", ".html"):
            raise ValueError("文章请使用 UTF-8 编码的 .html 或 .md 文件")
        doc = inline(source, self.base, self.root, self.warnings)

        def meta(name):
            tag = doc.find("meta", attrs={"name": name})
            return tag.get("content", "") if tag else ""

        heading = doc.title if doc.title and doc.title.get_text(strip=True) else doc.h1
        self.fields = {
            "title": (args.title or (heading.get_text() if heading else "")).strip(),
            "author": args.author or meta("author"),
            "digest": args.digest or meta("description"),
        }
        if not self.fields["title"]:
            raise ValueError("缺少标题，请设置 --title 或在文章中添加 <title> 或一级标题")
        for key, label, limit in (("title", "标题", 32), ("author", "作者", 16), ("digest", "摘要", 120)):
            if len(self.fields[key]) > limit:
                raise ValueError(f"{label}超过 {limit} 字，请缩短")
        if args.source_url:
            if len(args.source_url.encode()) > 1024:
                raise ValueError("原文链接不能超过 1 KB")
            self.fields["content_source_url"] = check_url(args.source_url, "原文")
        body = doc.body
        if body is None:
            raise ValueError("找不到正文，请提供包含 body 的 HTML 或文章片段")
        body.name = "section"
        body["style"] = doc.html.get("style", "").rstrip("; ") + ";" + body.get("style", "")
        self.clean(body)
        if not body.get_text(strip=True) and not body.img:
            raise ValueError("正文为空，请检查文章或不支持的标签")
        self.template = str(body)
        self.render({})
        self.cover_id = (args.cover_id or "").strip()
        if args.cover_id is not None and not self.cover_id:
            raise ValueError("--cover-id 不能为空，请填写永久图片素材 ID")
        self.cover = None
        if args.cover:
            self.cover = self.picture(args.cover)
        elif not self.cover_id:
            self.cover = self.first
            if self.cover:
                self.warnings.add("已选用首张上传的正文图片作为封面")
            elif args.preview:
                self.warnings.add("尚未设置封面，推送前请指定 --cover 或 --cover-id")
            else:
                raise ValueError("缺少封面，请用 --cover 指定本地图片，或 --cover-id 指定永久图片素材 ID")

    def picture(self, src):
        return image(load(src, self.remote), self.warnings)

    def register(self, src, title="", media_id=""):
        src = src.strip()
        if not src and not media_id:
            raise ValueError("图片或视频缺少 src，请检查文章")
        parsed = urlsplit(src)
        if not title and parsed.hostname in ("mmbiz.qpic.cn", "mmbiz.qlogo.cn"):
            return check_url("https:" + src if src.startswith("//") else src, "微信图片")
        if src and not parsed.scheme and not parsed.netloc:
            src = local_path(src, self.base, self.root)
        key = (bool(title), media_id, "" if media_id else src)
        if key not in self.keys:
            try:
                if title:
                    data = load(src, self.remote, video=True) if src else b""
                    asset = Asset(data, "mp4", title[:32], media_id)
                else:
                    asset = self.picture(src)
            except ValueError as error:
                label = getattr(src, "name", None) or parsed.hostname or "内嵌素材"
                raise ValueError(f"{label}：{error}") from None
            marker = "wxasset-" + secrets.token_hex(10)
            self.keys[key] = marker
            self.assets[marker] = asset
        return self.keys[key]

    def clean(self, body):
        for comment in body.find_all(string=lambda t: isinstance(t, Comment)):
            comment.extract()
        for tag in body.select("video"):
            sources = tag.select("source[src]")
            mp4 = next((s for s in sources if s.get("type", "").lower().startswith("video/mp4")
                        or urlsplit(s["src"]).path.lower().endswith(".mp4")), None)
            src = tag.get("src") or (mp4 or tag.source or {}).get("src", "")
            title = tag.get("title", "").strip() or self.fields["title"]
            marker = self.register(src, title, tag.get("data-media-id", "").strip())
            if all(re.fullmatch(r"[1-9]\d{0,4}", tag.get(k, "")) for k in ("width", "height")):
                self.assets[marker].size = (int(tag["width"]), int(tag["height"]))
            self.video_slots.append(marker)
            tag.replace_with(marker)
        for tag in body.select("source, style, meta, link, title, input, button"):
            tag.decompose()
        for tag in [body, *body.find_all(True)]:
            if tag.name in ("article", "main", "div", "header", "footer", "aside", "nav", "address"):
                tag.name = "section"
            if tag.name not in TAGS:
                tag.unwrap()
                continue
            style = tag.get("style", "").strip(" ;")
            attrs = {k: v for k, v in tag.attrs.items()
                     if k in ("id", "title", "colspan", "rowspan", "align", "width", "height", "start", "dir")}
            if tag.name == "img":
                ref = self.register(tag.get("data-src") or tag.get("src", ""))
                if not self.first:
                    self.first = self.assets.get(ref)
                attrs.update(src=ref, alt=tag.get("alt", ""))
                if not re.search(r"(?:^|;)\s*max-width\s*:", style, re.I):
                    style += ";max-width:100%"
            if tag.name == "a":
                href = tag.get("href", "")
                if href.startswith("#"):
                    attrs["href"] = href
                elif href.startswith(("https://", "http://")):
                    attrs["href"] = check_url(href, "超链接")
                else:
                    self.warnings.add("已移除非 HTTP(S) 链接地址，保留链接文字")
            if style:
                if re.search(r"position\s*:\s*(fixed|sticky|absolute)|display\s*:\s*(grid|flex)|var\(", style, re.I):
                    self.warnings.add("定位、网格、Flex 或未解析的 CSS 变量可能影响微信排版")
                if re.search(r"expression\s*\(|javascript:|@import|image-set\s*\(", style, re.I):
                    raise ValueError("请移除不兼容的动态 CSS 或 image-set()")
                attrs["style"] = tinycss2.serialize(css_urls(style, self.register)).strip(" ;")
            tag.attrs = attrs

    def render(self, urls, videos=None, preview=False):
        content = self.template
        for marker, url in urls.items():
            content = content.replace(marker, html.escape(url, quote=True))
        for marker in dict.fromkeys(self.video_slots):
            if preview:
                asset = self.assets[marker]
                embed = (f'<video controls style="width:100%" src="{asset.preview()}"></video>'
                         if asset.data else f'<p>微信视频素材 · {html.escape(asset.title)}</p>')
            elif videos is not None:
                embed = player(videos[marker])
            else:
                continue  # Length preflight before resolving media.
            content = content.replace(marker, embed)
        if not preview and (len(content) >= 20000 or len(content.encode()) >= MB):
            raise ValueError(f"转换后正文共 {len(content)} 字符，须少于 2 万字符和 1 MB，请精简文字或重复样式")
        return content
