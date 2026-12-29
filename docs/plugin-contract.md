# 中控台插件约定（接口版本 1）

中控台只做外壳：导航、顶栏、主题、托盘、待处理汇总、插件管理、「开始使用」。页面和数据由插件提供。外壳不认识任何一个具体插件：插件有什么能力，只看它在说明文件里声明了什么，没声明就是没有。

格式以 [plugin.schema.json](../plugins/plugin.schema.json) 为准，读取和校验在 `panel_plugins.py`，页面外壳在 `ui/app.js`。

## 放哪里

本地设置目录下的 `plugins\<文件夹>\plugin.json`。`settings.json` 的 `pluginDirs`（目录列表，支持环境变量，相对路径按设置目录算）可以改掉默认值。

中控台装的插件放在第一个插件目录的 `<标识>\` 里；下载、记录、上一版、保留的用户数据和命令日志都在同一目录的 `.install\` 里。

管家（自己有程序的那种）出一个安装包，页面只经中控台装进去：用户在插件管理页选包，或者管家用下面的命令行交给中控台。不要自己把页面文件拷进插件目录，也不用猜中控台装在哪。手工放进去的文件夹照样能用，只是中控台不能更新它。

## 中控台在哪

固定位置 `%LOCALAPPDATA%\AgentConsole\location.json`，不随程序和设置目录搬家。安装和每次打开时刷新，卸载脚本删（只删指着自己的那份）；没有这个文件就是没装。

```json
{"version": "2.5.0", "installDir": "…", "dataDir": "…", "pluginDir": "…",
 "cli": ["<python.exe 完整路径>", "<安装目录>\\console_cli.py"]}
```

`pluginDir` 是第一个插件目录，设置里没有插件目录时是空字符串。只有装好的那份会写它，写的总是安装时定下的设置目录；这次运行用 `--data-dir` 或 `AGENT_CONSOLE_DATA_DIR` 换了别的也不改它。从源码直接跑的不写。

### 命令行

把 `cli` 数组原样当程序和第一个参数，后面接：

| 接什么 | 做什么 |
| --- | --- |
| `plugin install <包> [--json]` | 装；已经装着就换成包里那一版，新的旧的都行。同一版只核对：文件都对就不动，缺了或被改过就补回来 |
| `plugin remove <标识> [--remove-data] [--json]` | 移除。它的用户数据默认留着，挪到 `.install\kept\<标识>`，重装时带回，和插件管理页的卸载一样；写了 `--remove-data` 才一起删。手工放进去的，跑它自己的卸载命令 |
| `plugin list [--json]` | 列出插件 |
| `doctor [--json]` | 体检，只看不改 |

- 中控台开着就由它来做，页面和看护跟着变；没开就由命令行自己做。两边用同一把锁，别人正在装时马上报错，不排队。上次没做完的会先恢复。
- 等做完才返回。退出码 0 是做成了或本来就不用做，1 是没做成或体检有不对的，2 是命令写错。
- `--json` 的输出是纯 ASCII 的一个对象，什么编码都能读。不带它时是给人看的中文，输出到别的程序时用 UTF-8。
- 装和移除：`{"ok", "changed", "message", "next", "output", "id"}`，装另有 `version` 和 `previous`（原来的版本，没有是空字符串）。没做成时可能只有前四项。`output` 是没做成的那条命令最后打印的几行，别的时候是空的。`changed` 为 `false` 是没动任何东西。`next` 是插件的命令要告诉用户的话，见「manage 命令」。
- 列出：`{"ok", "version", "running", "plugins": [{"id", "name", "version", "state", "stateText", "reason", "managed", "canRemove", "folder"}]}`。`running` 是中控台开没开着；`managed` 是不是中控台装的；`state` 见「状态」。
- 体检：`{"ok", "version", "commit", "installed", "installDir", "dataDir", "checks": [{"id", "name", "state", "text", "fix"}], "message"}`。`state` 是 `ok`、`note`（提示，不算毛病）或 `bad`；插件那几条的 `id` 是 `plugin:<标识>`。

`plugin list` 和 `doctor` 在插件自己的 `manage` 命令里也能调；装和移除不行，那时锁被占着。

中控台在打开或重新载入页面时扫描一次。插件管理页点左上角的「Agent 中控台」标题进入，「刷新」即重新扫描。

## 说明文件

| 字段 | 含义 |
| --- | --- |
| `id` `name` `version` `apiVersion` | 必填。`id` 只用小写字母、数字和 `-`。`apiVersion` 现在是 `1` |
| `pages[]` | 见下「页面」 |
| `static` `scripts[]` `styles[]` | 静态文件目录（插件目录内）和要载入的脚本、样式（该目录内）。只发 `.js .css .png .svg .ico` |
| `extends[]` | 往别的插件页面上加东西时，写那一页的扩展位名字（`slot`）。只加东西、自己没有页面的插件，要扩展的页一个都不在时自动停用 |
| `provides` | 能替整个中控台做的事，见下「能力声明」 |
| `tray[]` | 托盘菜单里的项，见下「托盘菜单」 |
| `replaces` | 改过名的插件留给别人找它用：`{"旧名字": "自己的页面标识"}`。别的插件用旧名字 `extends`、`host.extend`、`host.use` 时仍找得到它。没有别的作用，新插件用不着 |
| `api` | `url`（`http://127.0.0.1:端口`、`localhost` 或 `[::1]`）和 `tokenFile`（相对插件目录或绝对路径，支持环境变量）。可选 `timeouts`：`[{"path": "/tasks/files", "seconds": 300}]`，给慢接口放宽等待（1 到 600 秒，按路径精确匹配，不含查询串），没写的是 15 秒 |
| `todo` | 有待处理要上报时填。`order` 决定汇总顺序，`path` 默认 `/todo`。可选 `own: true`：条目的字段原样交给本插件页面脚本用 `todo.kind` 登记的种类去画和操作，不裁成通用卡片 |
| `alerts` | 可选，页面没开着时也要亮红点、动铃铛时填：`{"path": "/alerts", "seconds": 5}`（2 到 600 秒，默认 5），要有数据接口。见下「数据接口」 |
| `userData` | 插件目录内放用户数据的文件或文件夹（相对路径列表，如 `["data", "config.json"]`），更新时带到新版，卸载时保留。安装命令生成、之后用户或程序又会改的文件（配置、数据库）也要列进来：它在安装记账里，不列就按程序文件算，更新后不带到新版 |
| `manage` | `start`、`stop`、`install`、`update`、`uninstall` 各是 `{"command": ["程序", "参数"]}`，`health` 是 `{"path": "/health"}`，用法见下。可选 `autostart: true`：中控台开着时一直看护它，健康检查不通过就跑 `start`，见下「看护」。要同时写了 `start` 和数据接口 |

