# P4 后端交接说明

P4 通过 Python 函数供后端调用。P3 负责权限、文件与数据库、任务重试、HTTP 和渲染。P3 分支提交 7a4a024 已与本地 P4 完成联调。独立验收情况见[验收报告](ACCEPTANCE.md)。

## 1. 在 Windows 上启动

在包含 `media` 和 `log` 的根目录打开 PowerShell。使用 Python 3.10 和 uv。新建环境时执行首行，复用现有项目环境时跳过。以下依赖版本与本机验证环境一致。

```powershell
uv venv --python 3.10 media/.venv
$py = (Resolve-Path media/.venv/Scripts/python.exe).Path
uv pip install --python $py -r media/requirements-win-py310.txt
uv pip check --python $py
& $py -B -X utf8 -m unittest discover -s media -t . -v
& $py -B -X utf8 -m media generate media/p3/library.json
& $py -B -X utf8 -m media validate media/p3/journal.json
& $py -B -X utf8 -m media search media/example.json --query 安静
```

P4 单独运行发现 65 项，其中 1 项模板测试需同仓库 P3，缺少时跳过。双日样例“泉州两日”包含 3 张图、2 段语音。首日 14:32 为 a1 单图，次日 09:02 依次为 a2、a3。搜索命中 a1。此处使用虚构数据，无需模型权重。

## 2. 配置模型

后端进程启动前设置缓存目录。首次准备权重需要联网。将示例路径换成后端已授权的非空普通话 WAV 和清晰照片。

```powershell
$env:MODELSCOPE_CACHE = Join-Path $PWD 'media/.cache/modelscope'
& $py -X utf8 -m media.setup_clip
& $py -X utf8 -m media asr .\sample.wav
& $py -X utf8 -m media.smoke .\sample.wav .\sample.jpg
```

- FunASR 加载 paraformer-zh、fsmn-vad、ct-punc。服务进程必须沿用同一缓存目录。检查转写文字和时间戳均非空。
- Chinese-CLIP 使用 OFA-Sys/chinese-clip-vit-base-patch16，由 setup_clip 固定版本并验证权重，目录为 `media/.cache/clip`。冒烟测试只验证转写、图片分析、基础生成和搜索。确认真实语义评分还要检查下方状态。
- 本机实测 Python 3.10.11、FunASR 1.4.29、ModelScope 1.40.3、PyTorch 和 torchaudio 2.6.0、Transformers 5.20.2。仅使用基础功能时可按 [README](README.md) 安装最小依赖。

## 3. 入库、生成与查询

| 函数 | 参数 | 返回与处理 |
|---|---|---|
| `analyze(photo_path)` | 服务端本地图片路径 | 保存 quality、phash、fingerprint。quality 为 0 时禁选。fingerprint 依赖路径、大小和修改时间，跨上传去重需另设稳定标识。 |
| `transcribe(wav_path)` | 16 kHz、单声道、PCM16 WAV | 返回 clean_text 和 timestamps_ms。时间为相对文件起点的毫秒对，标点不占时间戳，混读按模型 token。时间戳另存。 |
| `generate_log(payload, *, image_paths=None, vectors=None, diagnostics=None, semantic_status=None)` | 单库快照和可选的授权路径映射等 | 返回 Journal 字典。状态与诊断写入调用方传入的独立字典。 |
| `search(libraries, query)` | 已授权完整快照列表、关键词 | 返回照片命中列表，含 library_id、asset_id、voice_id、clean_text、link 和 folded 等。空查询或无匹配返回空列表。 |

按[输入样例](p3/library.json)组装快照。库需要 id、name、assets 和 voices。照片需要 id、captured_at 及三项分析值。语音需要 id、recorded_at、asset_ids、binding_source 和 clean_text，可选 summary、keywords。ID 用字符串，时间带时区偏移，绑定方式为 auto 或 manual。只允许引用本库内的照片。禁止透传客户端文件路径、未授权素材和多余字段。

