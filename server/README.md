# 回声 P3 后端

[Beta v0.1 接口](../docs/接口文档.md)包含 Android 接入所需的路径、请求和状态。后端使用 FastAPI、SQLite 和本地文件存储。一个后台线程处理转写、选图和渲染。日志使用同一模板输出 2160 像素宽 PNG 和响应式只读页面。

## 本地启动

在包含 `server/` 的根目录用 PowerShell 执行，需要 Python 3.10、Git 和 uv。两种安装方式都无需设置 `PYTHONPATH`。此前使用独立工作树的终端请先清除旧的 P4 路径。

- **整仓库安装**　P4 已通过 [PR #8](https://github.com/WSX24/echo/pull/8) 合入 `dev`。安装器优先读取同仓库的 `media/pyproject.toml`，输出 `Using media from this checkout`。在根目录运行服务时，`media.__file__` 应指向本仓库的 `media/__init__.py`。
- **独立安装**　仅检出或解压 `server/` 时，安装器使用 [P4 固定提交 8fd014f](https://github.com/WSX24/echo/commit/8fd014ffb19d62a8b5294eeab8f7d94501e1b9e8)。本地没有该提交或没有 `.git` 时，需要联网从公开仓库获取该提交。安装器在临时目录打包，安装到当前虚拟环境的 `site-packages`。

```powershell
uv venv --python 3.10 .venv
$py = (Resolve-Path .venv/Scripts/python.exe).Path
& $py -m server.install
$env:PLAYWRIGHT_BROWSERS_PATH = "$PWD/.echo-data/browser"
& $py -m playwright install chromium --only-shell
```

完整安装包含 ASR 和 Chinese-CLIP 的 Python 依赖。首次启用语义选图时，用启动服务的同一解释器和工作目录执行以下命令。P4 会下载并校验模型，权重文件约 753 MB，位于当前导入的 `media/.cache/clip`。切换 P4 工作树或虚拟环境后请重新确认路径。

```powershell
& $py -c "import media; print(media.__file__)"
& $py -X utf8 -m media.setup_clip
```

生成时查看对应任务的 `semantic_used` 与 `fallback_reason`。只有 `True` 和 `None` 同时出现才算完整启用。出现 `model_unavailable` 时检查模型缓存和依赖，`no_vectors` 或 `incomplete_vectors` 时检查候选图是否可读。降级后仍可能生成长图。

Linux 使用虚拟环境下的 `bin/python`，可在安装 Chromium 时加 `--with-deps`。首轮转写从 ModelScope 下载模型，后续复用 `MODELSCOPE_CACHE`。部署前可按 P4 工作树中 `media/README.md` 的方法用一条 PCM16 WAV 预热 ASR。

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

1. 用 `GET /health` 检查入口。在本地 `/docs` 用 Bearer 凭证授权，通过 `POST /api/v1/libraries` 建库。P2 设置页填写 `https://<域名>/api/v1` 和不带 `Bearer ` 前缀的令牌，服务端 `ECHO_PUBLIC_URL` 只填 `https://<域名>`。临时域名改变后须更新服务配置、重启并重新签发分享链接。仅用公开样例做临时演示，令牌和分享链接不要提交到仓库。
2. 按 [上传协议](../docs/接口文档.md#upload)登记照片，上传独立的 WAV 分片，再提交绑定。详情页返回处理状态、原话和音频 URL。
3. 确认后上传原片，取最新 `revision`，发起生成并轮询进度。完成后用鉴权请求下载 PNG。
4. 用户复制链接时调用 `POST /api/v1/artifacts/{artifact_id}/shares`。浏览器打开返回的 URL 时无需 Bearer 凭证，链接有效期为 30 天。

## 存储保留

| 数据 | 保留与回收 |
| --- | --- |
| 原片 | 上传后最长保留 7 天。成功生成后以首次成功时间为准，于 24 小时内自动清理。手动清除会使引用相应原片的未完成任务进入 `failed`，已生成作品可继续访问。 |
| 录音分片与音频 | 未完成分片在连续 7 天没有接收分片后清理。合并成功后回收分片文件，保留合成 WAV 和已接收分片的校验信息，随库删除。 |
| 照片记录与缩略图 | 只要有库引用便保留。最后一个引用移除后，由后台清理照片记录与缩略图。替换缩略图时同步将旧文件登记为待清理文件。 |
| 长图与分享配图 | 保留到所属库删除。再次生成会新增作品。 |
| 分享记录 | 链接有效 30 天，到期后返回 `410 LINK_EXPIRED`。到期记录随所属作品删除，当前没有单独的定时删除。 |
| 幂等记录 | 当前没有定时过期。删除资源后保留旧请求记录，避免用旧键意外创建资源。 |

文件由后台维护线程回收。服务启动时还会回收上次异常退出留下的暂存文件和没有数据库引用的上传文件。

## 本地渲染与测试

准备 JSON 日志和图片映射，映射键为资产 ID，值为相对于映射文件的图片路径。输出目录由命令创建。可使用 P4 的 `media/p3/journal.json` 和自选图片。

```powershell
& $py -X utf8 -m server.render journal.json images.json preview --font $env:ECHO_FONT --pdf
uv pip install --python $py httpx
& $py -X utf8 -m unittest server.test_app -v
```

PDF 供本地导出。Beta HTTP 提供长图与只读链接。默认测试使用可控转写，覆盖请求体上限、并发 WAV 合并、后台 Worker 启停与重启恢复、失败重试和跨账号访问。另用实际 P4 选图、搜索和 Chromium 验证渲染。

[P3 CI](../.github/workflows/p3.yml) 在推送到 P3 分支和向 dev 提交相关 PR 时运行。独立测试环境使用 `python -m server.install --test`，安装 Chromium 后执行 `python -m unittest -v server.test_app media.test_handoff`。CI 验证 P4 日志样例和 P2 [Upload.kt 的请求格式](https://github.com/WSX24/echo/blob/5907f60d7828ec8afef7baf652ff2b0ee7c32a5e/android/app/src/main/java/echo/Upload.kt)，包括连拍前三张缩略图、纯元数据照片、亚毫秒时间、WAV 尾片、同键重试和原片确认。真实模型测试需在完整安装后另行执行。P4 自身的完整回归还需要原仓库中的 `log/data.json`，应从 P4 工作树运行。

要运行真实转写测试，准备至少两片的 16 kHz 单声道 PCM16 WAV、一张清晰的 JPEG 或 PNG，以及确定出现在录音中的原话关键词。测试会乱序上传分片并以实际 Worker 转写，校验合并后的 PCM、搜索结果与 2160 像素长图。设置 `ECHO_TEST_SEMANTIC=1` 后，以下两项测试都会要求实际启用语义排序，发生降级即失败。

```powershell
$env:ECHO_TEST_ASR_WAV = 'C:/fixtures/review.wav'
$env:ECHO_TEST_ASR_IMAGE = 'C:/fixtures/review.jpg'
$env:ECHO_TEST_ASR_QUERY = '安静'
$env:ECHO_TEST_SEMANTIC = '1'
& $py -X utf8 -m unittest -v server.test_app.ApiTests.test_real_asr_from_reassembled_wav server.test_app.ApiTests.test_shared_photo_with_p4_and_authorized_paths
```

双日用例使用三张候选照片和三段录音，验证同一主图下两条补录均保留、整份日志只显示两张图。P4 输出共享条目，P3 按原顺序展示。独立 `text` 单图先显示文字，仅当续条与上一组相邻、时间相同且唯一图片 ID 等于该组主图 ID 时才追加原话。长图、只读页和离线 PDF 复用同一模板。

基于 `e198154` 的真机联调在一台 Xiaomi 14 Pro 上通过 USB 实际发起七个 HTTP 接口，验证 51.50 MiB 原片、缺片补传、连接中断后的同键重试、FunASR 转写、搜索和 2160 × 2466 像素长图。手机 Chrome 确认了原片清除后分享页的中文和配图显示。`2091d9f` 另用电脑脚本通过临时 HTTPS 入口验证了七个接口。P2 App 完整采集链、三品牌真机、真实出行素材和正式公网部署仍待验收。
