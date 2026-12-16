# wechat-mp-push · 微信公众号草稿推送

将本地 Agent 写好的 HTML 或 Markdown 文章保存到微信公众号草稿箱。自动内联 CSS、上传图片和 MP4、设置封面，并回读草稿检查链接。**只创建草稿，不发布、不群发。**

> **正文中要播放视频，请在公众号后台上传并插入。** 实测 API 上传的视频在素材库显示「上传完成」，可用于自定义菜单、自动回复等场景，但无法直接插入图文正文播放。即使草稿回读显示 `videos_verified` 全部通过，也只表示播放器标签和 ID 仍在。

> 用 wechat-mp-push 把当前目录的「文章.html」推到公众号草稿箱，封面用「封面.png」，保留原排版。

## 1. 试跑示例，无需密钥

下载并解压，把含有 `SKILL.md` 的文件夹命名为 `wechat-mp-push`，放入 Agent 客户端的 skills 目录并重载。只用命令行时，直接进入该文件夹即可。

安装 [uv](https://docs.astral.sh/uv/) 后，在这个文件夹运行以下命令。首次运行会下载所需的 Python 和依赖。

```sh
uv run scripts/push.py examples/article.html --preview demo.preview.html
```

打开 `demo.preview.html` 查看[示例文章](examples/article.html)。再次预览请换一个文件名。未设置封面也能预览，推送前需要补齐。

<details>
<summary>没有 uv 时，用 Python 3.11+ 和 pip 安装</summary>

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/push.py examples/article.html --preview demo.preview.html
```

Windows PowerShell 可用 `py -3.11 -m venv .venv` 创建环境，用 `.venv\Scripts\Activate.ps1` 激活。后续命令将 `uv run` 换成 `python`。

</details>

## 2. 配置公众号并验证

### 从哪里获取 AppID 和 AppSecret

> **公众号的 AppID 和 AppSecret 在[微信开发者平台](https://developers.weixin.qq.com/platform/)获取。** 自 2025 年 12 月 1 日起，微信公众平台「设置与开发 → 开发接口管理」已迁移。如果在公众号后台看到「开发管理模块迁移通知」，点击通知中的蓝色「微信开发者平台」链接即可前往。

1. 用公众号管理员或已绑定开发者的微信扫码登录。
2. 点击顶部 **我的业务与服务**（或「我的业务」），选择 **公众号** 或 **服务号**，打开目标账号的 **基础信息**。
3. 页面上方的账号资料里有 **AppID**。往下滚到 **开发信息**，找到 **AppSecret** 这一行，就在「API IP 白名单」上方。也可以按 `⌘ F` 或 `Ctrl F` 搜索 `AppSecret`，无需寻找单独的「开发密钥」菜单。[查看微信官方截图](https://developers.weixin.qq.com/doc/oplatform/developers/product/subscription_service/appid.html)

**列表里没有目标公众号？** 请核对扫码的微信号。仅有运营权限时，可请管理员在「成员管理」中将你添加为开发者。[微信成员权限说明](https://developers.weixin.qq.com/doc/oplatform/developers/product/subscription_service/member.html)

| 环境变量 | 在页面上获取的值 |
| --- | --- |
| `WECHAT_APPID` | 复制 **AppID（开发者 ID）**。不要填公众号原始 ID 或微信号。 |
| `WECHAT_APPSECRET` | 填写 **AppSecret（开发者密钥）**。首次使用时点击「启用」，按提示完成验证，立即复制并妥善保存生成的密钥。 |

**已启用但看不到 AppSecret？** 微信不会再次显示旧密钥。先向管理员确认是否已有安全保存的副本。确实遗失时再考虑重置，**重置会使旧密钥失效**，需要同步更新使用它的其他系统。[微信官方重置说明](https://developers.weixin.qq.com/doc/oplatform/developers/dev/appid.html)

在同一账号的 **基础信息 → 开发信息 → API IP 白名单** 中，添加运行脚本时使用的公网出口 IP。遇到 `40164` 时，按[微信白名单说明](https://developers.weixin.qq.com/doc/oplatform/developers/basic_func/ip_whitelist.html)核对实际出口 IP。

### 在本机填写并验证

复制 [`.env.example`](.env.example) 为同目录下的 `.env`，用本地编辑器在等号后填写这两项。请勿把密钥发给 Agent、写进命令行或提交到 GitHub。

```dotenv
WECHAT_APPID=
WECHAT_APPSECRET=
```

```sh
uv run scripts/push.py --check-auth
```

这一步只向微信申请凭证，可排查配置、网络及 IP 白名单问题，不会上传素材或创建草稿。各业务接口权限需要在实际使用时验证。

**多账号**可加 `--env-file "配置路径"`，此时只读取指定文件。未指定文件时，优先使用成对的同名环境变量，其次读取 Skill 根目录的 `.env`。环境变量只填了一项会报错。建议把多个账号的配置放在仓库外。

## 3. 推送自己的文章

向 Agent 提出开头的请求，或直接运行以下命令。第一行只检查，第二行才会上传。

```sh
uv run scripts/push.py "文章.html" --cover "封面.png"
uv run scripts/push.py "文章.html" --cover "封面.png" --push
```

创建后会返回草稿 ID、封面 ID、图片地址和视频核验结果。**每次推送都会新建草稿**，新上传的封面和视频占用永久素材配额。创建超时先检查草稿箱。已获得草稿 ID 时，即使回读失败也不要自动重推。

## 文章与素材

文章使用 UTF-8。正文里的相对路径按文章所在目录解析，CSS 图片按样式表所在目录解析，命令行路径按当前目录解析。

```html
<title>我的第一篇文章</title>
<style>p { color: #244f50; line-height: 1.8; }</style>
<p>保留原来的段落颜色和行距。</p>
<img src="images/photo.jpg" alt="现场照片">
<video src="demo.mp4" title="操作演示"></video>
```

| 项目 | 用法与限制 |
| --- | --- |
| 标题和署名 | 默认读取 title 或首个 h1，以及 meta author 和 description。支持 `--title`（32 字）、`--author`（16 字）、`--digest`（120 字）和 `--source-url`（阅读原文） |
| 排版 | 支持行内样式、style、本地 CSS、常用变量、Markdown 表格及内嵌 HTML。转换后正文须少于 2 万字符和 1 MB。脚本、iframe、内嵌 SVG 会移除，复杂布局、动画和外链可能被微信过滤 |
| 正文图 | 支持 img、data-src、Base64 和 CSS 背景。静态图片按需转为 1 MB 以下的 JPG 或 PNG。同一本地文件只上传一次，已有微信图片直链可复用 |
| 封面 | 默认使用首张需上传的正文 img。可用 `--cover` 指定本地图片，或用 `--cover-id` 复用永久图片素材 |
| 视频 | MP4 最大 10 MB，支持 video 和嵌套 source。复用已有素材可写 `<video data-media-id="已有素材ID"></video>` |
| 其他目录与网络 | 默认只读取文章目录内的引用。共享素材用 `--asset-root` 指定最小公共目录。公网 HTTPS 直链需加 `--allow-remote`，预检也会下载，不跟随跳转，不加载远程样式表 |

### 如何在正文中插入可播放的视频

1. 保留原稿，在推送副本中用文字标记视频位置，例如「此处插入视频：操作演示」。这样推送时可以跳过 API 视频上传。
2. 登录[微信公众平台](https://mp.weixin.qq.com/)，在后台手动上传原视频，等待状态显示 **已通过**。已有「已通过」的视频可直接选用。
3. 打开草稿，在对应位置使用编辑器的「视频」功能插入已通过的视频，删除标记，再发送预览到手机微信逐个试播。

### API 视频素材上传与播放器标签测试

保留 `<video>` 标签时，脚本会上传或复用视频素材，按原文顺序用微信返回的 `vid` 生成播放器标签。此流程可用于素材管理和检查草稿中的标签。复用 API 素材 ID 不会改变素材的适用场景。

```html
<video src="横屏演示.mp4" title="新视频"></video>
<video data-media-id="已有素材ID" src="原视频.mp4"></video>
<video data-media-id="另一个已有素材ID" width="1080" height="1920"></video>
```

- **复用视频**　填写同一公众号的永久视频 `media_id` 即可跳过视频上传。建议保留对应的本地 `src` 供抽帧。文章封面可独立用 `--cover` 更换。
- **视频封面**　优先使用微信返回的 `cover_url`。缺失时自动用 FFmpeg 从 MP4 抽帧并上传为正文图片。没有本地文件时，推送过程中会尝试从微信返回的腾讯域名下载素材。下载失败时，请补上本地 `src` 并保留 `data-media-id`。抽帧可识别横竖屏，已有封面但缺少尺寸时可填写视频像素宽高。
- **安装**　`uv run` 会自动安装抽帧依赖。使用旧版虚拟环境的用户请重新执行 `python -m pip install -r requirements.txt`。
- **接口限制**　微信[获取永久素材文档](https://developers.weixin.qq.com/doc/service/api/material/permanent/api_getmaterial.html)将 `down_url` 定义为下载地址。脚本不会将它插入正文。官方文档未保证返回 `vid` 或保留播放器。缺少有效 `vid` 时停止创建草稿，并提示已取得的素材 ID。

### 如何读懂视频检查结果

1. 核对 `videos_uploaded`（新上传）和 `videos_reused`（复用）。同一个素材多次出现只处理一次。复用三个已有视频时预期为 0 和 3。
2. 比较 `videos_embedded`（正文插入次数）和 `videos_verified`（通过 [draft/get](https://developers.weixin.qq.com/doc/service/api/draftbox/draftmanage/api_getdraft.html) 回读匹配的播放器次数）。`status=needs_review` 表示素材、播放器或顺序有变化，`unverified` 表示回读失败。请按 `draft_media_id` 检查已有草稿。
3. **用手机微信逐个点播**。即使 `status=success`，也只表示草稿回读检查通过。含视频时 `mobile_playback=pending`，实际播放需在公众号后台发送预览到手机确认。

脚本调用方请注意，`images` 为上传的正文图片数量，地址列表移至 `image_urls`。原草稿 ID 字段 `media_id` 仍可使用。视频素材信息见 `videos`。

仅处理可信文章。预览包含原文和素材，运行输出可能包含带签名的地址，请勿公开。

## 常见错误

| 提示 | 处理方法 |
| --- | --- |
| 缺少变量 | 检查 `.env` 文件名、环境变量是否成对，或用 `--env-file` 明确指定 |
| 40164 | 核对实际出口 IP，使用代理或切换网络后可能变化 |
| 40013、40125、40001 | 核对同一公众号的 AppID 和 AppSecret，再执行 `--check-auth` |
| 48001 | 核对当前账号的接口权限 |
| 视频缺少 vid 或抽帧失败 | 保留素材 ID，检查视频转码状态或补充本地 MP4，避免重复上传 |

全部参数见 `uv run scripts/push.py --help`。运行离线测试可用 `uv run --no-project --python ">=3.11.5" --with-requirements requirements.txt python -m unittest discover -s tests`。

微信接口文档包括[获取稳定凭证](https://developers.weixin.qq.com/doc/service/api/base/api_getstableaccesstoken.html)、[新增草稿](https://developers.weixin.qq.com/doc/service/api/draftbox/draftmanage/api_draft_add.html)、[上传正文图片](https://developers.weixin.qq.com/doc/service/api/material/permanent/api_uploadimage.html)、[新增永久素材](https://developers.weixin.qq.com/doc/service/api/material/permanent/api_addmaterial.html)、[获取永久素材](https://developers.weixin.qq.com/doc/service/api/material/permanent/api_getmaterial.html)及[全局错误码](https://developers.weixin.qq.com/doc/oplatform/developers/errCode/)。
