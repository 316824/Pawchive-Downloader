# Android 启动闪退／选择目录卡死的日志收集

构建成功只能确认打包和静态兼容检查通过。Android 12 点图标即退出、Android 16 选目录后卡住，需要对应手机的实际崩溃或 ANR 日志来区分启动依赖、系统文件选择器、目录服务和线程阻塞，不能仅凭现象断定同一个原因。

请保留出问题的 APK 和应用数据，不要为了取日志卸载、清除数据或反复撤销目录权限；尚未导出的下载暂存文件可能因此丢失。

## 准备一次

1. 在 Windows 电脑从 [Android 官方 Platform Tools](https://developer.android.com/tools/releases/platform-tools) 下载 Windows ZIP，解压出整个 `platform-tools` 文件夹。不要只复制 `adb.exe`，它需要同目录的 DLL。
2. 把 `platform-tools` 放在项目根目录（与 `scripts` 文件夹并列），或者放进 `scripts` 文件夹。脚本也支持使用 PATH 中已有的 `adb.exe`，不会自动安装工具。
3. 在手机开启开发者选项与 **USB 调试**，使用可以传输数据的 USB 线连接电脑，解锁手机，接受“允许此电脑进行 USB 调试”的提示。无需 root。
4. 最简单的做法是只连接待测试的一台手机。脚本不会把手机序列号写进报告。

## Android 12：点图标立即退出

在项目根目录打开 PowerShell，执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\collect_android_diagnostics.ps1 -Scenario Startup
```

看到 `NOW tap the Pawchive icon` 后，在手机上点击软件图标，让问题再次发生。默认等待 45 秒后自动收集，无需按回车。手机已经打开软件时，不必强制停止；可正常返回桌面再点图标。如果没有重现，请重新运行，并在这 45 秒内复现。

## Android 16：选保存目录后卡住

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\collect_android_diagnostics.ps1 -Scenario Folder -RecordSeconds 90
```

看到 `NOW open Pawchive` 后，在手机打开软件、选择保存文件夹、确认系统授权，并保留卡住的画面，等待电脑提示收集完成。若系统弹出“应用无响应”，也请记录当时软件显示的文字，例如是否已出现“正在验证所选目录的写入权限”。

`RecordSeconds` 可以设为 15～180 秒。脚本只等待用户操作，不会自动停止应用、清理下载或重新授予权限。

## 结果与常见提示

- 结果位于 `scripts\diagnostics\Pawchive-场景-时间-随机标识.zip`，原始文本也保留在同名文件夹。
- 报告包含手机型号、Android/API 版本、CPU ABI、内存页大小、实际安装的版本号／内部构建号，以及最近的本应用日志、匹配的崩溃记录和 ANR 信息。电脑与设备的连接序列号不写入报告。
- 日志可能包含保存目录 URI、画师链接、文件名和系统线程状态。**先打开检查，遮去个人信息后再发送 ZIP**。不要发送签名密钥或密码。
- `ADB not found`：确认整个 `platform-tools` 文件夹位置正确，或显式指定 `-AdbPath 'C:\实际路径\platform-tools\adb.exe'`。
- `No authorized Android device found`：检查数据线、USB 调试与手机上的授权提示。
- 多台手机连接时，请先断开其它手机；熟悉 ADB 的用户也可通过 `-Serial` 指定设备，序列号仍不会写入报告。
- 没找到崩溃或 ANR 并不代表没有问题。收集系统报告可能受厂商限制，尚未弹出 ANR 时也可能没有记录；此时仍请保留 ZIP，并补充手机上的具体表现。

脚本每条 ADB 命令均有超时，不清除全局 logcat、不卸载应用、不清除应用数据，也不修改系统执行策略。命令里的 `-ExecutionPolicy Bypass` 只作用于本次 PowerShell 进程。

维护者可在未连接手机的情况下验证脚本自身的转义、进程超时和日志筛选逻辑：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\collect_android_diagnostics.ps1 -SelfTest
```

此检查不等同于手机功能验证。
