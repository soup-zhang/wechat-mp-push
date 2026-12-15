"""Read and validate assets before making any calls to WeChat."""
import base64
import io
import ipaddress
import socket
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

import urllib3
from PIL import Image, ImageOps

from wechat import check_url

MB = 1024 * 1024


@dataclass
class Asset:
    data: bytes
    ext: str
    title: str = ""
    media_id: str = ""
    size: tuple[int, int] | None = None

    @property
    def mime(self):
        return {"jpg": "image/jpeg", "png": "image/png", "mp4": "video/mp4"}[self.ext]

    def preview(self):
        return f"data:{self.mime};base64," + base64.b64encode(self.data).decode()


def download(src, limit):
    # Pin the validated public address while retaining TLS verification for the host.
    u = urlsplit(check_url(src, "素材"))
    if u.scheme != "https" or u.port not in (None, 443):
        raise ValueError("远程素材仅支持 HTTPS 默认端口，请下载到本地再引用")
    try:
        ip = socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)[0][4][0]
        address = ipaddress.ip_address(ip)
        if not address.is_global or address.is_multicast:
            raise ValueError("远程素材禁止使用内网或保留地址")
        with urllib3.HTTPSConnectionPool(ip, server_hostname=u.hostname, assert_hostname=u.hostname,
                                         cert_reqs="CERT_REQUIRED", timeout=15) as pool:
            target = u.path or "/"
            if u.query:
                target += "?" + u.query
            with pool.urlopen("GET", target, headers={"Host": u.hostname}, redirect=False,
                              retries=False, preload_content=False, decode_content=False) as res:
                if res.status != 200:
                    raise ValueError(f"下载 {u.hostname} 返回 HTTP {res.status}，请使用直链或本地文件")
                return res.read(limit + 1)
    except (urllib3.exceptions.HTTPError, OSError):
        raise ValueError(f"无法下载 {u.hostname} 的素材，请检查网络或改用本地文件") from None


def local_path(src, base, root):
    u = urlsplit(src)
    if u.scheme or u.netloc or not u.path:
        raise ValueError("请使用文章目录中的相对文件路径")
    path = (base / unquote(u.path)).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"素材 {path.name} 超出文章目录，请移入目录或指定 --asset-root")
    if not path.is_file():
        raise ValueError(f"找不到文件 {path}")
    return path


def load(src, remote, video=False):
    limit = (10 if video else 32) * MB
    if isinstance(src, Path):
        if not src.is_file():
            raise ValueError(f"找不到文件 {src}")
        with src.open("rb") as f:
            data = f.read(limit + 1)
    elif src.startswith("data:image/") and not video:
        header, _, data = src.partition(",")
        if not header.endswith(";base64"):
            raise ValueError("内嵌图片必须是 Base64 格式")
        try:
            data = base64.b64decode("".join(data.split()), validate=True)
        except ValueError:
            raise ValueError("内嵌图片 Base64 数据无效") from None
    elif src.startswith(("http:", "https:", "//")):
        if not remote:
            raise ValueError("发现网络素材，请下载到本地，或确认来源后使用 --allow-remote")
        data = download("https:" + src if src.startswith("//") else src, limit)
    else:
        raise ValueError("请使用本地文件、HTTPS 直链或 Base64 图片")
    if len(data) > limit:
        raise ValueError("MP4 超过 10 MB，请先压缩" if video else "图片超过本地处理上限 32 MB，请先缩小")
    if video and (len(data) < 24 or data[4:8] != b"ftyp" or data[8:12] in (b"qt  ", b"avif", b"heic")
                  or b"moov" not in data or b"mdat" not in data or b"vide" not in data):
        raise ValueError("视频需要有效的 MP4 文件，请检查格式或重新导出")
    return data


def video_frame(asset, down_url, warnings):
    """Decode a display-oriented frame, including for MP4s with trailing metadata."""
    data = asset.data
    if not data:
        host = urlsplit(down_url).hostname or ""
        if not host.endswith((".qpic.cn", ".qq.com", ".weixin.com", ".wechat.com", ".gtimg.com")):
            raise ValueError("缺少可下载的微信视频，请在保留 data-media-id 的同时用 src 指定本地 MP4")
        # Only fetch a URL returned by the authenticated material API, never article HTML.
        data = load(urlsplit(down_url)._replace(scheme="https").geturl(), True, video=True)
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        ffmpeg = get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        ffmpeg = "ffmpeg"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "video.mp4"
            path.write_bytes(data)
            frame = subprocess.run([
                ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                "-f", "mov", "-i", str(path), "-map", "0:V:0", "-frames:v", "1",
                "-vf", "scale='min(iw,1280)':'min(ih,1280)':force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-c:v", "mjpeg", "-q:v", "2", "-f", "image2pipe", "pipe:1",
            ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True).stdout
    except FileNotFoundError:
        raise ValueError("无法抽帧，请安装 imageio-ffmpeg 或系统 FFmpeg") from None
    except (subprocess.SubprocessError, OSError):
        raise ValueError("视频抽帧失败，请检查 MP4 是否可播放或重新导出") from None
    if not frame:
        raise ValueError("视频没有可解码的画面，请检查 MP4 视频轨道")
    poster = image(frame, warnings)
    with Image.open(io.BytesIO(frame)) as im:
        return poster, im.size


def image(data, warn):
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "BMP", "GIF", "AVIF", "TIFF")) as im:
            if im.width * im.height > 40_000_000:
                raise ValueError("图片超过 4000 万像素，请缩小尺寸")
            if getattr(im, "is_animated", False):
                raise ValueError("正文不支持动图，请改用静态图片或 MP4")
            im.load()
            if im.format in ("JPEG", "PNG") and len(data) < MB and not im.getexif():
                return Asset(data, "jpg" if im.format == "JPEG" else "png")
            im = ImageOps.exif_transpose(im)
            alpha = im.has_transparency_data
            im = im.convert("RGBA" if alpha else "RGB")
            im.info.clear()
    except (OSError, Image.DecompressionBombError, SyntaxError):
        raise ValueError("无法读取图片，请检查是否损坏或改用 JPG、PNG") from None
    warn.add("已将图片转码或缩小至 1 MB 以下，请检查清晰度")
    while True:
        buf = io.BytesIO()
        ext = "png" if alpha else "jpg"
        im.save(buf, "PNG" if alpha else "JPEG", quality=88, optimize=True)
        if buf.tell() < MB:
            return Asset(buf.getvalue(), ext)
        im.thumbnail((max(1, im.width * 3 // 4), max(1, im.height * 3 // 4)))
