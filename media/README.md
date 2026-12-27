# 回声 P4 素材处理 · Beta

[后端交接与样例](HANDOFF.md) · [独立验收与复核](ACCEPTANCE.md)

当前提供 P4 本地函数、结构校验和虚构样例。第五轮新录音专项通过，10/10 句、93/93 字，最大误差 133 ms。P3 7a4a024 已在隔离目录联调。详见[验收报告](ACCEPTANCE.md)。
P3 负责 HTTP、权限、SQLite、队列、文件生命周期和 HTML 渲染。P4 提供 Python 函数，不另开服务。

## 运行

在仓库根目录用 PowerShell 执行。已安装时跳过前两行。独立环境采用 Python 3.10。

```powershell
uv venv --python 3.10 media/.venv
uv pip install --python media/.venv/Scripts/python.exe -r media/pyproject.toml
$py = (Resolve-Path media/.venv/Scripts/python.exe).Path
& $py -X utf8 -m media generate media/example.json
& $py -X utf8 -m media validate log/data.json
& $py -X utf8 -m media search media/example.json --query 安静
& $py -X utf8 -m unittest discover -s media -t . -v
```

## 模型交接清单

在运行 P4 的后端机器上准备模型。前端和 Android 只调用后端接口，无需下载权重。仓库不包含本机缓存。

| 功能 | 下载内容 | 获取方式及缓存目录 |
|---|---|---|
| 语音转写 | FunASR 使用 `paraformer-zh` 识别中文、`fsmn-vad` 检测语音段、`ct-punc` 恢复标点 | 按下方语音转写步骤设置环境变量，首次转写自动从 ModelScope 下载到 `media/.cache/modelscope` |
| 可选图文匹配 | Chinese-CLIP 模型 `OFA-Sys/chinese-clip-vit-base-patch16` | 运行下方 `media.setup_clip` 从 Hugging Face 下载到 `media/.cache/clip` |

需要两项功能时，完成上方环境初始化后，可一次安装依赖。

```powershell
uv pip install --python $py -r media/pyproject.toml --extra asr --extra semantic
```

安装依赖后仍需分别执行下方的模型下载和首次转写。将 `recording.wav` 换成含中文语音的 16 kHz 单声道 PCM16 WAV 文件。后端启动时沿用相同的 `MODELSCOPE_CACHE` 设置，避免切换终端后重复下载。

**交接验证**　转写结果应包含非空的 `clean_text` 和 `timestamps_ms`。图文模型安装完成后应显示“已验证并加载中文图文模型”。在测试页重新导入两张不同照片，绑定同一句话并生成日志，展开“选图明细”应看到语义加分和余弦值。仅运行单元测试无法确认权重已加载。

## 中文图文匹配的部署与验收

Chinese-CLIP 是运行基础日志功能的可选依赖。需要参加 P4 实拍选图验收的后端环境必须安装并启用它，运行评测时须为配图案例提供 `image_paths`。基础降级模式用于维持日志生成，不参与这项验收。同一批 20 组回归样本启用模型后命中 19/20，基础模式命中 6/20。14/20 的门槛保持不变。

在仓库根目录安装依赖并下载一次模型（权重约 753 MB）。加载时验证权重 SHA-256。推理在本机完成。

```powershell
$py = (Resolve-Path media/.venv/Scripts/python.exe).Path
uv pip install --python $py -r media/pyproject.toml --extra semantic
& $py -X utf8 -m media.setup_clip
& $py -X utf8 -m media.lab
```

P3 从已授权库解析照片 ID 到本地文件，禁止从客户端接收磁盘路径。日志 JSON 字段不变。

```python
from media import generate_log
status = {}
journal = generate_log(snapshot, image_paths=authorized_paths, semantic_status=status)
```

`semantic_status` 是可选的仅关键字参数。传入字典时，函数更新下表两个字段。状态独立于 Journal 和以 (voice_id, asset_id) 为键的 diagnostics 明细。

| 情况 | semantic_used | fallback_reason |
|---|---|---|
| 未传 image_paths 和 vectors，或二者均为 None 或空映射 | false | null |
| 可选依赖、权重、词表或加载失败 | false | model_unavailable |
| 已请求但没有可用图片向量 | false | no_vectors |
| 有向量但所有可评分组均不完整 | false | incomplete_vectors |
| 有完整组实际参与评分，另有组缺向量 | true | incomplete_vectors |
| 所有可评分组均已计算语义加分 | true | null |

传入非空的 `image_paths` 且显式将 `vectors` 设为 `{}` 时，P4 直接使用基础评分并返回 `no_vectors`，不提取图片向量。要让 P4 自行提取向量，请使用 `vectors=None`。

只统计原话非空且至少绑定一张质量分大于 0 的照片的组。单图读入或解码失败时，记录带堆栈的警告并跳过该图，其他完整组照常评分。模型不可用时记录带堆栈的警告，整次使用基础评分。意外编程错误继续抛给调用方。

