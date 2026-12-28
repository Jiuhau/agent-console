"""Is this console all there? Looks at everything it needs and everything it put somewhere, and changes nothing.

Every finding is {id, name, state, text, fix}: `ok`, `note` (worth knowing, nothing wrong) or `bad` (with what to do).
"""
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig

import panel_config
from panel_data import APP_NAME, DATA_ROOT, VERSION, disabled_plugins, plugin_dirs, read_json
from panel_install import InstallError, Installer
from panel_launch import log_path
from panel_location import INSTALLED, OtherConsole, ask_console, command_text, console_open, describe, location_file, read_location, same_path
from panel_plugins import PluginError, Registry, request
from panel_startup import files_in, how_to_remove, leads_somewhere, listed

PYTHON = (3, 13)
WEBVIEW2 = 118
GET_PYTHON = "winget install Python.Python.3.13，或到 python.org 下载 3.13 以上（安装时保留 tcl/tk 那一项）"
GET_WEBVIEW2 = "winget install Microsoft.EdgeWebView2Runtime，或到微软网站下载 Edge WebView2 Runtime"
LOADER = {"win-amd64": "x64", "win-arm64": "arm64", "win32": "x86"}
SHORTCUT = f"{APP_NAME}.lnk"


def finding(ident, name, state, text, fix=""):
    return {"id": ident, "name": name, "state": state, "text": text, "fix": fix}


# ---------- what it needs ----------
def python_works():
    have = "%d.%d.%d" % sys.version_info[:3]
    if sys.version_info[:2] < PYTHON:
        return finding("python", "Python", "bad", f"现在用的是 {have}，要 {PYTHON[0]}.{PYTHON[1]} 以上", GET_PYTHON)
    if not importlib.util.find_spec("_tkinter"):
        return finding("python", "Python", "bad", f"{have} 没有带 Tkinter，窗口开不了", "重跑 Python 安装程序，选 Modify，勾上 tcl/tk")
    return finding("python", "Python", "ok", f"{have}，带 Tkinter")


def webview2_version(app_root):
    """The version of the browser the window would get, or "" when there is none."""
    loader = ctypes.WinDLL(str(Path(app_root) / "assets/webview2" / LOADER.get(sysconfig.get_platform(), "x64") / "WebView2Loader.dll"))
    ask = loader.GetAvailableCoreWebView2BrowserVersionString
    ask.argtypes, ask.restype = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)], ctypes.c_long
    found = ctypes.c_void_p()
    if ask(None, ctypes.byref(found)) < 0 or not found.value:
        return ""
    try:
        return ctypes.wstring_at(found.value)
    finally:
        free = ctypes.windll.ole32.CoTaskMemFree
        free.argtypes = [ctypes.c_void_p]
        free(found)


def webview2_works(app_root, version=webview2_version):
    try:
        have = version(app_root)
    except OSError:
        return finding("webview2", "WebView2", "bad", "程序自带的 WebView2 加载器读不了，界面出不来", "重新装一遍中控台")
    if not have:
        return finding("webview2", "WebView2", "bad", "没装 Edge WebView2 Runtime，界面出不来", GET_WEBVIEW2)
    number = have.split(".")[0]
    if number.isdigit() and int(number) < WEBVIEW2:
        return finding("webview2", "WebView2", "bad", f"版本 {have} 太旧，要 {WEBVIEW2} 以上", GET_WEBVIEW2)
    return finding("webview2", "WebView2", "ok", have)


# ---------- what install.ps1 put here ----------
def file_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def program_files(app_root, record):
    again = "重新装一遍中控台（安装包里的 install.ps1）"
    files = record.get("files") if isinstance(record, dict) else None
    if not isinstance(files, dict):
        return finding("files", "程序文件", "bad", "安装清单是旧格式或读不出来，核对不了", again)
    missing, changed = [], []
    for name, digest in files.items():
        try:
            if file_digest(app_root / name) != digest:
                changed.append(name)
        except OSError:
            missing.append(name)
    if missing or changed:
        parts = [f"{word} {len(names)} 个：{'、'.join(names[:5])}{'…' if len(names) > 5 else ''}"
                 for word, names in (("缺了", missing), ("和装的时候不一样", changed)) if names]
        return finding("files", "程序文件", "bad", "；".join(parts), again)
    commit = f"，提交 {record['commit'][:7]}" if record.get("commit") else ""
    return finding("files", "程序文件", "ok", f"版本 {record.get('version')}{commit}，{len(files)} 个文件都对")