`apiVersion` 不变时字段只加不改。旧版中控台不认识新加的字段，会把整份说明当成有错而不载入。

### 页面

`pages[]` 的每一项：

| 字段 | 含义 |
| --- | --- |
| `id` | 只用小写字母、数字和 `-`。`todo`、`plugins`、`guide` 由外壳保留。两个插件用同一个时，后一个整个不载入并写明原因 |
| `title` `icon` | 导航和顶栏的标题；图标是只含基本图形的 SVG，不许脚本、链接、事件 |
| `order` | 导航里的位置，小的在前。打开中控台默认显示第一页 |
| `alert` `alertTone` | 可选。红点的提示文字；`alertTone` 是 `warn`（默认，黄色）或 `danger`（红色） |
| `layout` | 可选。`fixed` 表示页面自己管滚动，默认 `scroll` |
| `slot` | 可选。这一页开放扩展位，名字自定。别的插件写 `"extends": ["这个名字"]` 就能往里摆东西，见「扩展位」 |

### 能力声明

`provides` 里写了哪一项，中控台就用它的；没写就没有对应的入口。`addAgent` 和 `openTask` 全中控台各只有一个：几个插件都声明时，导航里靠前的那个算数，另一个在插件管理页写明「现在用的是谁的」。`signIn` 不抢，每家只答自己那一步。

| 声明 | 有了它 | 插件要提供 |
| --- | --- | --- |
| `addAgent`：`{"page": "页面标识", "hint": "弹窗里的说明"}`，都可不写 | 「添加 Agent」弹窗。写了 `page` 的，那一页停着、或没有自己摆 `topbarButtons` 时，外壳替它在顶栏放按钮。`hint` 最多 200 字 | 数据接口 `GET /accounts` 和 `POST /agents/open`，见「数据接口」 |
| `openTask`：`{"page": "页面标识"}` | 从待处理和别的插件跳到一个任务 | 页面脚本返回 `api.openTask(任务编号)`。插件没在跑时只翻到 `page` |
| `signIn`：`{}` | 安装来源清单里它那一条写了登录这一步时，「开始使用」问它登没登录 | 数据接口 `GET /sign-in` 返回 `{"signedIn": true}`；`false` 是没登录，`null` 是还不知道 |

### 托盘菜单

`"tray": [{"label": "打开工作台", "order": 10, "page": "map"}, {"label": "刷新", "order": 110, "path": "/refresh"}]`

- `page` 打开自己的一页；`path` 向自己的数据接口发一次 `POST`。每项只写一个，最多 5 项。
- 「待处理」固定占 100：小于 100 的在它上面，大于的在它下面。
- `path` 做成了不提示，没做成弹「<label>没做成」和原因。

## manage 命令

