# 回声 P3 后端

[Beta v0.1 接口](../docs/接口文档.md)包含 Android 接入所需的路径、请求和状态。后端使用 FastAPI、SQLite 和本地文件存储。一个后台线程处理转写、选图和渲染。日志使用同一模板输出 2160 像素宽 PNG 和响应式只读页面。

## 本地启动

在仓库根目录用 PowerShell 执行。应用依赖 P4 的 `media` 包。P4 合入前可把团队分支检出到独立工作树，并通过 `PYTHONPATH` 接入。

```powershell
git worktree add --detach ../echo-p4 origin/feature/1-p4-media
$p4 = (Resolve-Path ../echo-p4).Path
$env:PYTHONPATH = $p4
uv venv --python 3.10 .venv
$py = (Resolve-Path .venv/Scripts/python.exe).Path
uv pip install --python $py -r server/requirements.txt -r "$p4/media/pyproject.toml" --extra asr
$env:PLAYWRIGHT_BROWSERS_PATH = "$PWD/.echo-data/browser"
& $py -m playwright install chromium --only-shell
```

P4 已合入时可直接用本仓库的 `media/pyproject.toml`，并省略 `PYTHONPATH`。Linux 使用虚拟环境下的 `bin/python`，可在安装 Chromium 时加 `--with-deps`。首轮转写从 ModelScope 下载模型，后续复用 `MODELSCOPE_CACHE`。部署前可按 [P4 运行说明](../media/README.md)先跑一条 PCM16 WAV 预热模型。

```powershell
$env:ECHO_DATA_DIR = "$PWD/.echo-data"
$env:MODELSCOPE_CACHE = "$env:ECHO_DATA_DIR/modelscope"
$env:ECHO_PUBLIC_URL = 'http://127.0.0.1:8787'
$env:ECHO_TOKENS = & $py -c "import json,secrets; print(json.dumps({'demo':secrets.token_urlsafe(32)}))"
$env:ECHO_FONT = 'C:/Windows/Fonts/NotoSansSC-VF.ttf'
& $py -m uvicorn server.app:create_app --factory --host 127.0.0.1 --port 8787 --no-access-log
```

`ECHO_TOKENS` 是操作者签发的账号到随机令牌映射。重启服务时沿用同一映射。Android 发送 `Authorization: Bearer <token>`，写操作另外发送 UUID 格式的 `Idempotency-Key`。私有缩略图、音频和长图 GET 请求也需要 Bearer 凭证。

真机联调使用手机可访问的 HTTPS 域名作为 `ECHO_PUBLIC_URL`，由反向代理提供 TLS，并允许至少 65 MiB 的请求体。局域网演示可绑定电脑的局域网地址，把 `ECHO_PUBLIC_URL` 设为同一地址和端口。用单进程启动并固定数据目录，服务启动时会独占该目录的后台任务。部署时将 `ECHO_FONT` 指向授权部署的思源黑体或 Noto Sans SC 字体文件。服务生成的媒体 URL 使用配置中的入口地址。

## API 联调

1. 在 `/docs` 用 Bearer 凭证授权，通过 `POST /api/v1/libraries` 建库。
2. 按 [上传协议](../docs/接口文档.md#upload)登记照片，上传独立的 WAV 分片，再提交绑定。详情页返回处理状态、原话和音频 URL。
3. 确认后上传原片，取最新 `revision`，发起生成并轮询进度。完成后用鉴权请求下载 PNG。
4. 用户复制链接时调用 `POST /api/v1/artifacts/{artifact_id}/shares`。浏览器打开返回的 URL 时无需 Bearer 凭证，链接有效期为 30 天。

手动清除原片时，仍在排队或处理的生成任务进入 `failed`，已生成作品可继续访问。完成渲染后自动清理原片，重生成保留此前作品。未完成录音分片和未渲染的原片上传保留 7 天。音频、缩略图和产物有各自的生命周期。

## 本地渲染与测试

准备 JSON 日志和图片映射，映射键为资产 ID，值为相对于映射文件的图片路径。输出目录由命令创建。可使用 P4 的 `media/p3/journal.json` 和自选图片。

```powershell
& $py -X utf8 -m server.render journal.json images.json preview --font $env:ECHO_FONT --pdf
uv pip install --python $py httpx
& $py -X utf8 -m unittest server.test_app -v
```

PDF 供本地导出。Beta HTTP 提供长图与只读链接。测试使用实际 P4 选图、搜索和 Chromium 渲染，通过可控转写结果覆盖队列、失败重试和跨账号访问。
