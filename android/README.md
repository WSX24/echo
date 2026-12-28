# 回声 Android · P2 采集

基于 dev 3b6d046 和 [统一接口 v0.1](../docs/接口文档.md)，对应 [Issue #1](https://github.com/WSX24/echo/issues/1) 的 hwlwc 分工。此模块包含用于验收的 Compose 界面，正式页面由 P1 接入。

## 运行

用 Android Studio 打开 android 目录，使用 JDK 17、Android SDK 34、Build Tools 33.0.1 和 Gradle Wrapper。最低 Android 8.0。Windows 下执行

```powershell
.\gradlew.bat :app:testDebugUnitTest :app:assembleDebug :app:lintDebug
```

将 app/build/outputs/apk/debug/app-debug.apk 安装到有后置摄像头和麦克风的设备。打开应用，输入库名，建库，点相机，首次选择是否自动录音。系统相机和麦克风权限按需请求。照片、录音、上传进度和映射保存在应用私有目录，无需读取系统相册。卸载会清除本地数据。

## 接入约定

- Main.kt 的 Libraries、Detail、SettingsScreen、CameraScreen 为 P1 的替换点。库目录名是本地 UUID，remote 保存 P3 返回的 library_id。库列表、详情开关和快捷入口共同使用 store.data 的 current，切换时调用 selectLibrary。新建库不自动选中。删除仅作用于本机。
- 自动录音使用 automatic，缺失代表未引导，默认关闭。Round 以单调时钟处理快门和超时，Burst 单独分组。Mic 写 16 kHz 单声道 PCM16 WAV。离开前台停止采集。补录限 1–60 秒。音频原声在详情中播放。
- 悬浮窗授权只在主动开启时申请。Bubble 前台服务只管理快捷键。长按 500 ms 触发系统触感，拖入底部红色垃圾箱松手关闭。系统触感设置可能影响震动。
- 未配置服务时可离线采集。在设置中填写可信 HTTPS 基址（含 /api/v1）和不含 Bearer 前缀的测试令牌，保存后在已有库点击「同步 / 重试」。测试凭证保存在应用私有偏好中，单设备单账号使用，勿切换服务器或账号复用本地映射。
- 配置后在退出相机、补录完成时自动同步。录音先完整落盘，再按最多 1800 ms 分片。每次进入相机新建拍摄轮次，若相邻快门相隔至少 5 秒则重开一轮。每轮最多给前三次快门分配缩略图名额，不受录音启停、授权结果或 4 秒连拍分组影响，后续仅登记元数据。失败后可重试，自动队列在应用运行时联网或下次启动联网后重放。没有常驻后台上传任务。
- 上传原片前调用 Upload.missingOriginals 分页读取云端状态，按 asset_id 去重，只有用户确认的照片才发送原片。普通超时重试复用已持久化的确认时间与请求键。云端已清理原片时失效旧回执，重新确认时生成新键。遇到 MISSING_ORIGINALS 终止该次上传，等待用户再次确认。P1 发起生成前需重新读取服务端详情和 revision。当前采集模块不提供日志生成、搜索及远端库恢复。

- 新照片在 JPEG 落盘后由后台线程计算完整文件的 SHA-256 摘要，随元数据持久化。重试使用保存值。旧记录继续使用已登记的指纹，避免同一客户端 ID 改变请求内容。跨库复用限同一用户，文件字节不同（包含 EXIF 变化）会产生不同指纹。

## 验证记录

本地 JDK 17 构建 Debug APK，通过 14 项 JVM 测试。覆盖默认关闭、无快门退出、5 秒边界及重开、手动停止、连续拍摄、4 秒分组、单库选择、长按与垃圾箱命中、WAV 头及大小。手势测试覆盖逻辑，系统触感、窗口和跨库切换的 Redmi 验证见真机记录。

### 真机验证进度

Redmi K70 Ultra（Android 16）已完成单机验证，详见[真机记录](Redmi-P2.md)。下列复测仍待完成。

- [ ] **另外两个品牌**。记录机型和系统版本，复测 Redmi 已通过的十连拍、两分钟自动录音、跨库归属、悬浮窗拖放与垃圾箱高亮、后台停录、权限拒绝和补录时长边界。核对切换、取消、删除后的列表与详情状态。
- [ ] **三品牌验收**。逐机用正立文字核对成片方向，检查扬声器听感、开头是否丢字。Redmi 首批可用 PCM 仍未达到 120 ms 以内，开麦调用返回时间不能代替首批数据时间。首次提前停录疑似触发停止按钮，未最终证实，继续跟踪。
- [ ] **整机与公网**。已在本地 HTTPS 验证分片重试、原片清理后重传、绑定及 revision 更新。仍需正式公网环境、整机断网重连、真实出行素材和 P1 正式页面全流程验收。

后端和媒体测试合计 93 项。31 项包含 28 项 server.test_app 和 3 项 media.test_handoff；另外 62 项来自 media.test_asr、media.test_evaluate、media.test_media、media.test_ranking，不重复计算交接测试。

### 独立真机回归

在 android 目录执行以下命令。QA 包名带 .qa 后缀，和日常应用分开。仅在设备本人同意拍照和录音、场景无隐私内容时运行。保持设备解锁，首次启动 QA 版，授予相机、麦克风和悬浮窗权限，服务地址留空。未授权悬浮窗会跳过跨库用例。

```powershell
.\gradlew.bat -PechoDeviceTest :app:assembleDebug :app:assembleDebugAndroidTest
adb install -r -t app/build/outputs/apk/debug/app-debug.apk
adb install -r -t app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
adb shell am start -n com.wsx24.echo.qa/echo.Main
# 按上述说明完成权限设置后运行
adb shell am instrument -w com.wsx24.echo.qa.test/androidx.test.runner.AndroidJUnitRunner
```

套件创建临时库并在测试后清除。普通内测版构建勿加 -PechoDeviceTest。详细结果与限制见 [真机记录](Redmi-P2.md)。

### 原片清理与文件复用联调

先安装上面的 QA 主包和测试包。确保 adb 在 PATH 中且只连接一台授权设备。在仓库根目录使用安装了 server/requirements.txt 与 cryptography 的 Python 环境执行以下命令。

```powershell
python -m android.test_p3_usb
```

脚本只监听电脑回环地址 18787，经 adb reverse 连接手机。使用临时 TLS 证书、隔离数据库和两个仅供测试的账号，关闭 ASR 与渲染 Worker。测试验证同文件重复登记、跨库复用、账号隔离、清除原片后刷新与重传、409 后换键重传，以及 122 秒合成静音 WAV 的 68 片传输和重组。正常结束时自动移除端口映射和临时目录。

麦克风拒绝场景需单独执行。确保 QA 版有相机权限，麦克风设为拒绝且不再询问，在此状态运行以下命令。其他录音用例请在已授权环境执行。

```powershell
adb shell am instrument -w -e class echo.CaptureDeviceTest#thumbnailsAfterPermissionDenied com.wsx24.echo.qa.test/androidx.test.runner.AndroidJUnitRunner
```

### 两分钟自动录音专项

只在设备本人同意且镜头和周围环境适合采集时显式启用。QA 服务地址必须留空。每约 3.2 秒拍一张，自动停录后验收 WAV、绑定、缩略图数量和静音播放进度。真机素材不会传到电脑或远端。

```powershell
adb shell am instrument -w -e longCapture yes -e class echo.CaptureDeviceTest#twoMinuteRecording com.wsx24.echo.qa.test/androidx.test.runner.AndroidJUnitRunner
```

### 真实 Worker 的 USB 联调

在仓库根目录，使用包含 P3 依赖、cryptography、P4 ASR 依赖和 Playwright Chromium 的隔离环境。先下载并预热 P4 的 paraformer-zh、fsmn-vad、ct-punc 模型。若要验证语义路径，按 media/README.md 准备指定版本的 Chinese-CLIP。安装独立 QA 包及测试包，确保 adb 可用。

```powershell
# 使用本机已安装、含中文且允许用于渲染的 TTF 或 OTF 字体。请按实际路径修改。
$env:ECHO_FONT = "C:/Windows/Fonts/NotoSansSC-VF.ttf"
if (-not (Test-Path -LiteralPath $env:ECHO_FONT -PathType Leaf)) { throw "请设置有效的中文字体文件路径" }
python -m android.test_p3_usb --speech ./fixture.wav --query 安静 --output ./sample.png
```

仅使用为测试生成的 16 kHz 单声道 PCM16 WAV，长度须超过 1.8 秒，并确保包含预期搜索词。测试期间，音频由临时回环服务提供给 QA 包。手机用实际 Upload 代码发送分片和测试图案，电脑端脚本查询转写、搜索、发起生成、校验长图尺寸并以未登录身份读取分享页和配图。服务关闭后临时分享链接失效。此测试不覆盖正式页面、公网或真实拍摄素材。

### 停录诊断

在专用测试设备运行 adb logcat -s EchoCapture:D。用 session 关联录音启动、快门、停录请求及释放。elapsedMs 为该次启动以来的单调时钟毫秒数。日志不记录语音、照片内容或服务令牌。

- timeout 是最后一次快门后的定时器。expired 表示定时器尚未执行时，新快门已经越过 5 秒边界。
- stop_button 是相机的「说完了」，manual_button 是结束补录，manual_limit 和 manual_sample_limit 分别是计时上限与样本上限。
- on_pause、back、back_button、detail_back、shortcut、open_camera 和 camera_error 区分失去前台、返回、入口切换和相机故障。
- start_error 表示开麦失败。read_error 记录非正读取结果；reason=error 同时给出阶段与异常类别。补录不足 1 秒也会被拒绝，不能仅凭 failed=true 判断麦克风故障。