- 照片质量由清晰度、曝光和对比度按 55%、25%、20% 合成。旧库需要重新调用 analyze 更新 quality。测试页重新导入即可。
- 同一条原话只比较已绑定且合格的照片。语义加分为 0.20 × exp((余弦相似度 − 组内最高值) / 0.04)，是组内相对分，不能当成匹配概率。
- 模型不可用、未传文件或某组向量不齐时，该组仅使用原来的三项权重，满分 0.80。纯 JSON 的 CLI 走此路径。测试页按内容指纹在内存保留最近 512 个图片向量，重启后需重新导入。
- “选图明细”用于查看各候选的分数。主图和次图分别排名，已使用的图和同日近似图会排除。

## 语音转写

转写需要额外依赖。模型首次加载需要联网下载，后续复用本地缓存。仅传入服务端管理的本地文件。

```powershell
uv pip install --python $py -r media/pyproject.toml --extra asr
$env:MODELSCOPE_CACHE = "$PWD/media/.cache/modelscope"
& $py -X utf8 -m media asr recording.wav
& $py -X utf8 -m media photo photo.jpg
```

转写后的时间修正使用 10 毫秒音量帧，只在停顿或句尾调整结束点。对不超过 30 秒的短录音，若至少六个汉字后仅有一个拉丁字母，会再以 0.95 和 1.05 倍速识别。仅当两次给出相同汉字、前文和字数匹配时采用复核文字，保留原速时间轴。临时 WAV 在复核后清理。这是针对已知误识别的保守补丁。两次变速也可能把真实拉丁尾词一致误识为汉字，本次真人测试中句尾 A、B 均保留为小写字母，NBA 按一个时间段输出。默认保留模型识别的同音字，不按短语改字。末字提前时，仅对连续、周期性且后接安静段的弱音尝试补回。噪声、非周期尾音和同音字仍有误差。混读合成测试验证已知时间边界，真人混读仅核对文字和时间段结构。

## P3 接入

### 不加载模型的渲染样例

[单库输入](p3/library.json) 与 [预期日志](p3/journal.json) 使用虚构数据。P3 可以先读取预期日志，将 a1、a2、a3 映射到测试库中三张不同的授权图片。仓库不包含私人照片。运行以下命令核对生成结果和结构。

```powershell
& $py -X utf8 -m media generate media/p3/library.json
& $py -X utf8 -m media validate media/p3/journal.json
```

长图应显示标题“泉州两日”，共 2 天、3 张图、2 段语音。11 月 2 日 14:32 显示 a1 单图，11 月 3 日 09:02 按 a2、a3 顺序显示双图。按 voice_id 关联原话，图片顺序以 asset_ids 为准。上述为虚构样例。真实长图另用 2 张图、3 条原话验证。

### 后端函数

```python
from media import analyze, transcribe, generate_log, search, Journal

metrics = analyze(photo_path)
speech = transcribe(wav_path)
# P3 保存 metrics 和 speech，并按 example.json 组装单库快照。
journal = generate_log(snapshot)
Journal.model_validate(journal)
hits = search(authorized_snapshots, "安静")
```

- 入库时调用 analyze，返回 quality（0–1，0 禁选）、phash（16 位十六进制）和 fingerprint。指纹按路径、字节数和修改时间计算。上传后路径会变，建议 P2 提供原文件稳定指纹，由 P3 在当前用户范围内建立唯一约束，重复上传只加库关联。register 仅演示内存复用，不负责写库。相似图保留原片，选图时按 pHash 汉明距离 ≤5 排除。
- transcribe 接受 16kHz 单声道 PCM16 WAV。返回 clean_text 和 timestamps_ms（相对录音起点的 [开始,结束] 毫秒数组，标点无时间戳，混合语言以模型 token 为准）。空文本进待补声。模型加载或推理失败应由队列标记失败并重试。不能把失败当静音。P3 可单独保存时间戳，不传入日志快照。
- 生成输入见 [example.json](example.json) 和 [Library.schema.json](Library.schema.json)。ID 是字符串，时间用带偏移的 ISO 8601。每条语音列出本库绑定照片，自动绑定按整轮，补录用 manual。P3 先过滤已删除、未授权素材，跨库引用会被拒绝。
- 输出见 [data.json](../log/data.json) 和 [Journal.schema.json](Journal.schema.json)。P3 按 asset_ids 顺序在当前库解析图片，按 text 原话做 HTML 转义，避免暴露本地路径。full 单图、split 双图、text 默认文字在前。日期范围和计数仅统计入选项。Pydantic 额外校验日期、计数和重复图。空库、无原话或无可用配图抛 ValueError。
- 每段语音先选主图，候选少者优先，等量时手动绑定优先。仅用绑定图，时间邻近权重 0.4、质量 0.25、多样性 0.15。补录忽略时间差。长句（≥24 字符）或可用图≥4 再尝试第二张。按主图拍摄当地日期分组。没有独立合格图时可复用已绑定的同一主图并追加原话。若无法绑定可用主图，生成失败并提示调整绑定。
- search 接收已授权库快照列表和关键词，匹配原话、摘要、关键词、库名和日期。按照片返回 library_id、library_name、asset_id、date、voice_id、clean_text、more_voices、link、folded。每段语音第 3 张携带剩余结果，前端可用 folded 长度显示 +N。高亮由前端按原话和关键词绘制。无命中返回空列表。