def read_shortcuts(paths):
    """{path: [target, arguments, folder]} of the ones that exist."""
    script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;$s=New-Object -ComObject WScript.Shell;"
              "$o=@{};foreach($p in ($env:PANEL_LINKS -split '\\|')){if(Test-Path -LiteralPath $p){$l=$s.CreateShortcut($p);"
              "$o[$p]=@($l.TargetPath,$l.Arguments,$l.WorkingDirectory)}};ConvertTo-Json $o -Compress")
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, timeout=60,
                          env={**os.environ, "PANEL_LINKS": "|".join(map(str, paths))}, creationflags=subprocess.CREATE_NO_WINDOW)
    return json.loads(done.stdout.decode("utf-8-sig", "replace") or "{}")


def shortcuts(app_root, record, read=read_shortcuts):
    folders = [record.get(key) for key in ("startMenu", "startup")]
    if not all(isinstance(folder, str) and folder for folder in folders):
        return []  # an old record; the files say so already
    paths = [str(Path(folder) / SHORTCUT) for folder in folders]
    try:
        found = read(paths)
    except (OSError, ValueError, subprocess.SubprocessError):
        return [finding("shortcuts", "快捷方式", "note", "没读出来，没核对")]
    rows = []
    for ident, name, path in (("startMenu", "开始菜单快捷方式", paths[0]), ("autostart", "登录自启快捷方式", paths[1])):
        link = found.get(path)
        if not link:
            rows.append(finding(ident, name, "bad", f"没有了：{path}", "重新装一遍中控台") if ident == "startMenu"
                        else finding(ident, name, "note", "没有，登录 Windows 后不会自动打开"))
        elif not Path(link[0]).is_file():
            rows.append(finding(ident, name, "bad", f"它用的 Python 不在了：{link[0]}", "重新装一遍中控台"))
        elif str(app_root / "agent_panel.pyw").casefold() not in link[1].casefold():
            rows.append(finding(ident, name, "note", f"指的是另一份：{link[2]}"))
        else:
            rows.append(finding(ident, name, "ok", path))
    return rows


def location(app_root):
    file, again = location_file(), "打开一次中控台，或重新装一遍"
    found = read_location()
    if not found:
        return finding("location", "位置文件", "bad", f"没有 {file}，别的程序找不到中控台", again)
    if not same_path(found.get("installDir"), app_root):
        return finding("location", "位置文件", "bad", f"指的是另一份中控台：{found.get('installDir')}", "只留一份：多出来的那份运行它的 uninstall.ps1，再打开一次留下的")
    data_root = panel_config.installed_data_root(app_root)  # not the one this run was told
    if not data_root:
        return finding("location", "位置文件", "bad", f"{app_root / 'local.json'} 里没有记着设置目录", "重新装一遍中控台")
    wrong = [key for key, value in describe(app_root, data_root.absolute()).items() if found.get(key) != value and key != "cli"]
    line = found.get("cli")
    if not (isinstance(line, list) and len(line) == 2 and all(isinstance(part, str) and Path(part).is_file() for part in line)):
        wrong.append("cli")  # whichever Python it names will do, as long as it is there
    if wrong:
        return finding("location", "位置文件", "bad", f"{'、'.join(wrong)} 和现在的不一样", again)
    return finding("location", "位置文件", "ok", str(file))