- 中控台把参数列表直接交给系统启动，不经过命令行解释器；解析到 `.bat`、`.cmd` 的一律不运行（它们要靠解释器）。要跑脚本就把解释器写成程序，如 `["python", "setup.py"]`。
- 第一项先在插件目录里找，找不到再按 PATH 找；参数里的环境变量会展开。工作目录是插件目录。
- 环境变量：`AGENT_CONSOLE_ACTION`（`start` `stop` `install` `update` `uninstall`）、`AGENT_CONSOLE_PLUGIN_DIR`、`AGENT_CONSOLE_KEEP_DATA`（卸载时用户没勾「删除本次及此前保留的数据（无法恢复）」为 `1`）。
- 中控台另外给它启动的所有程序两个变量：`AGENT_CONSOLE_DATA_DIR`（本地设置目录）和 `AGENT_CONSOLE_PYTHON`（跑中控台的那个 Python，一般是没有控制台窗口的 `pythonw.exe`；要 `python.exe` 就取同一个文件夹里的）。用 Python 写的插件可以把命令写成 `["%AGENT_CONSOLE_PYTHON%", "-B", "server.py"]`，不用指望 PATH 里有 Python。
- 从中控台启动的命令，目录只认这几个环境变量，不要另外记一份或去猜。`plugin.json` 里不写本机绝对路径：命令指向包里的入口，入口再按自家的安装记录找到装好的程序。
- 中控台只替自己插件目录里的插件跑命令。测试或试跑（设了 `AGENT_CONSOLE_FIXED_ROOT`）时，插件和设置目录还必须在那个目录或系统临时目录里，不然报错不办。
- `install`、`update`、`uninstall` 有话要告诉用户，就单独打印一行，以 `下一步：` 或 `还留着：` 开头（最多 10 行，每行 300 字，UTF-8 或系统默认编码）。做成以后显示在插件管理页，命令行里是 `next`。例如装完还要跑一次向导，或卸载后留下了哪个计划任务、怎么撤。
- 没做成（退出码不是 0、跑太久被停掉，或 `start` 起来就退出了），它最后打印的 20 行（每行 300 字）原样显示在插件管理页，命令行里是 `output`。所以把原因和该怎么办写成人看得懂的话，**打印在最后**；中控台只涂掉插件自己的令牌，别的密钥不要打印。
- 每条命令的时间、内容、输出和启动结果都记在插件所在目录的 `.install\logs\<标识>.log`，除上面两条说的，输出不进网页。命令按说明里的原样记，不展开环境变量；插件自己的令牌会被涂掉。超过 1 MB 就地截短，只留最后 256 KB，服务一直占着这个文件也不受影响。
- `install`、`update`、`uninstall` 要自己结束、退出码 0 算成功，超过 10 分钟强行停掉。它们可能在失败恢复时被再跑一遍，要能重复执行。中控台中途被关掉时，下次恢复会先停掉还在跑的那条命令。
- `start` 可以就是服务本身，在前台一直跑。中控台不等它退出，也不看退出码，**起没起来只看健康检查**：30 秒内通过就算起来了。
- 带 `start` 的安装包必须带 `stop`：装失败、更新、卸载都要先停下它。`stop` 在它本来没开时非零退出不算错；停完健康检查还通过，就不往下做。

| 命令 | 什么时候跑 |
| --- | --- |
| `install` | 文件放好后、启动前 |
| `update` | 新版文件换上后；没写就跑新版的 `install`。新版没过要退回时，再跑旧版的这条 |
| `uninstall` | 删文件前。装到插件目录外面的东西由它收拾，`KEEP_DATA=1` 时保留用户数据 |
| `start` `stop` | 健康检查前启动，动文件前停止 |

## 看护

写了 `autostart: true` 的插件，中控台开着时它的数据接口就该在跑。停用的、说明有错的不管；没写的只在用户点「启动」时启动，不自动重试。

| 状态 | 什么时候 | 中控台做什么 |
| --- | --- | --- |
| 在跑 | 健康检查通过 | 每 5 秒问一次 `/health` |
| 停了 | 健康检查没通过 | 刚打开中控台时马上启动；原来在跑的先等 20 秒，免得和安装程序抢 |
| 启动中 | 已经跑了 `start` | 每秒查一次，最多等 30 秒 |
| 等下一次 | 这次没起来，或起来不到 60 秒又停了 | 隔 20 秒再试，之后每次加倍，最长 5 分钟 |
| 老是停 | 30 分钟里自己停了又被拉起满 5 次 | 照常接着拉；待处理里提醒一条，连着 30 分钟不用再拉就自己撤掉。换文件引起的启动、用户点的启动不算 |
| 要人看 | 连着 5 次没起来 | 不再自动试；待处理里多一条，铃铛和托盘计数跟着变 |

- 用户点「启动」、接口稳定跑满 60 秒、或说明文件换了新的，次数从头算。
- 程序还在跑、只是一两次检查没通，不算停过，也不计数。
- 20 秒后仍不应答、而上次启动的程序还在跑，不停它也不再起一个，只算这次没起来。用户点「启动」才先停掉它（先跑 `stop`，10 秒还不退就结束这一个进程）再启动。
- 间隔和次数能改，见 [设置项](config.md)。
- 健康检查也是插件判断中控台还开没开着的依据：可以在一段时间没人问后自己退出，但不要短于 3 分钟。
- 看护期间，它上一次报的待处理和红点原样留着；转成「要人看」以后才撤掉。

### 自己换文件的安装程序