## 联调前需共同确认

1. P2/P3 确认 WAV 封装、原文件指纹和带时区时间，以及 dawn/morning/afternoon/evening 枚举。
2. P3 确认按 asset_ids 取图、计数按入选项计算，并以 log/data.json 跑一次真实渲染。此项已用独立跨日样例联调。
3. 每天重新分组。仅当 text 紧接上一组、时间相同且唯一图片 ID 等于该组第一张图时，才作为续条，只追加原话。其余 text 开始文字在前的独立单图组。同日禁止再次展示已用图，包括非相邻复用、跨时间复用和复用双图的副图。示例见 [text.json](p3/text.json)。优先分配不同主图。多条原话只能共用同一主图时，首条正常展示，后续各用一条 layout=text 紧跟对应主图并引用同一图片 ID，保留各自 voice_id、原文及主图时间。photo_count 按不同图片 ID 计数，voice_count 按原话条数计数。同一主图只展示一次，时间只显示一次。每条原话单独转义展示，按 voice_id 关联语音。P3 7a4a024 的分组与模板支持此规则。无合格图或仅有相似图且不能引用同一主图时，明确报错并提示调整绑定。
4. 真人验收需 10 条普通话录音及人工字级起止标注、20 组人工认可配图。比较逐字起止误差 <150ms，配对至少 14/20。合成语音和单元测试均不计入该指标。

## 人工标注复测

在 media/.cache 下放置 cases.json 和对应 WAV，运行
`& $py -X utf8 -m media.evaluate media/.cache/cases.json`。
旧评测文件需要迁移。给 `pairs` 和 `recordings` 每一项补上非空字符串 `case_id`，去掉首尾空白后在各自数组内必须唯一。缺失、类型错误、空白或重复都会在生成和转写前被拒绝。两组可以复用编号，同一照片库和语音、WAV 路径或文件内容允许用于多种标注。编号检查只防止同一文件内同一编号重复计数，无法证明样本独立。

以下是格式示例，只有一组配图和一条录音，不能用于判定通过。

```json
{
  "pairs": [{
    "case_id": "photo-01",
    "library": {
      "id": "lib1", "name": "泉州三日",
      "assets": [{"id":"a1","captured_at":"2026-11-02T14:32:00+08:00","quality":0.85,"fingerprint":"demo1","phash":"aa55aa55aa55aa55"}],
      "voices": [{"id":"v1","recorded_at":"2026-11-02T14:31:57+08:00","asset_ids":["a1"],"binding_source":"auto","clean_text":"好"}]
    },
    "voice_id": "v1",
    "image_paths": {"a1": "photos/a1.jpg"},
    "acceptable_ids": ["a1"]
  }],
  "recordings": [{
    "case_id": "audio-01",
    "wav": "01.wav",
    "spoken": "好",
    "timestamps_ms": [[100, 340]]
  }]
}
```

顶层 pairs 数组的每项含 library（完整 example.json 对象）、voice_id 和 acceptable_ids（可接受的照片 ID 列表）。
默认正式模式 acceptance 要求每个 pair 提供非空 image_paths，覆盖全部有原话绑定且质量大于零的图片，按资产 ID 指向样本目录内的图片相对路径，并使用 analyze 更新质量分。此模式遇到模型或合格候选缺失会报错，每组必须满足 semantic_used=true 且 fallback_reason=null。仅测试基础评分时显式加 --mode baseline，此时忽略图片路径，passed 恒为 false。
recordings 数组每项含 wav（相对路径）、spoken（无标点、无空格的人工原文）和 timestamps_ms（逐字起止毫秒对）。
每组所有入选图均需在可接受列表内。文字或时间戳数量不符记为 null，不能通过。
仅在恰好 20 组配图和 10 条语音都满足上面的标准时返回 passed=true。请自行确保标注样本独立。

## 真人录音与实拍选图回归（2026-12-19）

| 检查 | 结果 | 门槛 |
|---|---|---|
| 普通话转写 | 10/10 条文字一致，164 字 | 忽略标点后整句一致 |
| 逐字起止 | 164/164 字，10/10 句，最大误差 110 毫秒 | 每个起止点均小于 150 毫秒 |
| Chinese-CLIP 选图 | 19/20 组 | 至少 14/20 |

[逐字误差明细](alignment.md)。本轮 41 项自动化测试全部通过，其中评审指定的两个模块共 32 项。

本机使用已缓存的 FunASR、Chinese-CLIP 权重和 media.evaluate。逐句最大误差（毫秒）依次为 60、110、100、50、90、60、60、60、90、60。第 5 条采用补录。录音按频谱预切后由录音人确认，修正代码时未修改人工标注。选图使用 31 张实拍图，每组 3 张候选，前 10 组来自转写，后 10 组使用拟写描述。第 20 组未命中，人工认可图被清晰度阈值排除。

本批样本参与算法调整，且部分照片跨组复用。以上为本地回归结果，不能推断独立测试集准确率。原始照片、录音、标注和模型缓存均不入库。P3 已完成本地渲染，Android 实机及公网部署仍待验证。
