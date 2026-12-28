# 开发说明

## 测试

```powershell
python -B -m unittest discover -s tests
node --test tests/*.test.mjs
```

每个 Python 测试文件第一句是 `import isolation`：它把固定位置整体改到临时目录，写真实位置会直接报错（`panel_guard.py`）。

## 从源码试跑

不安装直接跑，要指明一个设置目录。同时把 `AGENT_CONSOLE_FIXED_ROOT` 指到临时目录，免得读写到本机装着的那份周边（位置文件、开机启动项、计划任务）。

```powershell
$env:AGENT_CONSOLE_FIXED_ROOT = "$env:TEMP\console-trial"
python agent_panel.pyw --data-dir "$env:TEMP\console-trial\data"
```

从源码跑的不写位置文件。

## 安装脚本的其他参数

| 参数 | 作用 |
| --- | --- |
| `-Python` | 指定用哪个 `python.exe` |
| `-Overlay` | 把一个文件夹里自己的 `config.json` 和 `plugins\` 复制进设置目录，写法见 [插件约定](plugin-contract.md)「自己换文件的安装程序」 |
| `-PreserveRunning` | 文件被占用时不关开着的中控台，直接报错 |
| `-StartMenuDir` `-StartupDir` | 快捷方式放到别处 |

## 出安装包

[Agent Console](https://github.com/Jiuhau/agent-console)（[Releases](https://github.com/Jiuhau/agent-console/releases)）、[Herdwarden](https://github.com/Jiuhau/herdwarden)（[Releases](https://github.com/Jiuhau/herdwarden/releases)）、[EmuWarden](https://github.com/Jiuhau/emuwarden)（[Releases](https://github.com/Jiuhau/emuwarden/releases)）。下载与 SHA-256 校验见[安装说明](../install.md#3-安装)。

```powershell
python scripts/build_package.py
```

先提交再打。版本号只改 `panel_data.py` 的 `VERSION`；装哪些文件只改 `scripts/app-files.txt`。打包前会过公开扫描 `scripts/scan_public.py`，没有个人词表时要加 `--no-words`。