def running(app_root, data_root):
    """(finding, whether a console is open)"""
    if not console_open(data_root):
        return finding("running", "中控台", "note", "没开着"), False
    try:
        hello = ask_console(data_root, {"command": "hello"})
    except OSError:
        hello = None
    except OtherConsole as err:
        return finding("running", "中控台", "bad", "接话的不是这份设置目录的中控台", str(err)), True
    restart = "在托盘图标上右键退出，再打开"
    if not hello:
        return finding("running", "中控台", "bad", "开着，但接不上话，多半还是旧版本", restart), True
    if hello.get("version") != VERSION or not same_path(hello.get("installDir"), app_root):
        return finding("running", "中控台", "bad", f"开着的是 {hello.get('version')}（{hello.get('installDir')}），装着的是 {VERSION}", restart), True
    return finding("running", "中控台", "ok", f"开着，版本 {VERSION}"), True


# ---------- settings and plugins ----------
def settings_files(data_root):
    rows = []
    for name in ("settings.json", panel_config.CONFIG_FILE):
        if problem := panel_config.file_problem(data_root / name):
            rows.append(finding(name, f"设置文件 {name}", "bad", problem, f"改好 {data_root / name}，再重开中控台"))
    return rows or [finding("settings", "设置文件", "ok", str(data_root))]


def one_plugin(plugin, record, installer, is_open):
    row = lambda state, text, fix="": finding(f"plugin:{plugin.id}", f"插件「{plugin.name}」", state, text, fix)
    about = f"版本 {plugin.version}" + ("" if record else "，手工放进去的，中控台不能更新它")
    if plugin.state in ("invalid", "incompatible"):
        return row("bad", plugin.error, f"文件夹是 {plugin.folder}，重新装一次它的安装包")
    if record:
        if record["version"] != plugin.version:
            return row("bad", f"账上是 {record['version']}，文件夹里是 {plugin.version}，不是从中控台换的", "用它的安装包重新装一次")
        if wrong := installer.damaged(plugin.id, record):
            return row("bad", f"缺了或被改过 {len(wrong)} 个文件：{'、'.join(wrong[:5])}{'…' if len(wrong) > 5 else ''}",
                       "用同一个安装包再装一次，会补回来")
    if plugin.state == "disabled":
        return row("note", f"{about}。停用着")
    if not plugin.remote:
        return row("ok", about)
    try:
        status, value = request(plugin, "GET", plugin.manage.get("health", {}).get("path", "/health"), timeout=3)
        why = "" if status == 200 else f"健康检查没通过（HTTP {status}）"
    except PluginError as err:
        value, why = None, str(err)
    if why and not is_open:
        return row("note", f"{about}。中控台没开着，它的接口也没在跑")
    if why:
        return row("bad", f"接口没在跑：{why}", f"在插件管理页点它的「启动」；还不行看记录 {log_path(plugin)}")
    answered = value.get("version") if isinstance(value, dict) else None
    if isinstance(answered, str) and answered != plugin.version:
        return row("bad", f"在跑的接口是 {answered}，装着的是 {plugin.version}", "用它的安装包重新装一次，或停掉旧的那个程序再点「启动」")
    return row("ok", f"{about}，接口在应答")


