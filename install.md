# 给 AI 的安装说明：Agent 中控台

你在帮用户把 Agent 中控台装到他们的 Windows 电脑上。它是一个桌面外壳，功能页由插件提供；只装它看不到业务数据。

## 守则

- 不确定就问用户，不猜。
- 一步失败最多重试一次，还不行就停下，把原样的输出给用户看。
- 不手改安装目录、设置目录里的文件，不用别的办法绕过安装脚本的检查。
- 不需要管理员权限，不要提权。
- 装前置软件、装插件、卸载、删数据，先问用户。

## 它会改什么

程序装到 `%LOCALAPPDATA%\Programs\AgentConsole`；设置在 `%LOCALAPPDATA%\AgentConsole`（含位置文件 `location.json`）；当前用户的开始菜单加一个快捷方式；默认再加一个**登录自启**快捷方式。

## 1. 查前置

- Windows 10 或 11。
- Python 3.13 以上且带 Tkinter：`python -c "import sys, tkinter; print(sys.version)"`。
- Edge WebView2 Runtime 118 以上（安装脚本会查，缺了在最后提醒）。

不满足就告诉用户缺什么，经同意再装：`winget install Python.Python.3.13`、`winget install Microsoft.EdgeWebView2Runtime`。装完开一个新终端。

## 2. 问用户

1. 要不要登录 Windows 时自动打开？不要就加 `-NoAutostart`。
2. 装完要不要现在打开窗口？要就加 `-Launch`。
3. 以前装过吗？装过就直接运行，位置和登录自启都照原来的；这次想改成自启的，加 `-Autostart`，想关掉的，另外运行 `install.ps1 -DisableAutostart`。

## 3. 安装

[Agent Console](https://github.com/Jiuhau/agent-console)（[Releases](https://github.com/Jiuhau/agent-console/releases)）、[Herdwarden](https://github.com/Jiuhau/herdwarden)（[Releases](https://github.com/Jiuhau/herdwarden/releases)）、[EmuWarden](https://github.com/Jiuhau/emuwarden)（[Releases](https://github.com/Jiuhau/emuwarden/releases)）。安装包名分别为 `agent-console-<版本>.zip`, `herdwarden-<版本>.zip`, `emuwarden-<版本>.zip`。从对应的 Releases 页面下载版本匹配的安装包，逐个核对 SHA-256。下面以中控台为例，换成实际文件名，把输出的 Hash 与该版本公布的值逐位比对。一致后再解压中控台或导入插件。

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath ".\agent-console-2.5.0.zip"
```

校验失败或缺少校验值时暂停安装，向用户确认来源。用户也可以提供源码目录。在含 `install.ps1` 的目录运行以下命令。

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

成功时退出码 0，输出里有 `Installed:`，还有一行 `Check it any time:`，那是带完整 Python 路径的体检命令。

## 4. 验证

运行上一步打印的体检命令，加 `--json`。默认位置下等于：

```powershell
python "$env:LOCALAPPDATA\Programs\AgentConsole\console_cli.py" doctor --json
```

退出码 0 且 `ok` 为 `true` 是装好了。否则把 `state` 为 `bad` 的项连同它的 `fix` 告诉用户。

## 5. 插件（用户给了安装包才做）

装插件等于让它的程序以用户身份运行。只装用户自己给的包，命令行装不会再弹确认，动手前先问。

```powershell
python "$env:LOCALAPPDATA\Programs\AgentConsole\console_cli.py" plugin install "<安装包.zip>" --json
```

`ok` 为 `false` 时把 `message` 和 `output` 给用户看；`next` 里的话要原样转告。

## 6. 向用户汇报

- 装到了哪里、版本、有没有设登录自启。
- 体检结果。
- 要用户亲手做的：打开中控台（没用 `-Launch` 时从开始菜单打开）；插件的 `next`；各 AI 的登录。
- 关掉窗口只是收进托盘，托盘右键「退出」才结束。

## 更新与卸载

- 更新：用新版安装包或源码重复第 3、4 步。开着的中控台要退出重开。
- 卸载：先不带 `-Apply` 运行（只预演），把输出给用户看，同意后再加 `-Apply`。

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\AgentConsole\uninstall.ps1"
```

它会连中控台装的插件一起卸（`-SkipPlugins` 不动插件）。设置和插件数据默认保留；`-RemoveData` 会删掉、找不回来，用户明确要求才加。
