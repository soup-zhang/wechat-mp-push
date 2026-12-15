"""Minimal WeChat Official Account client. Never expose request URLs or raw errors."""
import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import requests
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
ERRORS = {
    -1: "微信系统繁忙，请稍后重试",
    40001: "AppSecret 错误或凭证无效，请核对公众号的 AppID 和 AppSecret",
    40004: "素材类型不正确",
    40005: "文件格式不受支持，请检查图片或视频格式",
    40006: "素材大小超出限制，请压缩后重试",
    40007: "素材 ID 无效，请检查是否属于当前公众号",
    40009: "图片过大，请缩小尺寸或压缩图片",
    40013: "AppID 无效，请检查 WECHAT_APPID",
    40014: "access_token 无效，请检查公众号配置",
    40035: "请求参数有误，请检查文章字段",
    40125: "凭证不匹配，请检查 WECHAT_APPSECRET 和 WECHAT_APPID",
    40164: "出口 IP 不在白名单，请在公众号开发设置中添加本机公网出口 IP",
    41001: "缺少 access_token",
    42001: "access_token 已过期，请重新运行",
    45001: "上传文件过大，请压缩后重试",
    45002: "内容过长，请精简正文和样式",
    45003: "标题过长，请缩短标题",
    45004: "描述过长，请缩短摘要或视频简介",
    45005: "链接过长，请缩短原文链接",
    45166: "正文无效，请检查 HTML 或素材地址",
    45009: "接口调用超过限额，请检查公众号配额",
    48001: "公众号无此接口权限，请检查接口权限和认证状态",
}


def credentials(env_file=None):
    # A partial override must never silently select or mix two accounts.
    keys = ("WECHAT_APPID", "WECHAT_APPSECRET")
    path = env_file or ROOT / ".env"
    if env_file and not path.is_file():
        raise ValueError(f"找不到配置文件 {path}")
    if env_file is None and any(os.getenv(k, "").strip() for k in keys):
        config = os.environ
        hint = "请补齐环境变量，或用 --env-file 指定完整配置文件"
    else:
        config = dotenv_values(path, interpolate=False, encoding="utf-8-sig") if path.is_file() else {}
        hint = ("请在指定的配置文件中填写缺项" if env_file else
                "请将 Skill 目录的 .env.example 复制为 .env 并填写缺项，或设置同名环境变量")
    values = {key: (config.get(key) or "").strip() for key in keys}
    missing = [key for key, value in values.items() if not value]
    if missing:
        raise ValueError(f"缺少 {'、'.join(missing)}。{hint}。请勿把密钥发到聊天中。")
    return values["WECHAT_APPID"], values["WECHAT_APPSECRET"]


def check_url(url, label):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
        raise ValueError(f"{label}地址无效")
    for query in (parsed.query, parsed.fragment.partition("?")[-1]):
        for key, _ in parse_qsl(query, keep_blank_values=True):
            if key.lower() in {"access_token", "appsecret", "secret"}:
                raise ValueError(f"{label}含敏感参数，已阻止写入文章")
    return url


class WeChat:
    def __init__(self, appid, secret):
        self.token = None
        self.token = self.post("获取凭证", "stable_token", "access_token", payload={
            "grant_type": "client_credential", "appid": appid, "secret": secret,
            "force_refresh": False,
        })["access_token"]

    def post(self, step, endpoint, required, *, payload=None, kind=None, **options):
        params = {"access_token": self.token, "type": kind}
        if payload is not None:
            options.update(data=json.dumps(payload, ensure_ascii=False).encode(),
                           headers={"Content-Type": "application/json; charset=utf-8"})
        try:
            response = requests.post(f"https://api.weixin.qq.com/cgi-bin/{endpoint}",
                                     params=params, timeout=(8, 60), allow_redirects=False, **options)
            if response.status_code != 200:
                raise ValueError(f"{step}失败，微信返回 HTTP {response.status_code}")
            result = response.json()
        except requests.Timeout:
            raise ValueError(f"{step}超时，请检查网络") from None
        except requests.exceptions.JSONDecodeError:
            raise ValueError(f"{step}失败，微信返回了非 JSON 内容，请检查网络或代理") from None
        except requests.RequestException:
            raise ValueError(f"{step}连接失败，请检查网络、代理和 HTTPS 证书") from None
        if not isinstance(result, dict):
            raise ValueError(f"{step}失败，微信响应格式异常")
        code = result.get("errcode", 0)
        if not isinstance(code, int):
            raise ValueError(f"{step}失败，微信错误码格式异常")
        if code:
            reason = ERRORS.get(code, "请按错误码在微信开发者文档中查询原因")
            raise ValueError(f"{step}失败（微信错误码 {code}），{reason}")
        expected = list if required == "news_item" else str
        if required and (not result.get(required) or not isinstance(result[required], expected)):
            raise ValueError(f"{step}失败，微信未返回 {required}")
        return result

    def image(self, asset, cover=False):
        files = {"media": ("image." + asset.ext, asset.data, asset.mime)}
        if cover:
            return self.post("上传封面", "material/add_material", "media_id",
                             kind="image", files=files)["media_id"]
        result = self.post("上传正文图片", "media/uploadimg", "url", files=files)
        return check_url(result["url"], "微信图片")

    def video(self, asset):
        media_id = asset.media_id
        uploaded = {}
        if not media_id:
            description = {"title": asset.title, "introduction": asset.title}
            uploaded = self.post("上传视频", "material/add_material", "media_id", kind="video",
                                 files={"media": ("video.mp4", asset.data, "video/mp4")},
                                 data={"description": json.dumps(description, ensure_ascii=False)})
            media_id = uploaded["media_id"]
        try:
            result = self.post("查询视频", "material/get_material", None,
                               payload={"media_id": media_id})
            # Some accounts expose extra fields which the public API does not guarantee.
            info = {k: result.get(k) or uploaded.get(k) or ""
                    for k in ("vid", "cover_url", "down_url", "width", "height")}
            if not isinstance(info["vid"], str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", info["vid"]):
                raise ValueError("微信未返回有效的播放 ID（vid），可能仍在转码，已停止创建草稿")
            for key in ("cover_url", "down_url"):
                if info[key]:
                    if not isinstance(info[key], str):
                        raise ValueError(f"微信返回的 {key} 格式异常")
                    info[key] = check_url(info[key], "微信视频素材")
            return {"media_id": media_id, **info}
        except ValueError as error:
            raise ValueError(f'{error}。已有视频素材 {media_id}，稍后可用 '
                             f'<video data-media-id="{media_id}"></video> 重试查询') from None

    def draft(self, article):
        try:
            return self.post("创建草稿", "draft/add", "media_id",
                             payload={"articles": [article]})["media_id"]
        except ValueError as error:
            raise ValueError(f"{error}。请先检查草稿箱，避免重复创建") from None

    def read(self, media_id):
        result = self.post("回读草稿", "draft/get", "news_item", payload={"media_id": media_id})
        content = result["news_item"][0]["content"]
        if not isinstance(content, str) or not content:
            raise ValueError("回读时未取得正文")
        return content