def plugins(app_root, data_root, is_open):
    settings = panel_config.read_object(data_root / "settings.json")[0]
    registry = Registry(dirs=plugin_dirs(data_root, settings), disabled=disabled_plugins(settings))
    installer = Installer(registry, default_sources=app_root / "plugins/sources.json", user_sources=data_root / "plugin-sources.json")
    if not installer.folder:
        return [finding("plugins", "插件", "bad", "设置里没有插件目录", "改 settings.json 的 pluginDirs，或把那一项删掉")]
    registry.hold = installer.held
    registry.scan()
    rows = []
    try:
        records = installer._records()
    except InstallError as err:
        return [finding("plugins", "插件", "bad", str(err), "过一会儿再体检一次；总这样就重启电脑")]
    journal = installer._journal()
    if journal is not None:
        rows.append(finding("unfinished", "插件安装", "bad", f"给「{journal.get('name') or journal.get('id') or '某个插件'}」做的安装操作没做完（或正在做）",
                            "正在装就等它做完；不是的话到插件管理页点「恢复」"))
    if not registry.listed and journal is None:
        rows.append(finding("plugins", "插件", "note", f"一个都没装（{installer.folder}）"))
    for plugin in registry.listed:
        ours = plugin.folder == installer.folder / plugin.id
        rows.append(one_plugin(plugin, records.get(plugin.id) if ours else None, installer, is_open))
    here = {plugin.id for plugin in registry.listed} | ({journal.get("id")} if journal else set())
    for ident in sorted(records.keys() - here):
        rows.append(finding(f"plugin:{ident}", f"插件「{ident}」", "bad", "账上有它，文件夹却没有了",
                            f"再装一次它的安装包，或去掉记录：{command_text('plugin', 'remove', ident, app_root=app_root)}"))
    items, problems = installer.sources()
    rows += [finding("sources", "安装来源清单", "bad", text, "改好或删掉那一条") for text in problems]
    return rows + leftovers(items, here)


def leftovers(items, here, found=None):
    """Things that still start by themselves for a manager whose page or program is gone."""
    rows = []
    for entry, kind, name, command in listed(items.values()) if found is None else found:
        what = f"{'开机启动项' if kind == 'run' else '计划任务'} {name}"
        if not leads_somewhere(command):
            gone = next((str(path) for path in files_in(command) if not path.is_file()), command)
            rows.append(finding(f"startup:{name}", what, "bad", f"「{entry['name']}」留下的，它要运行的 {gone} 已经不在了", f"删掉它：{how_to_remove(kind, name)}"))
        elif entry["id"] not in here:
            rows.append(finding(f"startup:{name}", what, "note", f"是「{entry['name']}」的，中控台里没装它的插件。不要它了就用它自己的卸载程序"))
    return rows or [finding("startup", "自启项", "ok", "没有残留")]


# ---------- all of it ----------
def examine(app_root, data_root=DATA_ROOT):
    app_root, data_root = Path(app_root), Path(data_root).absolute()
    checks = [python_works(), webview2_works(app_root)]
    record = read_json(app_root / INSTALLED, None)
    installed = (app_root / INSTALLED).is_file()
    if installed:
        checks += [program_files(app_root, record), *shortcuts(app_root, record if isinstance(record, dict) else {}), location(app_root)]
        opened, is_open = running(app_root, data_root)
        checks += [opened, *settings_files(data_root), *plugins(app_root, data_root, is_open)]
    else:
        where = (read_location() or {}).get("installDir", "")
        checks.append(finding("files", "程序文件", "note", f"这里（{app_root}）不是装好的那份，只看了前置软件。"
                              + (f"装好的在 {where}，体检它运行那里的 console_cli.py doctor" if where else "装：运行 install.ps1")))
    bad = [check for check in checks if check["state"] == "bad"]
    marks = {"ok": "好    ", "note": "提示  ", "bad": "不对  "}
    lines = [f"{APP_NAME} {VERSION}（{app_root}）"]
    for check in checks:
        lines.append(f"  {marks[check['state']]}{check['name']}：{check['text']}")
        if check["fix"]:
            lines.append(f"        怎么办：{check['fix']}")
    lines.append(f"有 {len(bad)} 项不对" if bad else "都好")
    return {"ok": not bad, "version": VERSION, "commit": record.get("commit", "") if isinstance(record, dict) else "",
            "installed": installed, "installDir": str(app_root), "dataDir": str(data_root), "checks": checks, "message": "\n".join(lines)}


if __name__ == "__main__":  # install.ps1 asks this before it puts anything anywhere
    row = webview2_works(Path(sys.argv[2])) if sys.argv[1:2] == ["webview2"] else None
    if row is None:
        raise SystemExit("python panel_doctor.py webview2 <程序目录>")
    if row["state"] == "bad":
        print(f"{row['text']}。装法：{row['fix']}" if row["fix"] else row["text"])
    raise SystemExit(row["state"] == "bad")