有安装包的插件用不着这一节，中控台自己装的时候不会乱启动它。直接往插件目录里换文件的安装程序（比如 `install.ps1 -Overlay`），动手前留一个标记，中控台就不会把换到一半的接口拉起来：

1. 停接口**之前**，在插件目录下写一个文件 `.install\hold\<插件标识>`（`plugin.json` 所在文件夹的上一层里的 `.install`；内容不看，目录没有就建）。
2. 停接口、换文件、按需要自己启动。
3. 成功、失败、退回都要删掉标记。删掉后接口还没在跑的，中控台马上启动它。例外：已经转成「要人看」、标记又在两次检查之间（约 5 秒内）写了又删、`plugin.json` 的修改时间和大小也没变的，中控台看不出换过文件，装完要点一次「启动」。

标记按文件修改时间算，超过 2 分钟自动失效；要更久就再写一次。标记在的时候，用户点「启动」会被告知原因、不启动。中控台自己安装、更新、卸载时不需要标记。

没留标记也有兜底：原来在跑的接口停下后，以及 `plugin.json` 写好后的 20 秒内，中控台都不启动它。换文件要停更久的必须留标记。后一条按 `plugin.json` 的修改时间算：PowerShell 的 `Copy-Item` 这类复制会保留旧时间，这时它不起作用，安装程序要靠标记。

## 安装包

一个不加密的 zip，不用别的工具就能装。

- `plugin.json` 在根上，或在唯一的顶层文件夹里。`id`、`name`、`version` 必填；带 `start` 就要带 `stop`。
- **版本号每次出包都要换**，而且要比上一版大：比大小只看里面的数字，从左到右一段段比。装着同一个版本号、内容却不同的包会被拒绝。
- 带链接、越界路径、Windows 保留名、重名文件的整个拒收。上限：包 300 MB，解开 1 GB、2 万个文件。
- 自己有程序的管家：程序本体由 `manage.install` 装到自己的标准位置，不在插件目录里原地运行。独立安装和从中控台装走同一段安装代码。

「从文件安装」：插件管理页选一个 zip，标识、名称、版本从包里的 `plugin.json` 读，校验值自己算，不用填；接着走和一键安装一样的确认、健康检查和失败退回。选了旧版会写明比现在的旧，照样能换。

同一个标识的文件夹已经手工放在插件目录里时，中控台不覆盖它，提示它在哪、怎么移除；移除后再选一次包。

## 安装来源清单

自带清单是程序目录 `plugins\sources.json`，用户自己加的在本地设置目录 `plugin-sources.json`，插件管理页「添加来源」写的就是它。同一标识以用户的为准。

```json
{"items": [{"id": "herdwarden", "name": "Herdwarden", "version": "1.0.0",
  "url": "https://example.com/herdwarden-1.0.0.zip", "sha256": "安装包的 SHA-256", "description": "一句说明"}]}
```

- 要在页面空着时占位、在「开始使用」里占一步的管家，另外写 `pages`、`setup` 等，见下「管家条目」。
- 仅提供手动安装的插件，`version`、`url`、`sha256` 不写或留空字符串。只在它的页空着时列出来，按钮打开安装说明，拿到包后用「从文件安装」。发布后补上这三项，按钮自动换成一键安装。
- `url` 只能是 https 网址或本机文件（完整路径或 `file:///`；清单文件里也可以写相对清单所在目录的路径）。跳转后仍要是 https。网络共享不算本机文件。
- 安装包里的 `id`、`version` 要和清单一致。
- 清单里的版本比已装的新，插件管理页才给「更新」。

### 管家条目

没装管家时那几页的占位、「开始使用」页和插件管理页里的管家名称、安装说明都从这里取，外壳里没有一句写死的。

| 字段 | 含义 |
| --- | --- |
| `name` | 页面上显示的名称 |
| `pages` | 装上后会有哪几页：`[{"id", "title", "icon", "order", "missing"}]`，前四项和插件说明里的一致。没装时这几页照样在导航里，写着 `missing` 这句话和安装按钮。同一个页面标识已经有别的插件提供时不占位；这个标识的插件装着但停用或有错时也不占位 |
| `setup` | 在「开始使用」里占一步：`{"order": 10, "text": "装它有什么用", "optional": false, "signIn": {"title", "text"}}`。`optional` 的能跳过；写了 `signIn`，装好后多一步登录，由这家自己的插件回答，插件说明里要声明 `provides.signIn`，没声明就一直是「状态未知」 |
| `traces` | 程序在不在这台电脑上，不看插件：`[{"file": "%LOCALAPPDATA%\\Some\\app.exe"}]`，有一个在就算。带 `key` 时那个文件是 JSON 便条，`key` 指的文件夹存在才算。`{"run": "名字"}` 看当前用户的开机启动项里有没有这个名字、它要运行的文件在不在。程序能装到别处的，不要只写默认位置 |
| `startup` | 可选，这家的程序可能登记的自启：`[{"run": "开机启动项的名字"}, {"task": "计划任务的名字"}]`。体检用它找残留，卸中控台时用它列出还会自己启动的东西。中控台只看，不改 |
| `homepage` | 可选，https 网址。写了，安装说明里给「打开下载页」按钮；省略时只显示安装说明 |
| `guide` | 可选，安装说明：`{"needs": ["需要先有什么"], "steps": [{"text": "这一步做什么", "commands": ["可复制的命令"]}]}`。`needs` 最多 20 条、每条 200 字；`steps` 1 到 20 步，`text` 300 字，`commands` 每步最多 20 条、每条 500 字 |

