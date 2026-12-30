# Codex 周额度浮窗

Windows 桌面小工具，跟随 Codex 窗口显示周余量、预计可用 Token 和下次重置时间。每轮对话结束后，可单独提示本轮预估消耗。当前版本为 **2.5.0**。

**[下载 Windows x64 便携版（ZIP，16.3 MiB）](https://github.com/Sildild/Sildild/raw/refs/heads/main/CodexQuota/CodexQuota-2.5.0-Win64.zip)** · [完整使用说明](使用说明.txt) · [第三方声明](ModelTool-NOTICE.txt)

<img src="./quota.png" alt="展开状态下的周余量、重置时间与用量倍率，图中为演示数据" width="340">

*界面使用演示数据。本工具为第三方项目，与 OpenAI 无隶属关系。*

## 开始使用

1. 下载便携包，完整解压到可写目录，保留同级的 `_internal` 目录。启动 `CodexQuota.exe`。Windows 10 / 11 x64 上无需另装 Python。
2. 在本机使用已登录的 Codex 桌面端。首次启动会扫描本机历史日志。没有周读数时，请等待 Codex 写入新的用量记录。
3. 拖动可固定位置，双击空白处查看明细，单击套餐标签切换估算档位。右键可恢复跟随、切换显示模式、查看上轮用量或退出。

## 怎样看数值

- **周余量**取自日志里的周窗口。带有 ≈ 的小数和剩余 Token 来自本机估算，准确余额以账户用量页为准。
- **倍率**表示估算整周 Token 与比较基准的比值。可从历史用量学习基准，也可手动指定。缓存比例、模型和其他设备用量都会影响结果。切换档位只影响本地换算。
- **单轮提醒**同时列出本轮 Token 和对整周额度的估计消耗。显示 ≈0.036% 表示约用掉整周额度的 0.036 个百分点。

## 数据与可选功能

- 程序读取 `%USERPROFILE%\.codex` 下的本地会话日志，也支持 `CODEX_HOME`。统计数据库、设置与导出文件保存在 `%LOCALAPPDATA%\CodexQuotaWidget`。请勿公开自己的日志、缓存或用量明细。
- 浮窗使用 Windows 辅助功能接口识别当前会话及界面选中的模型。基本用量统计不需要提供 API 密钥。
- **可选的模型指纹检测**需要 Node.js 22 或以上版本。首次检测时从 ModelTool 下载校验过的参考文件。点击检测并确认后，程序会在当前对话里发送一条测试消息，会消耗额度并留下记录。匹配结果只表示与参考样本的相似度。
- 便携版未签名。退出程序后可以移除解压目录，本机统计数据会单独保留。

## 从源码运行

在此目录打开 PowerShell。开发测试使用 Windows x64 和带 Tcl/Tk 的 Python 3.13。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\pythonw.exe app\start.pyw
```

运行测试、打包和校验下载文件可分别执行以下命令。构建脚本会重新生成 `dist\CodexQuota` 目录和 `dist` 下的 ZIP，不会覆盖本目录中的发布包。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe build.py
Get-FileHash .\CodexQuota-2.5.0-Win64.zip -Algorithm SHA256
```

本目录所附 ZIP 的 SHA-256 为 `FA0FB57423A2B2B42961C2C71E72848BCEE296B5BAB57EECC278B1F21BA411F9`。自行构建的文件可能因环境和构建时间不同而有不同校验值。
