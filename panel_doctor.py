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
GET_PYTHON = "winget install Python.Python.3.13，或从 python.org 下载 3.13 及以上版本（安装时保留 tcl/tk）"
GET_WEBVIEW2 = "winget install Microsoft.EdgeWebView2Runtime，或从微软官网下载 Edge WebView2 Runtime"
LOADER = {"win-amd64": "x64", "win-arm64": "arm64", "win32": "x86"}
SHORTCUT = f"{APP_NAME}.lnk"


def finding(ident, name, state, text, fix=""):
    return {"id": ident, "name": name, "state": state, "text": text, "fix": fix}


# ---------- what it needs ----------
def python_works():
    have = "%d.%d.%d" % sys.version_info[:3]
    if sys.version_info[:2] < PYTHON:
        return finding("python", "Python", "bad", f"当前版本为 {have}，需要 {PYTHON[0]}.{PYTHON[1]} 及以上", GET_PYTHON)
    if not importlib.util.find_spec("_tkinter"):
        return finding("python", "Python", "bad", f"{have} 缺少 Tkinter，无法打开窗口", "重新运行 Python 安装程序，选择 Modify 并勾选 tcl/tk")
    return finding("python", "Python", "ok", f"{have}（含 Tkinter）")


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
        return finding("webview2", "WebView2", "bad", "无法加载内置 WebView2Loader，界面无法显示", "重新安装中控台")
    if not have:
        return finding("webview2", "WebView2", "bad", "未安装 Edge WebView2 Runtime，界面无法显示", GET_WEBVIEW2)
    number = have.split(".")[0]
    if number.isdigit() and int(number) < WEBVIEW2:
        return finding("webview2", "WebView2", "bad", f"版本 {have} 过旧，需要 {WEBVIEW2} 及以上", GET_WEBVIEW2)
    return finding("webview2", "WebView2", "ok", have)


# ---------- what install.ps1 put here ----------
def file_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def program_files(app_root, record):
    again = "重新安装中控台（运行安装包中的 install.ps1）"
    files = record.get("files") if isinstance(record, dict) else None
    if not isinstance(files, dict):
        return finding("files", "程序文件", "bad", "安装清单格式过旧或无法读取，无法核对", again)
    missing, changed = [], []
    for name, digest in files.items():
        try:
            if file_digest(app_root / name) != digest:
                changed.append(name)
        except OSError:
            missing.append(name)
    if missing or changed:
        parts = [f"{word} {len(names)} 个：{'、'.join(names[:5])}{'…' if len(names) > 5 else ''}"
                 for word, names in (("缺失", missing), ("内容已变更", changed)) if names]
        return finding("files", "程序文件", "bad", "；".join(parts), again)
    commit = f"，提交 {record['commit'][:7]}" if record.get("commit") else ""
    return finding("files", "程序文件", "ok", f"版本 {record.get('version')}{commit}，{len(files)} 个文件校验通过")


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
        return [finding("shortcuts", "快捷方式", "note", "读取失败，未核对")]
    rows = []
    for ident, name, path in (("startMenu", "开始菜单快捷方式", paths[0]), ("autostart", "登录自启快捷方式", paths[1])):
        link = found.get(path)
        if not link:
            rows.append(finding(ident, name, "bad", f"不存在：{path}", "重新安装中控台") if ident == "startMenu"
                        else finding(ident, name, "note", "未配置，登录 Windows 后不会自动启动"))
        elif not Path(link[0]).is_file():
            rows.append(finding(ident, name, "bad", f"指向的 Python 不存在：{link[0]}", "重新安装中控台"))
        elif str(app_root / "agent_panel.pyw").casefold() not in link[1].casefold():
            rows.append(finding(ident, name, "note", f"指向另一份安装：{link[2]}"))
        else:
            rows.append(finding(ident, name, "ok", path))
    return rows


