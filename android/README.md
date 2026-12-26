# 回声 Android · P2 采集

基于 dev 173f854 和 [统一接口 v0.1](../docs/接口文档.md)，对应 [Issue #1](https://github.com/WSX24/echo/issues/1) 的 hwlwc 分工。此模块包含用于验收的 Compose 界面，正式页面由 P1 接入。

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
- 配置后在退出相机、补录完成时自动同步。录音先完整落盘，再按最多 1800 ms 分片。每轮取前 3 张缩略图，其余仅登记元数据。失败后可重试，自动队列在应用运行时联网或下次启动联网后重放。没有常驻后台上传任务。
- 原片单独确认，仅发送确认时列出的本地缺失文件。取消后已成功的文件保留，重试原片需再次确认。P1 发起生成前需重新读取服务端详情和 revision。当前采集模块不提供日志生成、搜索及远端库恢复。

## 验证记录

本地 JDK 17 构建 Debug APK，通过 10 项 JVM 测试。覆盖默认关闭、无快门退出、5 秒边界及重开、手动停止、连续拍摄、4 秒分组、单库选择、长按与垃圾箱命中、WAV 头及大小。手势测试覆盖逻辑，系统触感及窗口显示需真机验证。

待实测项目

- [ ] 三个不同品牌的手机记录型号和系统版本，验证拍照方向、连续 10 张、相机进入至首个音频帧小于 120 ms、两分钟长录音与回放。
- [ ] A 库开启悬浮窗，B 库从应用内拍照，再从悬浮窗拍照，核对各自归属及返回路径。切换、取消、删除后检查列表与详情一致。
- [ ] 普通拖动、原地长按、移出垃圾箱、命中松手、授权拒绝、后台切换、首次引导和补录上下限。
- [ ] 使用 P3 实际地址和测试账号验证空库、断网重连、部分分片重试、原片取消、重复上传、录音绑定与详情 revision。使用一次真实出行素材联调。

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
