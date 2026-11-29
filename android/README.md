# Pawchive Downloader · Android

扫描 Pawchive 画师主页、预览封面和标题，选择图片及直链附件，保存到手机上授权的文件夹。安卓与 Windows 分别构建：手机请下载 APK，电脑请阅读 [Windows 使用说明](../windows/README.md)。

## 下载与安装

优先打开 [GitHub Releases](https://github.com/316824/Pawchive-Downloader/releases)，找到 Android 发布，展开 Assets，下载 `PawchiveDownloader-Android-arm64-v8a.apk`。Source code.zip 是源码，不是安装包。

本轮构建把最低系统版本明确配置为 **Android 12（API 31）**，原生编译接口也设为 API 31。当前只打包 **ARM64 / arm64-v8a**，不包含 32 位或 x86 系统。工作流会检查最低 SDK、原生库架构和 API 31 原生符号。静态检查不能代替真机测试，请以具体 APK 的验证记录为准；构建配置不代表所有机型均已实测。

在手机文件管理器中打开 APK，按照系统提示允许当前来源安装。更新请使用原签名的正式 APK；不要仅为解决签名冲突直接卸载，卸载会删除应用私有缓存和设置，应先保存需要的暂存内容。

## 快速开始

1. 输入完整画师主页，例如 `https://pawchive.pw/fanbox/user/76050360`。
2. 点击“选择保存位置”，在 Android 系统目录选择器中选择一个专用子文件夹，点击“使用此文件夹”并授权。返回后，应用在后台检查写入能力，成功后才允许下载。
3. 选择“从新到旧”或“从旧到新”，决定是否按图集标题分文件夹、是否启用编号。
4. 保持“先扫描标题并选择下载图集”开启，然后开始。扫描时可暂停、继续，或结束当前扫描后查看已获取的图集。
5. 在预览中勾选需要的图集，确认下载。应用显示当前文件的进度、图集序号和日志。
6. 下载后仍需等待“正在保存到手机”的阶段结束。显示文件已保存到所选文件夹后，才表示该批次导出完成。

安卓端保留既有下载和编号行为：按标题保存时使用独立图集文件夹；平铺时处理同名文件，开启编号后按该批次日期顺序编号。安卓没有 Windows 的托盘、任务栏进度、画师订阅、OTA 和桌面下载队列，请按本页说明使用。

## 保存目录与权限

推荐新建 `Download/Pawchive`、`Documents/Pawchive` 或 SD 卡内的专用子目录。Android 11 及以上通常不能直接授权内部存储根目录、Download 根目录、Android/data 和 Android/obb。若“使用此文件夹”不可选，请进入允许访问的子目录。

应用保存 `content://` 目录 URI，通过系统文档接口读写，不猜测转换成 `/storage/...` 真实路径，也不要求“所有文件访问权限”。目录检查、子目录创建和文件导出放在后台执行，界面通过信号接收结果。重新启动后会复用并重新验证已保存的授权。

旧版可能只获得持久读取权限。更新后请重新选择一次目录并确认写入授权。系统撤销权限、SD 卡移除或目录被删除后，也要重新选择。校验失败会显示 **“无法写入该目录，请选择其他文件夹”**，不会继续将该目录当作有效保存位置。

文件先下载到应用私有暂存区，再导出到授权目录。保存失败时，已下载内容保留在暂存区；保持本次应用会话，重新选目录后点击“重试保存已下载文件”。重试会核对本批次已成功导出的内容，避免重复复制。这个重试入口仅限当前会话，不是重启后的断点恢复；此时不要退出、卸载或清除应用数据。手机需有足够空间容纳暂存和最终文件。长时间下载请保持网络稳定，并根据手机后台管理设置允许应用继续运行。

## APK 为什么会过期

Actions 构建产物和 Release 附件是不同渠道。公开仓库的 Actions 产物最多保留 90 天，仓库策略可能使实际期限更短；更改设置不能恢复已过期文件。旧运行显示 Success，不表示其附件永久存在。

正式 APK 应上传到 **GitHub Release → Assets**。Release 附件不使用 Actions 的 90 天过期规则，只要发布和附件未被删除，就不必反复构建上传；公开附件可以直接下载。

临时使用 Actions：登录 GitHub → [Build Pawchive Android APK](https://github.com/316824/Pawchive-Downloader/actions/workflows/build-android.yml) → 最近绿色成功记录 → Artifacts → PawchiveDownloader-release-APK。解压后取出签名 APK。Artifacts 为“—”时请选择更新的运行或查看 Releases。

## 维护者：构建与长期发布

详见 [Android 上传与发布步骤](UPLOAD.md)。本地构建需要可用的 Linux/macOS 工具链；Windows 可使用能正常启动的 WSL2 或 Linux 容器。仅安装 Docker 客户端而没有运行 Linux 引擎，不能封包 APK。

沿用 GitHub Actions Secrets：ANDROID_KEYSTORE_BASE64 保存原发布密钥，ANDROID_KEYSTORE_PASSWORD 保存密钥密码。密钥别名为 pawchive-release。不要把密钥、密码或 Base64 文本上传到源码或 Release。

工作流支持手动构建，也支持在明确勾选 publish_release 后，将通过检查的 APK、SHA256 和检查报告发布到独立 Android Release；不将安卓发布设为 Windows 的 Latest。

## 验证与反馈

本轮会进行离线线程、权限拒绝、URI 路径、目录导出和构建配置测试。APK 仍需实际构建，并在 Android 12 真机上验证启动、选择目录、中文路径、重启后授权和最终文件导出。未完成的构建或真机测试会在交付记录中注明。

反馈时请提供 APK 来源、手机型号、系统版本，以及停在选择目录、验证目录、下载还是保存阶段。提供 adb logcat 时移除个人信息，不要提交签名密码。

技术依据：[Android 文档存储与持久授权](https://developer.android.com/training/data-storage/shared/documents-files)、[Qt Android 部署](https://doc.qt.io/qtforpython-6/deployment/deployment-pyside6-android-deploy.html)、[GitHub 产物保留策略](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository)、[GitHub Releases](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)。
