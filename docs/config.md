# 设置项

数据目录里的 `config.json`。整个文件和每一项都可以不写。数据目录默认是 `%LOCALAPPDATA%\AgentConsole`；安装时用 `-DataDir` 换过的，记在程序目录的 `local.json`。临时换一个用环境变量 `AGENT_CONSOLE_DATA_DIR`。

改完重开中控台生效。类型写错或超出范围的项按默认处理。整个文件写错（比如少了逗号）时，中控台不动它，按默认设置运行，并在待处理和插件管理页写明错在哪一行。

| 键 | 类型 | 不写时 | 作用 |
| --- | --- | --- | --- |
| `pluginCheckSeconds` | 整数，2 到 60 | 5 | 每隔几秒查一次插件的数据接口在不在跑 |
| `pluginRetrySeconds` | 整数，5 到 3600 | 20 | 没起来时第一次隔几秒再试，之后每次加倍 |
| `pluginRetryMaxSeconds` | 整数，5 到 3600 | 300 | 两次重试最长隔几秒 |
| `pluginRetryTimes` | 整数，1 到 50 | 5 | 连着几次没起来就不再自动试，改成提醒你 |
| `pluginOftenTimes` | 整数，2 到 50 | 5 | 接口老是停：`pluginOftenMinutes` 分钟里自动拉起满几次就提醒你，照常接着拉 |
| `pluginOftenMinutes` | 整数，5 到 1440 | 30 | 上一项按多少分钟算；连着这么久不用再拉，提醒自己消失 |

`settings.json` 是中控台自己写的（窗口位置、主题、`pluginDirs`、停用的插件等）。手改写错时，原文件改名成 `settings.json.bad-日期-时间` 留在原处，中控台按默认设置运行并在待处理里提示；改不了名就一个字都不写它。
