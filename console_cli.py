"""Command line of the console, for people and for the programs whose pages it shows. Where to find it is written in
%LOCALAPPDATA%/AgentConsole/location.json (docs/plugin-contract.md).

An open console does the work itself, so its page and its watching follow; otherwise it is done here, under the same lock.
Exit code 0: done, or nothing to do. 1: not done, or something needs looking at. 2: the command is wrong.
"""
import sys

if sys.version_info < (3, 13):
    sys.stderr.write("Agent 中控台要 Python 3.13 以上，这个是 %d.%d。装法：winget install Python.Python.3.13\n" % sys.version_info[:2])
    raise SystemExit(1)
sys.dont_write_bytecode = True

import argparse
import json
from pathlib import Path

import panel_config
from panel_data import APP_NAME, APP_ROOT, DATA_ROOT, VERSION, disabled_plugins, plugin_dirs
from panel_guard import ours
from panel_install import InstallError, Installer
from panel_location import OtherConsole, ask_console, console_open, program_env
from panel_plugins import Registry


def show(value, as_json):
    """JSON in plain ASCII, so that it reads the same in whatever encoding the caller expects."""
    if as_json:
        print(json.dumps(value))
        return
    print(value["message"])
    for line in [*value.get("output", []), *value.get("next", [])]:
        print(line)


def shortcut_python():
    """The Python an open console runs with, so a plugin's commands get to see the same one either way."""
    beside = Path(sys.executable).with_name("pythonw.exe")
    return beside if beside.is_file() else sys.executable


def installer(data_root):
    """(installer, what is wrong with settings.json). The console's own way to look, without its window."""
    settings, problem, _ = panel_config.read_object(data_root / "settings.json")
    registry = Registry(dirs=plugin_dirs(data_root, settings), disabled=disabled_plugins(settings))
    found = Installer(registry, default_sources=APP_ROOT / "plugins/sources.json", user_sources=data_root / "plugin-sources.json")
    registry.hold = found.held
    registry.scan()
    return found, problem


def change(data_root, command, **what):
    """Install or remove a plugin, by the open console or right here."""
    try:
        done = ask_console(data_root, {"command": command, "package": what.get("package", ""), "id": what.get("ident", ""),
                                       "deleteData": what.get("delete_data", False)})
    except OSError:
        return {"ok": False, "changed": False, "message": "与中控台通信中断。请先在插件管理页核对操作结果，必要时点击「恢复」后重试", "next": []}
    except OtherConsole as err:
        return {"ok": False, "changed": False, "message": str(err), "next": []}
    if done is not None:
        return done
    unreached = console_open(data_root)
    found, problem = installer(data_root)
    if problem:
        return {"ok": False, "changed": False, "message": f"设置文件 {data_root / 'settings.json'} 无效（{problem}），无法确定插件目录，请先修复", "next": []}
    done = found.carry_out(command, **what)
    if done["changed"]:
        try:
            # One that was opened meanwhile has not seen it yet.
            told = ask_console(data_root, {"command": "changed", "message": done["message"]}, timeout=10)
        except (OSError, OtherConsole):
            told = None
        if unreached and told is None:
            done["next"] = [*done["next"], "下一步：运行中的中控台无法通信（可能为旧版），请在插件管理页点击「刷新」或重启中控台"]
    return done


def listing(data_root):
    found, problem = installer(data_root)
    try:
        records = found._records()
    except InstallError as err:
        return {"ok": False, "version": VERSION, "running": console_open(data_root), "plugins": [], "message": str(err)}
    managed = found.overview()["managed"]
    rows = [{"id": row["id"], "name": row["name"], "version": row["version"], "state": row["state"], "stateText": row["stateText"],
             "reason": row["reason"], "managed": row["id"] in records and plugin.folder == found.folder / row["id"],
             "canRemove": managed.get(row["id"], {}).get("canUninstall", False), "folder": str(plugin.folder)}
            for row, plugin in zip(found.registry.describe()["plugins"], list(found.registry.listed))]
    lines = [f"{row['name']}（{row['id']}）{row['version']}，{row['stateText']}" + ("" if row["managed"] else "（手动安装）")
             + (f"：{row['reason']}" if row["reason"] else "") for row in rows]
    if problem:
        lines.append(f"设置文件无效（{problem}），以上为默认插件目录内容")
    return {"ok": not problem, "version": VERSION, "running": console_open(data_root), "plugins": rows,
            "message": "\n".join(lines or ["未安装插件"])}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="console_cli.py", description=f"{APP_NAME} {VERSION} 的命令行")
    parser.add_argument("--version", action="version", version=VERSION)
    parts = parser.add_subparsers(dest="part", required=True, metavar="plugin|doctor")
    plugin = parts.add_parser("plugin", help="装、移除、列出插件").add_subparsers(dest="action", required=True, metavar="install|remove|list")
    install = plugin.add_parser("install", help="装一个安装包，已经装着就换成包里那一版")
    install.add_argument("package", help="安装包（zip）")
    remove = plugin.add_parser("remove", help="移除一个插件，它的用户数据默认留着，以后重装会带回来")
    remove.add_argument("id", help="插件标识")
    remove.add_argument("--remove-data", action="store_true", help="用户数据也一起删，找不回来")
    parts_json = [install, remove, plugin.add_parser("list", help="列出插件"), parts.add_parser("doctor", help="体检，只看不改")]
    for one in parts_json:
        one.add_argument("--json", action="store_true", help="给程序读的输出")
    options = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        # Read by a program it is UTF-8 whatever Windows is set to; a window that lacks a character must not stop the work.
        stream.reconfigure(errors="replace", **({} if stream.isatty() else {"encoding": "utf-8"}))
    named = panel_config.named_data_root()
    ours(DATA_ROOT)
    program_env(DATA_ROOT, shortcut_python())
    if options.part == "doctor":
        from panel_doctor import examine
        report = examine(APP_ROOT, DATA_ROOT)
        show(report, options.json)
        return 0 if report["ok"] else 1
    if options.action == "list":
        done = listing(DATA_ROOT)
    elif not named:
        done = {"ok": False, "changed": False, "next": [], "message": f"这份（{APP_ROOT}）没有装过，不知道该动哪个设置目录。用装好的那份的 console_cli.py，"
                "或用环境变量 AGENT_CONSOLE_DATA_DIR 指明"}
    elif options.action == "install":
        done = change(DATA_ROOT, "install", package=str(Path(options.package).absolute()))
    else:
        done = change(DATA_ROOT, "remove", ident=options.id, delete_data=options.remove_data)
    show(done, options.json)
    return 0 if done["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
