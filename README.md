# Agent Console（Agent 中控台）

Agent Console 是面向 Windows 的轻量多 AI CLI 桌面中控台外壳，直驱官方 CLI、不做订阅反代，配合插件一站统筹多账号真实额度、看板派活、跨家接力、上下文自动续窗与模拟器独占门禁。

![MIT License](https://img.shields.io/badge/License-MIT-green)
![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4)
![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-3776AB)
[![GitHub Release](https://img.shields.io/github/v/release/Jiuhau/agent-console)](https://github.com/Jiuhau/agent-console/releases/latest)

**简体中文** · [English](README.en.md) · [日本語](README.ja.md)

![额度](docs/images/quota.png)

*截图均使用演示数据，无真实账号。额度页由可选插件 Herdwarden 提供。*

## 外壳与插件

[Agent Console](https://github.com/Jiuhau/agent-console) 提供中文界面、导航、顶栏、深浅主题、托盘、待处理汇总、初次设置和插件管理。业务页面和数据由独立发布的插件提供。缺少插件时，占位页列出依赖和安装步骤。

| 插件 | 页面与功能 |
| --- | --- |
| [Herdwarden](https://github.com/Jiuhau/herdwarden) | 额度、工作台、派活。查看账号剩余额度、窗口和后台任务，按账号和模型分配任务。 |
| [EmuWarden](https://github.com/Jiuhau/emuwarden) | 模拟器。查看本机 Android 模拟器的运行状态和使用者，控制启停。 |

![初次启动](docs/images/first-run.png)

*仅安装外壳时的「开始使用」页。*

## 核心能力

| 功能 | 行为 |
| --- | --- |
| 待处理 | 汇总插件上报的待办，铃铛和托盘图标显示数量。 |
| 后台运行 | 关闭窗口后保留托盘进程。右键托盘图标选择「退出」结束程序。 |
| 接口监控 | 自动重启插件声明需监控的接口。连续失败时提示原因和日志位置。 |
| 回滚 | 插件安装或更新失败时恢复原状态。 |
| 诊断 | 只读检查依赖、程序文件、快捷方式和插件。 |

## 前置要求

- Windows 10 / 11
- Microsoft Edge WebView2 Runtime 118+
- Python 3.13+（含 Tkinter，无需额外 Python 包）

尚未在未预装运行库的全新系统上验证。

## 安装

### 一行快速安装

在 PowerShell 5.1 或 7 中运行。命令直接执行主分支的未签名脚本，建议先阅读脚本。默认安装并启动最新正式版外壳。所有选定的 ZIP 均须与各自发行版的 SHA256SUMS.txt 完全匹配，才会开始安装。

```powershell
& ([scriptblock]::Create([Text.Encoding]::UTF8.GetString((Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/Jiuhau/agent-console/main/scripts/bootstrap.ps1' -ErrorAction Stop).RawContentStream.ToArray()).TrimStart([char]0xFEFF)))
```

把参数追加到命令末尾。用 `-DryRun` 离线预览，用 `-Version 2.5.0` 指定外壳版本，用 `-WithPlugins @('herdwarden','emuwarden')` 选装两个插件的最新正式版。安装后按插件的「下一步」完成配置。引导脚本也接受 `-InstallDir`、`-DataDir`、`-NoAutostart` 和 `-NoLaunch`。

### 手动下载核验安装

从[最新发行版](https://github.com/Jiuhau/agent-console/releases/latest)下载 `agent-console-<版本>.zip`。插件包分别为 [Herdwarden](https://github.com/Jiuhau/herdwarden/releases) 的 `herdwarden-<版本>.zip` 和 [EmuWarden](https://github.com/Jiuhau/emuwarden/releases) 的 `emuwarden-<版本>.zip`。

在 PowerShell 中替换为实际文件名，逐包核对输出的 Hash 与对应版本公布的 SHA-256。完全一致后再解压外壳或导入插件。

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath ".\agent-console-2.5.0.zip"
```

在解压目录或源码目录运行，无需管理员权限。

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Launch
```

默认程序目录为 `%LOCALAPPDATA%\Programs\AgentConsole`，设置、缓存和插件位于 `%LOCALAPPDATA%\AgentConsole`。安装程序写入 `location.json` 供其他程序定位，并为当前用户创建开始菜单和登录自启快捷方式。

- `-InstallDir`、`-DataDir` 指定目录。省略 `-Launch` 可取消安装后启动。
- `-NoAutostart` 跳过登录自启。单独运行 `install.ps1 -DisableAutostart` 关闭自启，重新安装时加 `-Autostart` 恢复。
- 更新时从新版源码重新运行 `install.ps1`，沿用原目录和自启设置。

**AI 安装提示**

> 帮我安装这个项目：先完整读源码目录里的 install.md，再照着做。

### 初次启动与插件管理

1. 「开始使用」列出必需和可选步骤，支持跳过或关闭。完成或跳过全部步骤后自动收起，后续不再显示。已安装过任一插件主程序的设备不显示此页。
2. 点击左上角「Agent 中控台」进入插件管理。选择「从文件安装」导入 ZIP，或在「高级选项」中通过「添加来源」填写 HTTPS 地址和 SHA-256。核对操作预览并确认安装。
3. 按「下一步」完成插件配置。手动放入插件目录的插件可运行，更新需手动处理。
4. 在插件卡片选择「卸载」。默认保留数据供重装恢复，勾选「删除本次及此前保留的数据（无法恢复）」可删除数据。

![插件管理](docs/images/plugins.png)

### 诊断

```powershell
python "$env:LOCALAPPDATA\Programs\AgentConsole\console_cli.py" doctor
```

退出码 0 表示全部通过。失败项附修复建议。若默认 Python 版本过低，使用安装结束时输出的完整命令。

### 卸载

先预览删除范围，确认后加 `-Apply` 执行。

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\AgentConsole\uninstall.ps1"
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\AgentConsole\uninstall.ps1" -Apply
```

- 默认停止由中控台安装的插件并调用其卸载命令。使用 `-SkipPlugins` 跳过。插件自行创建的启动项和计划任务仅列出，需单独处理。
- 默认保留设置和插件数据。使用 `-RemoveData` 删除数据，安装前已有其他内容的设置目录会保留。

## 工作原理

1. 外壳在 `127.0.0.1` 的随机端口启动本地 Web 服务，通过 WebView2 显示界面。
2. 打开或刷新页面时扫描插件目录，按 `plugin.json` 注册页面。
3. 插件提供本地接口，外壳携带对应插件令牌转发请求。

默认配置可直接使用。接口检查间隔和连续失败告警阈值见[配置](docs/config.md)。

## 安全边界

- Agent Console 是独立的非官方工具，与 Herdr、AI 服务商及模拟器厂商无隶属或背书关系。
- 插件以当前用户身份运行，无沙箱隔离。插件页面脚本与外壳页面权限相同。仅安装可信插件。安装脚本未签名。
- Herdwarden 的用量数据可能依赖随时失效的非公开接口。多账号轮换可能违反服务条款，导致限流或封号。使用前请核对服务条款并自行承担风险。

## 数据与隐私

以下范围仅限外壳。插件和微软 WebView2 各自处理数据。

- 无遥测和自动更新检查。仅在用户确认后从 HTTPS 地址下载插件包，或按用户操作在系统浏览器打开下载页。
- 读取本地设置和插件目录。若存在 `%USERPROFILE%\.agents\agents-registry.json`，仅提取账号名称等列表字段供插件页面使用，不读取 AI 登录凭据。
- 检测配套程序安装状态和执行诊断时，读取位置文件、启动项和计划任务。

## 常见问题

- **Python 版本过低或缺少 Tkinter**。安装 Python 3.13 以上版本并保留 Tcl/Tk 组件，重开终端后重试。
- **界面无法显示**。运行诊断。缺少 WebView2 时执行 `winget install Microsoft.EdgeWebView2Runtime`。
- **界面自动重载或提示「界面连续出错」**。RivaTuner Statistics Server（RTSS，常随 MSI Afterburner 安装）的叠加层可能注入 `msedgewebview2.exe` 并导致崩溃。中控台两分钟内最多自动恢复三次，随后显示「重试」。在 RTSS 中为该进程创建独立配置，将 `Application detection level` 设为 `None`。此设置也会关闭其他 WebView2 应用的叠加层。日志位于设置目录的 `webview.log`。
- **升级后仍运行旧版本**。右键托盘图标选择「退出」，再启动中控台。

## 文档与许可

- [安装指南](install.md) · [插件约定](docs/plugin-contract.md) · [配置](docs/config.md)
- [开发、测试与打包](docs/development.md) · [贡献指南](CONTRIBUTING.md) · [变更记录](CHANGELOG.md) · [安全政策](SECURITY.md)

本项目采用 [MIT 许可](LICENSE)。`assets/` 中的厂商标识归各自权利人所有。WebView2 加载器按其附带许可分发。
