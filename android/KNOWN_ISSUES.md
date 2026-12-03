# Android 真机验证状态（2026-12-04）

签名测试 APK（versionName `0.1`、versionCode `1501`，构建提交 `cda08d2`）已收到 OPPO Android 12 的实际启动日志，确认仍有启动问题，暂不适合正式发布。构建、签名和原生 API 检查通过，并不等于实际启动及系统交互通过。

| 测试设备 | 反馈 | 当前处理 |
| --- | --- | --- |
| OPPO A92s（PDKM00），Android 12 / API 31 | 构建 1501 在进入 Python 界面前退出 | 日志确认 QtLoader 找不到 `nativeLibraryDir/QtCore.abi3.so`。APK 内三个 PySide 预载库没有 `lib` 前缀，Android 12 发布安装规则不会提取。构建钩子已将原生别名改为 `libQtCore.abi3.so` 等，并同步预载清单；Python 包内模块名不变。修复必须进入新构建并在该设备复测，构建 1501 不可用于判断修复效果 |
| iQOO Neo11，Android 16 | 旧构建 1401 确认保存位置后界面无法操作 | 用户于 2026-12-03 确认构建 1501 选择目录正常；保留 Qt 父类 `onActivityResult` 首条转发补丁。新包仍应复测启动、目录授权及实际文件导出 |
| iQOO Neo11，Android 16 | 构建 1501 扫描时报 `CERTIFICATE_VERIFY_FAILED / unable to get local issuer certificate` | 为 Android 的 Python HTTPS 请求显式携带并加载 certifi CA 根证书。保留证书链与主机名校验；扫描、封面和原文件共用 HTTPS 入口。新包需要复测实际网络与文件导出 |

Qt 补丁只修改 Android 启动与打包层；HTTPS 入口通过独立适配器加载 CA，保留原有扫描、下载、编号、相对目录、持久授权和导出重试函数体。补丁在 Gradle 编译前应用到最终分发目录；实际 APK 校验既检查 Qt 父类回调早于任何条件分支和提前返回，也解析最终 `resources.arsc`，确认每个 Qt 预载目标存在且名称符合发布版原生库的安装规则，并验证 Python 载荷确实包含可读取的 CA 证书与 HTTPS 适配器。

本次日志为 `Pawchive-Startup-20261203-200300-e6364c.zip`，不包含 Android 16 的 ANR 现场。日志中的 `EXIT_SELF / status 255` 与 QtLoader 失败后的 `System.exit(-1)` 一致，而不是已经进入下载线程后崩溃。需要新增复现证据时，请使用 [日志收集步骤](DIAGNOSTICS.md)。新包构建通过后仍需两台设备复测，再决定是否发布 Release。