def location(app_root):
    file, again = location_file(), "打开一次中控台，或重新安装"
    found = read_location()
    if not found:
        return finding("location", "位置文件", "bad", f"缺少 {file}，其他程序无法定位中控台", again)
    if not same_path(found.get("installDir"), app_root):
        return finding("location", "位置文件", "bad", f"指向另一份中控台：{found.get('installDir')}", "先核对插件和数据。运行多余副本的 uninstall.ps1 预览卸载范围，再卸载并打开保留的副本")
    data_root = panel_config.installed_data_root(app_root)  # not the one this run was told
    if not data_root:
        return finding("location", "位置文件", "bad", f"{app_root / 'local.json'} 未记录设置目录", "重新安装中控台")
    wrong = [key for key, value in describe(app_root, data_root.absolute()).items() if found.get(key) != value and key != "cli"]
    line = found.get("cli")
    if not (isinstance(line, list) and len(line) == 2 and all(isinstance(part, str) and Path(part).is_file() for part in line)):
        wrong.append("cli")  # whichever Python it names will do, as long as it is there
    if wrong:
        return finding("location", "位置文件", "bad", f"{'、'.join(wrong)} 与当前安装不一致", again)
    return finding("location", "位置文件", "ok", str(file))


def running(app_root, data_root):
    """(finding, whether a console is open)"""
    if not console_open(data_root):
        return finding("running", "中控台", "note", "未运行"), False
    try:
        hello = ask_console(data_root, {"command": "hello"})
    except OSError:
        hello = None
    except OtherConsole as err:
        return finding("running", "中控台", "bad", "响应的并非当前设置目录的中控台", str(err)), True
    restart = "右键托盘图标退出后重新打开"
    if not hello:
        return finding("running", "中控台", "bad", "正在运行但无法通信，可能为旧版本", restart), True
    if hello.get("version") != VERSION or not same_path(hello.get("installDir"), app_root):
        return finding("running", "中控台", "bad", f"运行中版本为 {hello.get('version')}（{hello.get('installDir')}），安装版本为 {VERSION}", restart), True
    return finding("running", "中控台", "ok", f"运行中，版本 {VERSION}"), True


# ---------- settings and plugins ----------
def settings_files(data_root):
    rows = []
    for name in ("settings.json", panel_config.CONFIG_FILE):
        if problem := panel_config.file_problem(data_root / name):
            rows.append(finding(name, f"设置文件 {name}", "bad", problem, f"修复 {data_root / name} 后重启中控台"))
    return rows or [finding("settings", "设置文件", "ok", str(data_root))]


def one_plugin(plugin, record, installer, is_open):
    row = lambda state, text, fix="": finding(f"plugin:{plugin.id}", f"插件「{plugin.name}」", state, text, fix)
    about = f"版本 {plugin.version}" + ("" if record else "（手动安装，无法通过中控台更新）")
    if plugin.state in ("invalid", "incompatible"):
        return row("bad", plugin.error, f"目录：{plugin.folder}，请重新安装")
    if record:
        if record["version"] != plugin.version:
            return row("bad", f"记录版本为 {record['version']}，实际版本为 {plugin.version}，可能在中控台外更换过", "请使用安装包重新安装")
        if wrong := installer.damaged(plugin.id, record):
            return row("bad", f"缺失或被修改 {len(wrong)} 个文件：{'、'.join(wrong[:5])}{'…' if len(wrong) > 5 else ''}",
                       "使用原安装包重新安装以修复")
    if plugin.state == "disabled":
        return row("note", f"{about}，已停用")
    if not plugin.remote:
        return row("ok", about)
    try:
        status, value = request(plugin, "GET", plugin.manage.get("health", {}).get("path", "/health"), timeout=3)
        why = "" if status == 200 else f"健康检查失败（HTTP {status}）"
    except PluginError as err:
        value, why = None, str(err)
    if why and not is_open:
        return row("note", f"{about}，中控台未运行，接口检查失败（{why}）")
    if why:
        return row("bad", f"接口检查失败：{why}", f"请在插件管理页点击「启动」；仍失败请查看日志 {log_path(plugin)}")
    answered = value.get("version") if isinstance(value, dict) else None
    if isinstance(answered, str) and answered != plugin.version:
        return row("bad", f"运行中接口版本为 {answered}，安装版本为 {plugin.version}", "重新安装或停止旧进程后点击「启动」")
    return row("ok", f"{about}，接口已响应")