用户自己为同一标识添加下载地址时，没写的这些字段沿用自带清单。以前的 `provides` 不再用，写着也不报错。

## 「开始使用」页

外壳自带，页面标识 `guide`。有哪几步由清单里写了 `setup` 的条目决定，按 `order` 排。

- 一家都没装、`traces` 也都不在的电脑才出现，排在导航第一项；装过任何一家又没出现过的，永远不出现。
- 安装那步：插件装好了是「已完成」；程序在（`traces`）但插件没装是「未安装插件」。
- 登录那步：等上一步做完，再问 `/sign-in`。
- 每步做完或跳过后自己收起，也能直接关闭，之后不再出现。状态记在本地设置的 `guide`（`state` 是 `open` 或 `closed`，`skipped` 是跳过的标识）。

## 安装、更新、卸载

每个动作先列出会装到哪、改什么、删什么，用户点确认才开始；同一时刻只做一个。每步改动前先记账，任何一步失败马上按账恢复；中控台中途被关掉，下次打开恢复（卸载已经把文件夹挪走的则接着删完）。没做完的那个插件不载入。记账一时写不进去（别的程序正开着它）会重试几秒；还不行就停掉刚启动的命令再恢复。恢复也没做完时记账留着，下次打开或点「恢复」接着做。记账文件本身坏了（比如断电）：插件文件夹不在就把备份放回去，放不回就停下报错；文件夹还在就把备份挪到 `.install\rescued`，告诉用户在哪，都不删。

- 健康检查：中控台能载入它（说明无误、页面标识不冲突）；有数据接口的还要 30 秒内 `GET /health` 返回 200。回复里带 `version` 时要和说明里的版本一致。
- 安装失败：停掉、跑 `uninstall`（如果 `install` 跑过）、删掉这次放的文件。
- 更新：旧版文件夹整个留着，新版过了检查才挪成 `.install\previous\<标识>`；没过就换回旧版。带到新版的只有三样：`userData`、联接、不在安装记账里的文件（用户自己加的、运行中新生成的）。安装时放进去的一律用新版的，被改过也一样；新版自带的同名文件也用新版的。同版本重装按同一条办。
- 卸载：只删安装时放进去且没改过的文件；`userData`、改过的、运行中新生成的挪到 `.install\kept\<标识>`；卸载命令运行时新写出来的文件也算。重装时带回，但安装包里也有的程序文件用包里的，改过的那份仍留在 `kept`，要用自己去取。勾了「删除本次及此前保留的数据（无法恢复）」才全删。用户把某个文件夹联接到别处的，更新和重装保留他的联接（盖过安装包自带的同名文件夹），联接指向的内容从不复制、不删。
- 不是中控台装的插件：中控台不更新、不删它的文件；它写了 `uninstall` 的，可以在页面上或用命令行跑这条命令。它没写 `stop` 时不先停它，由它自己的卸载命令处理。跑完文件夹空了就删掉。
- 卸载中控台（安装目录的 `uninstall.ps1`，不带 `-Apply` 只预演）：先把中控台装的插件逐个停掉、跑 `uninstall`、删文件，有一个卸不掉就停在那里；加 `-RemoveData` 才删用户数据和整个设置目录，联接只删联接本身。手工放进去的插件不替它跑卸载命令。每条命令最多等 10 分钟，等的时候打印在等谁、还要等多久；设置目录没删干净会写明哪里没删，退出码 1。

## 状态

| 情况 | 表现 |
| --- | --- |
| 没装 | 没有页面，接口也不存在。安装来源清单里写了 `pages` 的，那几页写明装上后显示什么，按钮直接打开它的安装说明 |
| 停用 | 没有页面，也不占位。插件管理页能启用回来；停用不会停掉插件自己的程序 |
| 接口没在跑（健康检查不通过） | 页面和插件管理页写明判断依据、中控台正在第几次重试还是已经不再试、启动记录在哪，并给「启动」按钮；每 5 秒再查，起来后自动载入 |
| 接口版本不兼容 | 只提示，脚本、样式、接口、命令一律不载入 |
| 说明有错、标识或页面重复 | 不载入，插件管理页写明原因 |
| 页面脚本报错 | 只在它自己那一页提示，别的页和外壳照常 |

## 数据接口

中控台后端是唯一的调用方。页面请求 `/api/plugins/<标识>/data/<路径>`，后端加上 `Authorization: Bearer <令牌>` 转给插件。