```python
from media import Library, Journal, generate_log, search

def build(snapshot, authorized_paths, query):
    Library.model_validate(snapshot)
    status = {}
    journal = generate_log(snapshot, image_paths=authorized_paths, semantic_status=status)
    Journal.model_validate(journal)
    return journal, status, search([snapshot], query)
```

`authorized_paths` 按照片 ID 映射到后端可信本地路径。使用路径提取时省略 vectors，显式传空字典会跳过提取。需要排查时另传 `diagnostics={}`，其键为语音和照片 ID 元组，不能直接作为 JSON 对象键。

| 运行情况 | 处理方式 |
|---|---|
| semantic_used 为真且 fallback_reason 为空 | 语义评分正常。实拍选图验收必须满足这两个条件。 |
| model_unavailable / no_vectors / incomplete_vectors | 分别检查模型缓存、授权路径与候选覆盖。部分组有语义分时仍可能报告 incomplete_vectors。记录降级原因。 |
| 未传路径和向量 | 只用基础评分，状态为 false 和 null。 |
| 空转写或推理异常 | 空转写提示补录。推理异常进入失败与重试流程，保留原音。 |
| 快照非法、无原话、无可用图 | 捕获校验错误或 ValueError，返回可操作提示。核查引用、绑定和质量分。 |

## 4. 渲染约定与待确认项

以[输入结构](Library.schema.json)、[输出结构](Journal.schema.json)和[预期日志](p3/journal.json)为准。按 days、entries 和 asset_ids 原顺序渲染。full 表示单图，split 表示双图，text 默认文字在前。按 voice_id 关联原话，输出 HTML 前转义文字。以主图当地日期分组，计数只含入选项。无合格图且不能共享时明确报错，保留原始语音。

已验证共享主图、搜索定位和本地长图。客户端稳定文件指纹和真机流程待验证。


## 共享主图联调

每天重新分组。仅当 text 紧接上一组、时间相同且唯一图片 ID 等于该组第一张图时，才作为续条，只追加原话。其余 text 开始文字在前的独立单图组。同日禁止再次展示已用图，包括非相邻复用、跨时间复用和复用双图的副图。示例见 [text.json](p3/text.json)。优先分配不同主图。多条原话只能共用同一主图时，首条正常展示，后续各用一条 layout=text 紧跟对应主图并引用同一图片 ID，保留各自 voice_id、原文及主图时间。photo_count 按不同图片 ID 计数，voice_count 按原话条数计数。同一主图只展示一次，时间只显示一次。每条原话单独转义展示，按 voice_id 关联语音。P3 7a4a024 的分组与模板支持此规则。无合格图或仅有相似图且不能引用同一主图时，明确报错并提示调整绑定。

## P3 任务调用与结果

下表对应 P3 7a4a024 与同仓库 P4。P3 单独安装仍固定 51b5c62。先合入 P4，再将 dev 同步到 P3，按[复验说明](ACCEPTANCE.md)重装，确认加载同仓库 media 后再评审 P3。

| 调用处 | 结果与异常 |
|---|---|
| worker.generate 调用 analyze | 原图质量分和感知哈希用于本次库快照，稳定指纹来自上传登记。失败映射为 ANALYSIS_FAILED。 |
| worker.transcribe 调用 transcribe | 写入 voices 的原话、时间戳及状态。空文字标记 silent，异常进入 ASR_FAILED。 |
| worker.generate 调用 generate_log | worker 传入服务端授权的 sources 和 semantic_status，日志记录语义使用及降级。校验后渲染到 artifacts，缺图提示 MISSING_ORIGINALS，无可用绑定提示 NO_USABLE_PHOTO，渲染错误为 RENDER_FAILED。 |
| catalog.search 调用 search | 只查询当前用户可见快照，命中结果随接口返回，不单独持久化。无结果返回空列表。 |
