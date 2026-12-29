# Agent Console

Agent Console is a lightweight Windows desktop shell for multiple AI CLIs that runs official clients directly without proxying subscription access and uses plugins to show actual quotas across accounts, assign tasks on a board, hand work between providers, resume in a new window at the context limit and enforce exclusive emulator access.

![MIT License](https://img.shields.io/badge/License-MIT-green)
![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4)
![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-3776AB)
[![GitHub Release](https://img.shields.io/github/v/release/Jiuhau/agent-console)](https://github.com/Jiuhau/agent-console/releases/latest)

[简体中文](README.md) · **English** · [日本語](README.ja.md)

![Quotas](docs/images/quota.png)

*All screenshots use demo data without real accounts. The optional Herdwarden plugin provides the quota page.*

## Shell and plugins

[Agent Console](https://github.com/Jiuhau/agent-console) provides a Chinese interface with navigation, a top bar, light and dark themes, a system tray icon, pending items, onboarding and plugin management. Independently released plugins supply feature pages and data. Placeholder pages list prerequisites and installation steps for missing plugins.

| Plugin | Pages and features |
| --- | --- |
| [Herdwarden](https://github.com/Jiuhau/herdwarden) | Quotas, workbench and dispatch. View remaining quotas, windows and background tasks, and assign tasks by account and model. |
| [EmuWarden](https://github.com/Jiuhau/emuwarden) | Emulators. Check local Android emulator status and occupancy, and start or stop instances. |

![First launch](docs/images/first-run.png)

*The Getting Started page with only the shell installed.*

## Core features

| Feature | Behavior |
| --- | --- |
| Pending items | The bell and tray icons show the total number of pending items reported by plugins. |
| Background operation | Closing the window keeps the console in the tray. Right-click the tray icon and select Quit. |
| Service monitoring | Restarts plugin endpoints marked for supervision. Repeated failures trigger an alert with the cause and log location. |
| Rollback | Restores the previous state after a failed plugin installation or update. |
| Diagnostics | Checks dependencies, application files, shortcuts and plugins in read-only mode. |

## Requirements

- Windows 10 / 11
- Microsoft Edge WebView2 Runtime 118+
- Python 3.13+ with Tkinter. No additional Python packages are required.

Installation on a clean system without the runtimes has yet to be verified.

## Installation

### One-line quick install

Run in PowerShell 5.1 or 7. This command executes the unsigned script from the main branch. Review it first. By default it installs and launches the latest stable shell. Installation starts only after every selected ZIP matches its release’s SHA256SUMS.txt.

```powershell
& ([scriptblock]::Create([Text.Encoding]::UTF8.GetString((Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/Jiuhau/agent-console/main/scripts/bootstrap.ps1' -ErrorAction Stop).RawContentStream.ToArray()).TrimStart([char]0xFEFF)))
```

Append options to the command. Use `-DryRun` for an offline preview, `-Version 2.5.0` to pin the shell and `-WithPlugins @('herdwarden','emuwarden')` to install both latest stable plugins. Follow each plugin’s next steps to finish setup.The bootstrap also accepts `-InstallDir`, `-DataDir`, `-NoAutostart` and `-NoLaunch`.

### Manual download and verification

Download `agent-console-<version>.zip` from the [latest release](https://github.com/Jiuhau/agent-console/releases/latest). Plugin packages are `herdwarden-<version>.zip` from [Herdwarden](https://github.com/Jiuhau/herdwarden/releases) and `emuwarden-<version>.zip` from [EmuWarden](https://github.com/Jiuhau/emuwarden/releases).

Substitute each actual filename in PowerShell. Compare the Hash output with the SHA-256 published for that release. Extract the shell or import a plugin only after an exact match.

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath ".\agent-console-2.5.0.zip"
```

Run from the extracted directory or source checkout without administrator privileges.

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Launch
```

The default installation directory is `%LOCALAPPDATA%\Programs\AgentConsole`. Settings, caches and plugins reside in `%LOCALAPPDATA%\AgentConsole`. The installer writes `location.json` there for discovery and creates Start menu and sign-in startup shortcuts for the current user.

- Set paths with `-InstallDir` and `-DataDir`. Omit `-Launch` to skip launching after installation.
- Use `-NoAutostart` to skip startup at sign-in. Run `install.ps1 -DisableAutostart` separately to disable it, or reinstall with `-Autostart` to restore it.
- To upgrade, rerun `install.ps1` from the new source tree. Existing paths and startup settings carry over.

**Prompt for AI-assisted installation**

> Install this project. Read install.md in the source directory in full before following its instructions.

### First launch and plugin management

1. Getting Started lists required and optional steps. You can skip steps or close the page. It disappears permanently once all steps are completed or skipped. It stays hidden if a plugin's main application was previously installed.
2. Select 「Agent 中控台」 at the top left to manage plugins. Import a ZIP with 「从文件安装」 or supply an HTTPS URL and SHA-256 under 「高级选项」 → 「添加来源」. Review the planned actions and confirm installation.
3. Follow 「下一步」 to finish setup. Plugins copied directly into the plugin directory run normally and require manual updates.
4. Select 「卸载」 on the plugin card. Data is kept for reinstallation by default. Select 「删除本次及此前保留的数据（无法恢复）」 to delete it.

![Plugin management](docs/images/plugins.png)

### Diagnostics

```powershell
python "$env:LOCALAPPDATA\Programs\AgentConsole\console_cli.py" doctor
```

Exit code 0 indicates success. Each failed check includes a suggested fix. If the default Python is too old, use the full command printed by the installer.

### Uninstallation

Preview the removal scope, then add `-Apply` to proceed.

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\AgentConsole\uninstall.ps1"
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\AgentConsole\uninstall.ps1" -Apply
```

- By default, the console stops plugins it installed and runs their uninstall commands. Use `-SkipPlugins` to skip this step. Plugin-created startup entries and scheduled tasks are listed for separate removal.
- Settings and plugin data are kept by default. Use `-RemoveData` to remove data. A settings directory containing other files before installation is preserved.

## How it works

1. The shell starts a local web service on a random port at `127.0.0.1` and renders the interface in WebView2.
2. Opening or refreshing a page scans plugin directories and registers pages from `plugin.json`.
3. Plugins expose local endpoints. The shell forwards requests with the corresponding plugin token.

The default configuration is ready to use. See [configuration](docs/config.md) for check intervals and failure thresholds.

## Security boundaries

- Agent Console is an independent, unofficial tool with no affiliation with or endorsement by Herdr, AI providers or emulator vendors.
- Plugins run as the current user without sandboxing. Plugin scripts share the shell page's privileges. Install only trusted plugins. The installation script is unsigned.
- Herdwarden may rely on undocumented usage APIs that can stop working at any time. Rotating accounts may violate provider terms and lead to rate limits or account suspension. Review the terms before use and assume the associated risks.

## Data and privacy

These statements cover the shell. Plugins and Microsoft WebView2 handle data independently.

- The shell has no telemetry or automatic update checks. It downloads plugins from confirmed HTTPS addresses and opens download pages in the system browser only on request.
- The shell reads local settings and plugin directories. If `%USERPROFILE%\.agents\agents-registry.json` exists, it extracts only account listing fields such as names for plugin pages. It never reads AI login credentials.
- Installation detection and diagnostics read location files, startup entries and scheduled tasks.

## Troubleshooting

- **Outdated Python or missing Tkinter.** Install Python 3.13 or later with Tcl/Tk, then reopen the terminal and retry.
- **Blank or missing interface.** Run diagnostics. If WebView2 is missing, run `winget install Microsoft.EdgeWebView2Runtime`.
- **Automatic reloads or repeated interface errors.** The RivaTuner Statistics Server (RTSS) overlay, often installed with MSI Afterburner, can inject into `msedgewebview2.exe` and cause crashes. The console attempts up to three recoveries in two minutes before offering Retry. Create an RTSS profile for that executable and set `Application detection level` to `None`. This also disables overlays in other WebView2 applications. See `webview.log` in the settings directory.
- **Old version still running after upgrade.** Right-click the tray icon, select Quit and reopen the console.

## Documentation and license

- [Installation](install.md) · [Plugin contract](docs/plugin-contract.md) · [Configuration](docs/config.md)
- [Development, testing and packaging](docs/development.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

This project uses the [MIT License](LICENSE). Vendor logos in `assets/` belong to their respective owners. The WebView2 loader is distributed under its accompanying license.