- 只收发 JSON，回复上限 4 MB，不跟随重定向。
- 回复里带着令牌的会被整个拦下。
- 健康检查：`GET /health` 返回 200 即正常，等 1.5 秒。
- 待处理：`GET /todo` 返回 `{"items": [{"id", "title", "text", "label", "command", "task", "at"}]}`，只有 `id` 和 `title` 必填，内容按纯文字显示。`task` 是任务编号，有插件声明了 `openTask` 时多一个「查看任务」按钮。只读到一部分时，能读到的照样放进 `items`，另带 `"message": "读不到的原因"`，待处理页会显示它。
- 提醒：`GET <alerts.path>` 返回 `{"pages": {"页面标识": {"alert": true, "badge": 3}}, "todo": 任意值}`。`pages` 点亮导航上的红点和数字（只认本插件自己的页面；和页面钩子 `nav()` 都给时以这里为准）；`todo` 是一个记号，和上次不一样中控台就重读一遍待处理。插件停了又不在看护重试中，它点的红点和它的待处理条目一起撤掉。
- 页面每次经 `host.data.post` 发完 `POST`，中控台约 1 秒内重问一次这个插件的提醒，不用等下一轮。那时事情还没做完的（`POST` 只是开了个后台任务），做完后页面自己调一次 `host.recheckAlerts()`，也是约 1 秒内重问。
- 「添加 Agent」的账号：`GET /accounts` 返回 `{"accounts": [{"id", "client", "vendor", "label", "command", "canOpen", "dispatch", "mode", "available", "blocked", "quota": [{"label", "left"}]}]}`。只有 `id` 必填，`canOpen` 不是 `true` 的不列出；`available: false` 的列出但选不了，`blocked` 写原因（`dispatch` 或 `mode` 是 `off` 的只是停了派活，仍能选）；`left` 是剩余百分比，剩得最多的默认选中。
- 「添加 Agent」开窗：`POST /agents/open` 收 `{account, text}`，外加提问方在 `ask` 的 `body` 里带的字段。做成返回 `{"ok": true}`，否则 `{"error": "原因"}`。没在 `timeouts` 里写时等 330 秒。
- 登录状态：`GET /sign-in`，见「能力声明」。只在「开始使用」开着时问，等 5 秒。
- 插件收到页面发来的 `POST` 之前，中控台会允许其他程序抢一次前台，插件要把别的窗口调到前面时不用另想办法。

## 页面脚本

每个插件登记一次，用自己的标识。脚本共享全局作用域，整体包在函数里。

```js
window.Console.register('demo', function (host) {
  return {
    pages: { demo: {
      topbar: function () { host.topbar.set({ pill: { text: '刚刚更新', tone: 'live' } }); },
      enter: async function () {
        const data = await host.data.get('things');
        host.paint(host.view('demo'), '<p>' + host.esc(data.name) + '</p>');
      }
    } }
  };
});
```

页面钩子（都可省）：

| 钩子 | 什么时候 |
| --- | --- |
| `enter` `leave` | 翻到、离开这一页 |
| `topbar` | 要画顶栏了。外壳已经填好标题、去掉小标签和按钮，这里用 `host.topbar.set` 改 |
| `topbarClick(e)` | 点了自己放在顶栏里的东西 |
| `refresh` `escape` `key(e)` | F5、Esc（没有弹窗开着时）、其他按键 |
| `nav()` | 导航上的红点和数字，返回 `{alert, badge}` |
| `extensionsChanged` | 扩展位里有人说自己的内容变了，或者 `waiting()` 变了 |

插件钩子（都可省）：

| 钩子 | 什么时候 |
| --- | --- |
| `init` `start` | 所有脚本都登记好了；第一次数据到了 |
| `onAccounts(账号列表)` | 账号总登记变了（第一次拿到不算，用 `host.accounts()` 读） |
| `onState(payload)` `afterState` | 外壳的状态推送。只用来知道「有变化了」，里面的字段是外壳内部的 |
| `onReconnect` | 和中控台的连接断过又连上，期间的推送丢了，该重读 |
| `onFocus` | 窗口重新回到前台 |
| `api` | 给别的插件用的函数，对方用 `host.use(标识).函数` 拿 |

### host 的公开能力