def plugins(app_root, data_root, is_open):
    settings = panel_config.read_object(data_root / "settings.json")[0]
    registry = Registry(dirs=plugin_dirs(data_root, settings), disabled=disabled_plugins(settings))
    installer = Installer(registry, default_sources=app_root / "plugins/sources.json", user_sources=data_root / "plugin-sources.json")
    if not installer.folder:
        return [finding("plugins", "插件", "bad", "未配置插件目录", "修改或删除 settings.json 中的 pluginDirs")]
    registry.hold = installer.held
    registry.scan()
    rows = []
    try:
        records = installer._records()
    except InstallError as err:
        return [finding("plugins", "插件", "bad", str(err), "稍后重试检查；若持续异常请重启电脑")]
    journal = installer._journal()
    if journal is not None:
        rows.append(finding("unfinished", "插件安装", "bad", f"「{journal.get('name') or journal.get('id') or '插件'}」的插件操作未完成或仍在进行",
                            "操作仍在进行时请等待，否则请在插件管理页点击「恢复」"))
    if not registry.listed and journal is None:
        rows.append(finding("plugins", "插件", "note", f"未安装插件（{installer.folder}）"))
    for plugin in registry.listed:
        ours = plugin.folder == installer.folder / plugin.id
        rows.append(one_plugin(plugin, records.get(plugin.id) if ours else None, installer, is_open))
    here = {plugin.id for plugin in registry.listed} | ({journal.get("id")} if journal else set())
    for ident in sorted(records.keys() - here):
        rows.append(finding(f"plugin:{ident}", f"插件「{ident}」", "bad", "有安装记录但目录不存在",
                            f"重新安装，或删除安装记录和上一版备份：{command_text('plugin', 'remove', ident, app_root=app_root)}"))
    items, problems = installer.sources()
    rows += [finding("sources", "安装来源清单", "bad", text, "修复或删除该条目") for text in problems]
    return rows + leftovers(items, here)


def leftovers(items, here, found=None):
    """Things that still start by themselves for a manager whose page or program is gone."""
    rows = []
    for entry, kind, name, command in listed(items.values()) if found is None else found:
        what = f"{'开机启动项' if kind == 'run' else '计划任务'} {name}"
        if not leads_somewhere(command):
            gone = next((str(path) for path in files_in(command) if not path.is_file()), command)
            rows.append(finding(f"startup:{name}", what, "bad", f"「{entry['name']}」残留，目标文件 {gone} 不存在", f"移除命令：{how_to_remove(kind, name)}"))
        elif entry["id"] not in here:
            rows.append(finding(f"startup:{name}", what, "note", f"属于「{entry['name']}」，未安装对应插件；不需要请用原程序卸载"))
    return rows or [finding("startup", "自启项", "ok", "无残留")]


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
        checks.append(finding("files", "程序文件", "note", f"当前目录（{app_root}）不是正式安装位置，仅检查前置环境。"
                              + (f"已安装于 {where}，检查请运行该目录下的 console_cli.py doctor" if where else "请运行 install.ps1 安装")))
    bad = [check for check in checks if check["state"] == "bad"]
    marks = {"ok": "正常  ", "note": "提示  ", "bad": "异常  "}
    lines = [f"{APP_NAME} {VERSION}（{app_root}）"]
    for check in checks:
        lines.append(f"  {marks[check['state']]}{check['name']}：{check['text']}")
        if check["fix"]:
            lines.append(f"        处理建议：{check['fix']}")
    lines.append(f"共 {len(bad)} 项异常" if bad else "全部正常")
    return {"ok": not bad, "version": VERSION, "commit": record.get("commit", "") if isinstance(record, dict) else "",
            "installed": installed, "installDir": str(app_root), "dataDir": str(data_root), "checks": checks, "message": "\n".join(lines)}


if __name__ == "__main__":  # install.ps1 asks this before it puts anything anywhere
    row = webview2_works(Path(sys.argv[2])) if sys.argv[1:2] == ["webview2"] else None
    if row is None:
        raise SystemExit("python panel_doctor.py webview2 <程序目录>")
    if row["state"] == "bad":
        print(f"{row['text']}。装法：{row['fix']}" if row["fix"] else row["text"])
    raise SystemExit(row["state"] == "bad")
