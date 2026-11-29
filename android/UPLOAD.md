# Android 构建、下载与长期发布步骤

沿用此前成功使用的 **GitHub Actions + 原发布签名**，不需要在电脑重新搭建 WSL 或 Docker。Windows EXE 不参与此次构建。

## 1. 上传安卓修复源码

本地安卓目录为 `Z:\PawchiveAndroid`。发布前先检查交付目录中的 `ANDROID_VALIDATION.json`，确认 `apk_built`、`android_12_device_tested` 的实际状态；没有成功构建时，目录内不会用旧 APK 冒充新安装包。

请按交付目录的 `ANDROID_UPLOAD_FILES.txt` 上传列出的源码文件，**保留相对目录结构**。不要上传 `.git`、`.android-build`、缓存、`Z:\PawchiveSigning`、密钥库或密码。Android 的存储辅助模块、测试与构建配方也必须一起上传，只替换 `main.py` 不够。

推荐使用已有的 GitHub Desktop 仓库：

1. 打开对应 `316824/Pawchive-Downloader` 仓库，点击 **Fetch origin**。如果有 **Pull origin**，先处理本地未提交修改，再拉取最新代码；不要强制推送旧历史。
2. 将清单中的本地文件复制到这个已更新的仓库，覆盖对应路径。不要复制交付目录的 `.git`。
3. 在 Changes 中确认只包含 Android 入口、存储辅助模块、Android 文档、测试、配方和构建工作流。不要混入未准备发布的 Windows EXE 或签名文件。
4. 填写提交说明，例如 `Fix Android 12 storage permission and async folder validation`，点击 **Commit to main**，再点击 **Push origin**。
5. 到 GitHub 仓库网页确认 `main.py` 旁有 `mobile_storage.py`，并且 `.github/workflows/build-android.yml` 已是新内容。

也可以在 GitHub 网页使用 **Add file → Upload files**，按清单逐个文件上传到对应文件夹。`.github/workflows` 和配方子目录应单独核对，不能全部拖到仓库根目录。上传后打开文件确认路径和内容正确。

## 2. 检查原签名配置

仓库网页打开 **Settings → Secrets and variables → Actions**。应已经存在：

- `ANDROID_KEYSTORE_BASE64`：原 Android 发布密钥库。
- `ANDROID_KEYSTORE_PASSWORD`：原密钥库密码。

已有配置无需更换。Secret 界面不会重新显示旧密码，这属于正常行为。密钥别名仍为 `pawchive-release`。不要把密码写进工作流、README、Issue 或 Release 说明。

## 3. 先只构建测试 APK

上传相关源码到 main 后可能已自动触发一次构建，可直接使用该次成功结果，无需重复点运行。需要手动重建时：

1. 打开仓库的 **Actions**。
2. 左侧选择 **Build Pawchive Android APK**。
3. 点击 **Run workflow**，分支选 `main`。
4. 保持 **publish_release 未勾选**，`release_tag` 留空，点击绿色 **Run workflow**。
5. 打开新出现的运行记录，等待 `build` 任务成功；`publish` 跳过是正常的。
6. 页面底部 **Artifacts** 下载 `PawchiveDownloader-release-APK` ZIP。
7. 解压以下文件到 `Z:\PawchiveAndroid\`：

   - `PawchiveDownloader-Android-arm64-v8a.apk`
   - `PawchiveDownloader-Android-arm64-v8a.apk.sha256`
   - `native-api-31-check.json`

可用 PowerShell 核对下载完整性：

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath 'Z:\PawchiveAndroid\PawchiveDownloader-Android-arm64-v8a.apk'
Get-Content -LiteralPath 'Z:\PawchiveAndroid\PawchiveDownloader-Android-arm64-v8a.apk.sha256'
```

两个 SHA256 应一致。工作流会验证签名、APK 最低系统版本、ARM64 库和 API 31 原生依赖；任何一项失败都不会产生可发布附件。失败时打开红色步骤读取原因，不要把检查改成跳过或直接降低 Manifest 的数字。

## 4. 在 Android 12 手机上测试

使用原签名覆盖安装，依次验证：启动；选择新建的 `Download/Pawchive` 子目录；授权后界面仍能响应；下载少量图片及附件；中文图集目录和文件名；完成后在文件管理器确认；退出重开后再次保存；撤销目录权限后能看到清晰的失败提示。

保存失败时请保持当前会话，重新选择目录后点击“重试保存已下载文件”；核对已经导出的文件没有重复复制。该入口不是重启后的任务恢复，不要为了重试退出、卸载或清除应用数据。

若出现 ANR 或启动失败，记录机型、系统版本、APK 来源及具体阶段。有条件时提供移除个人信息后的 `adb logcat`。构建通过不等于真机测试通过。

## 5. 发布一次，供用户长期下载

### 直接发布已经测试的同一个 APK（推荐）

1. 仓库打开 **Releases → Draft a new release**。
2. 创建独立 Android 标签，例如 `Android-v1.0.1`，目标分支选 `main`。后续版本使用新的标签。
3. 标题可写 `Pawchive Downloader Android v1.0.1`。
4. 说明最低系统为 Android 12、ARM64，并写明本次目录授权与响应性修复。不要声称未经测试的机型已经验证。
5. 在 **Attach binaries** 上传已测试的 APK、同名 SHA256，以及兼容检查报告。不要上传 ZIP 内的源码代替 APK。
6. **不要将 Android 发布设为 Latest**，保留 Windows 最新版入口。核对附件后点击 **Publish release**。
7. 使用未登录 GitHub 的浏览器打开 Release，确认 APK 附件可以下载。

### 后续可用工作流自动发布

在 **Run workflow** 中勾选 `publish_release`，并填写完整三段标签，如 `Android-v1.0.2`。构建和检查成功后，单独的 `publish` 任务会创建对应 Android Release 并上传 APK 与 SHA256，不改 Windows 的 Latest。此操作会直接公开 APK，适合已确认源码稳定的版本。

为避免意外覆盖，工作流不会替换已发布的同名附件。若复用了已有标签并提示附件冲突，应先确认版本安排；通常应使用新的 Android 标签，而不是删除已供用户下载的旧安装包。

## 6. 关于 90 天期限

公开仓库的 Actions Artifacts 最多保留 90 天，当前工作流已请求 90 天；仓库策略可能进一步限制它。**Releases 附件不使用这一过期规则**。正式 APK 放在 Release 后，只要不删除发布和附件，就不需要为了防过期反复上传。

参考：[GitHub Releases](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)、[Actions 产物保留设置](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository)。