| 能力 | 用法 |
| --- | --- |
| 数据 | `data.get(路径)`、`data.post(路径, 内容)`：自己的数据接口。`recheckAlerts()` 让中控台马上重问一次自己的提醒 |
| 页面 | `view(页面标识)` 是那一页的元素；`page()` 现在是哪一页；`isActive(页面标识?)` 现在显示的是不是自己的（那一）页，被「没启动」盖住时不算；`hasPage(标识)`；`switchPage(标识, true)`；`scroller()` 是页面的滚动区 |
| 顶栏 | `topbar.set({title, pill: {text, tone}, actions})`：标题、小标签、按钮区的 HTML。没写的不动，`pill: null` 是不显示。`tone` 可以是空、`live`、`loading`、`stale`、`busy`。现在显示的不是本插件的页、或被「没启动」盖住时什么都不做，返回 `false`。**它只认是不是本插件的，不认是哪一页**：一个插件有几页时，除了页面钩子 `topbar` 里，别处（定时器、读完数据后）调用前要自己判断 `host.isActive('那一页')`，不然会改到自己另一页的顶栏 |
| 重画 | `renderTopbar()` 让外壳重新来要一遍顶栏，`renderSidebar()` 重画导航的红点数字 |
| 账号 | `accounts()` 返回总登记里的账号：`[{id, client, vendor, label, command}]`，`label` 是「厂商 · 短名」。先后是 Codex、Claude、Antigravity、Kimi，其他的排后面，同一家按总登记的先后。只是名单，没有额度和登录状态 |
| 弹窗 | `dialog(标题, HTML, {label, busy, run})` 返回句柄 `{content, isOpen(), error(文字), close()}`。`content` 是内容区元素。点确认时执行 `run(句柄)`，抛错就把原因写在弹窗的错误行；那时弹窗已经关了或换成别的，就改成底部提示。不给第三项就只有「知道了」。句柄只管这一个弹窗，关了或换成别的以后调用都不起作用。`closeDialog()` 关掉现在开着的 |
| 添加 Agent | `canAddAgent()`、`addAgent.open()`。问别的事也走同一个弹窗：`addAgent.ask({title, label, example, hint, now, preferred, draft, body})`，`now` 显示在上面，`preferred` 是默认选中的账号，`draft` 是草稿存在哪个名字下，`body` 原样带给开窗的插件 |
| 跳任务 | `canOpenTask()` 有没有人提供，`canOpenTask({ready: true})` 现在能不能直接打开；`openTask(任务编号)` |
| 待处理 | `todo.kind(种类, {label(item), body(item), request(动作, item, 卡片, 错误行)})`：说明里写了 `todo.own` 时，卡片怎么画、按了按钮发什么请求。`todo.button(动作, item, 文字, 样式)` 画按钮；`todo.perform(按钮, item, 做完后)` 在别处（如自己的弹窗里）作答；`todo.load()` 重读；`todo.onClick(函数)` 接卡片里其他点击 |
| 扩展位 | `extend`、`extensions`、`slot`，见下 |
| 别的插件 | `use(标识)` 返回对方的 `api`，没装或没起来是 `null` |
| 画面 | `esc` 转义、`paint(元素, HTML)` 内容没变就不动、`paintList(元素, [{key, html}])`、`notice(文字, 附加 HTML, 是否出错)`、`highlightText(文字, 搜索词)`、`renderAgentIcon({tool, name})`、`showToast`、`copyText(文字, 提示)` |
| 时间 | `formatClock`、`formatFullTime`、`formatDuration`、`formatAge` |

上面没列的都是外壳内部的：别用 `document.getElementById` 去拿外壳的元素，名字和结构随时会改。`apiGet`、`apiPost` 直接调中控台自己的接口，待处理的 `request` 返回的 `path` 也走它；插件自己的数据用 `data`。

### 扩展位

一页写了 `slot`，别的插件就能往里摆东西，两边互不认识：

```js
const spot = host.extend('demo', {
  topbarButtons: function () { return '<button type="button" class="btn btn-secondary" id="checkBtn">核对</button>'; },
  topbarClick: function (e) { if (!e.target.closest('#checkBtn')) return false; check(); return true; },
  pill: function () { return busy ? { text: '正在核对…', title: '悬停时的说明', tone: 'busy' } : null; }
});
spot.redraw();   // 自己的内容变了，重画
```

| 方法 | 摆在哪 |
| --- | --- |
| `topbarButtons()` `topbarClick(e)` | 顶栏按钮和它的点击，认领了就返回 `true` |
| `pill()` | 顶栏标题旁的小标签。总是外壳摆，换到别的页自动消失 |
| `render(context)` `click(e, context)` `load(context)` | 页面上方的一块内容、它的点击、翻到这一页时读数据。`context` 是 `{busy, render(), run(名字, 异步函数)}`，`run` 期间 `busy` 是那个名字 |
| `panel()` | 简版内容：只在那一页停着、或那一页完全不管扩展时显示 |
| 其他名字 | 由有扩展位的那一页自己定，写在它自己的文档里。常用来取数据 |

有扩展位的那一页：

- 什么都不做，外壳就把上面几样摆在顶栏和页面上方。
- 要自己摆就调 `host.extensions`（自己的全部扩展位）或 `host.slot(名字)`（其中一个）：`join(方法, 参数)` 拼成 HTML，`each(方法, 参数)` 逐个调，`some(方法, a, b)` 有一个返回 `true` 就是 `true`，`all(方法, 参数)` 拿回各家返回值的列表（没有的不算）。自己调过哪个方法，外壳就不再替它摆那一样；它停着时外壳照样替它摆。`context` 由它自己给。
- `waiting()`：还有扩展它的插件装了、这次打开后没起来过，而且中控台还在启动它。取数据的结果是空的时候，用它分清「马上会有」和「没有」。中控台放弃启动以后（待处理里会有一条）变成 `false`；没设自动启动的，只在用户点了「启动」、还在等它起来时是 `true`。它变了会触发 `extensionsChanged`，不用自己定时去问。

