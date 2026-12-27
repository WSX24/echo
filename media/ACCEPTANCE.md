# P4 素材处理验收报告

第五轮专项通过。对应提交为 `aa961175ba6040a17a0ec218578600426632d735`，已核对锁定的 media Python 文件与该提交一致（忽略换行符）。本次修改后的复跑单列为开发回归。Android 三品牌实机、真实出行全流程和公网部署未验收，Issue #1 仍开放。

## 第五轮独立录音验收与配图回归

**2026-12-27 首次运行通过。** 新录音转写 10/10 句与参考一致（忽略标点），时间对齐 93/93 字、10/10 句通过。逐字起止最大绝对误差 133 ms，门槛为严格小于 150 ms。配图沿用首轮 60 张图片，命中 19/20 组，超过 14 组门槛。20 组均启用语义评分，第 14 组未命中。

录音 76–85 按原音和波形预切，未使用待验模型预切。人工导出中 12 个字的区间有调整，81 个沿用预切。预测前锁定代码、录音、标注及选图输入，运行后再次核对文件哈希并从首次明细复算误差。前四轮调试数据未计入本轮录音成绩。

| 句号 | 实录 | 最大误差（ms） | 结果 |
|---|---|---:|---|
| 01 | 早市的摊位已经摆满了水果 | 80 | 通过 |
| 02 | 小狗趴在沙发旁边 | 60 | 通过 |
| 03 | 昨晚的雨一直下到清晨 | 80 | 通过 |
| 04 | 我们在桥头等公交车 | 100 | 通过 |
| 05 | 这条小路通向村口 | 100 | 通过 |
| 06 | 姐姐推开了阳台的门 | 100 | 通过 |
| 07 | 风吹动了白色的窗帘 | 90 | 通过 |
| 08 | 花坛里飞来两只蝴蝶 | 50 | 通过 |
| 09 | 我把钥匙放在抽屉里 | 80 | 通过 |
| 10 | 走到路口就能看见大海 | 133 | 通过 |

锁定清单 SHA-256 为 b4faed56f2ea396fc77683424e3f9d9b2c4cd95bbb12a1ec6e1952c164de2dc8。


Windows，Python 3.10.11。2026-12-27 本机时间 11:25:44 锁定，11:26:39 首次结果落盘。录音、照片及标注由作者本机保管。持有原件时，用上述提交及本地权重执行 `python -m media.evaluate 独立验收输入.json --mode acceptance`，路径指向含配图及 WAV 的样本目录。

| 文件 | SHA-256 |
|---|---|
| P4-独立验收-05-逐字标注.json | baf74787d3ff1d70c09be03dfff8047ba6c2f5a582ef0a5286954b00c5e849f2 |
| 独立验收输入.json | ffa18875435ee9a784a1825e30dbd75ba48c3bc7c0759ba13745d20752171223 |
| 首次验收结果.json | 5a73cc584525f11a82452727da5d8a9cf1d86c8599e5ef4f64e0f78ac7066b4e |

首次输出（仅压缩空白）

```json
{"mode": "acceptance", "pairs": [true, true, true, true, true, true, true, true, true, true, true, true, true, false, true, true, true, true, true, true], "correct": 19, "max_errors_ms": [80, 60, 80, 100, 100, 100, 90, 50, 80, 133], "passed": true}
```

## 复审修改后的开发回归

第五轮原录音复跑 10/10，93 字，逐句最大误差与上表一致。没有重新统计配图成绩。撤销默认短语替换后，第三轮第 2 句仍把“夹”识别为“加”。既往四轮全通过的开发结果不再代表当前版本。

合成 PCM16 测试使用已知发声边界与模拟解码结果，覆盖 1–4 音节、低音量、提前及延后、连续弱音、宽带噪声、点击声和中英混读。提前补偿只适用于末字附近可观察到持续周期信号且随后安静的情况。周期性环境音仍可能误判。真人混读只验证文字和时间段结构，未验证逐字毫秒精度。

## P3 联调与合并顺序

[脱敏的安装与测试输出](verification.md)

先评审 P4，合入 dev 后由 P3 同步 dev，再按下列命令从干净环境复验同仓库 media。P3 单独检出时仍固定 51b5c62，不能用于认定本次接入。两个分支尚未合并。本地预验使用 P3 `7a4a024c0510afdd84893c4e0aeced6f343ea78b` 的 server 与本次修改的 media，未设置 PYTHONPATH。P3 已有 groups、read_journal 和模板支持独立 text 与相邻续条，保留原枚举。

```powershell
git rev-parse HEAD
$env:PYTHONPATH = $null
uv venv --python 3.10
$py = (Resolve-Path .venv/Scripts/python.exe).Path
& $py -m server.install
uv pip install --python $py httpx
& $py -m playwright install chromium --only-shell
& $py -c "import media; print(media.__file__)"
& $py -m unittest discover -s media -t .
& $py -m unittest -v server.test_app media.test_handoff
```

- 隔离环境中 P4 65 项通过。P3 与交接测试共 31 项，包含 3 项交接测试，不与 P4 项数相加。无私有数据运行 30 项通过，1 项真实录音按设计跳过。按 P3 README 配置真实录音、原图、搜索词和 ECHO_TEST_SEMANTIC=1 后，31 项均通过。
- 本机首次直接启动缺少 Chromium 1260，3 项渲染失败。改为显式指定已安装的 Chromium 1248 后得到上述结果。安装程序选择 Using media from this checkout，导入路径为隔离目录下的 media/__init__.py。真实权重由本机缓存提供。远端 CI 结果需另查。
- 跨日样例传入 3 条授权图片路径。worker 日志为 `semantic_used=True fallback_reason=None`。Chromium 生成 2160 × 4320 长图，2 张图、3 条原话，第一张图只显示一次并保留两条文字。临时分享页及两张图片均返回 HTTP 200。测试覆盖同用户跨库去重、不同用户隔离及搜索。未公开真实音频、照片或临时分享地址。

[历史开发回归（不替代独立验收）](HISTORY.md)