页面要显示别的插件的数据，就用扩展方法取：对方在 `extend` 里给一个返回数据的方法，这一页用 `extensions.all(方法)` 拿，在 `extensionsChanged` 里重画。中控台不经手，也不认识这些数据。

## 样式

外壳发插件的 `.css` 时，自动把每条规则限在这个插件自己的地方，插件照平常写就行，不用加前缀。圈内是带 `data-plugin="<标识>"` 的元素和它里面的东西：

- 自己的每一页（`#view-<页面标识>`）；自己的页在显示时的顶栏按钮区；
- 自己用 `host.dialog` 开的弹窗的内容；
- 自己上报的待处理卡片；
- 自己往别人页面上加的每一块。别的插件加到自己页面上的，不在圈内。

规则是「被改样式的元素要在圈内」，选择器前面的条件可以在圈外，比如 `[data-theme="light"] .row`。几点要知道：

- 同样权重时，插件的样式赢过外壳的。`#view-demo .row` 这类带页面标识的写法照用。
- 改 `:root`、`body`、导航、弹窗外框不起作用。自己的颜色变量定义在 `:scope` 上，它就是圈的最外层元素。
- `@media`、`@supports` 照用。`@keyframes` 的名字全页面共用，起名带上插件标识；`@import` 不支持。
- 要 WebView2 118 以上（2023 年 10 月起的版本）。

### 公开的基础样式

下面这些由外壳提供，保证留着，插件直接用。外壳样式表里的其他类名是外壳自己的，随时会改。

<!-- base-styles -->

| 用途 | 类名 |
| --- | --- |
| 按钮 | `btn` 加 `btn-primary`、`btn-secondary` 或 `btn-danger-soft`，小号 `btn-sm`；`spinning` 让里面的图标转；`btn-row` 排一行按钮 |
| 分段按钮 | `segmented` 里放 `seg-btn`，选中加 `active` |
| 筛选按钮 | `role-pills` 里放 `role-pill`，选中加 `active`，数字用 `pill-num` |
| 状态小标签 | `status-pill` 加 `running`、`attention`、`danger`、`review`、`transition` 或 `idle`；里面的圆点 `dot`，会呼吸加 `pulse` |
| 顶栏小标签 | `page-pill`，圆点 `pill-dot`，加 `live`、`loading`、`stale` 或 `busy` |
| 提示框 | `alert-box` 加 `visible`，黄色再加 `warn` |
| 空状态 | `empty-state` |
| 表单 | `form-field`、`form-label`、`form-control`、`form-error`、`form-hint`；关闭按钮 `icon-close-btn` |
| 卡片 | `todo-card`，第一行 `card-line`（里面的 `time` 靠右），标题 `inspector-title` |
| 文字 | 出错的 `bad`，页面上的说明 `page-note` |
| 外壳函数画出来的 | `agent-icon-box`（`renderAgentIcon`）、`hl`（`highlightText`） |

颜色、圆角、阴影、字体用变量，深浅主题自动跟着变：

| 用途 | 变量 |
| --- | --- |
| 底色 | `--bg` `--surface` `--surface-elevated` `--surface-hover` `--surface-selected` `--surface-subtle` `--sidebar-bg` `--backdrop` `--track` |
| 文字 | `--text` `--text-secondary` `--text-muted` `--text-dim` `--mark-text` `--mark-bg` |
| 线 | `--border` `--border-strong` `--divider` `--tree-line` `--tree-line-active` |
| 强调 | `--accent` `--accent-solid` `--accent-solid-hover` `--accent-soft` `--accent-border` |
| 状态 | `--ok-fg` `--ok-bg` `--ok-bd` `--ok-text`，`--warn-fg` `--warn-bg` `--warn-bd` `--warn-text`，`--danger-fg` `--danger-bg` `--danger-bd` `--danger-text`，`--info-fg` `--info-bg` `--info-bd`，`--idle-fg` `--idle-bg` `--idle-bd`，`--cyan-fg` `--cyan-bg` `--cyan-bd` |
| 各家 AI | `--c-claude-fg` `--c-claude-bg` `--c-codex-fg` `--c-codex-bg` `--c-gemini-fg` `--c-gemini-bg` `--c-kimi-fg` `--c-kimi-bg` |
| 形状和字体 | `--radius-sm` `--radius-md` `--radius-lg` `--shadow-sm` `--shadow-md` `--shadow-drawer` `--scroll-thumb` `--scroll-thumb-hover` `--font-sans` `--font-mono` |

动画 `spin`（转圈）、`pulseDot`（呼吸）也可以用。

<!-- /base-styles -->

## 安全边界

装一个插件等于信任一段本机代码：它的启动命令会运行程序，它的页面脚本和中控台页面同权限（能调中控台自己的接口）。来路不明的插件不要装。

中控台保证的是：数据接口只能连本机；插件令牌只在后端读、不进网页；静态文件只能从插件自己的静态目录取；页面不能加载外部脚本，也不能直接连别处；本机接口照旧要中控台令牌。
