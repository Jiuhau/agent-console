"""What uninstall.ps1 leaves to Python: the plugins and the settings folder. Not for use by hand.

    python panel_uninstall.py plan [--remove-data] [--skip-plugins]   say what will happen
    python panel_uninstall.py plugins [--delete-data]                 stop and remove every plugin installed by the console
    python panel_uninstall.py data                                    delete the settings folder, never what a link in it leads to;
                                                                      exit code 1: not all of it went, 3: left alone on purpose
    python panel_uninstall.py left                                    say what is still there afterwards, and how to undo it
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys

import panel_config
from console_cli import installer, shortcut_python
from panel_data import APP_ROOT, DATA_ROOT
from panel_guard import ours
from panel_install import InstallError, kill_tree, remove_tree, walk
from panel_location import program_env
from panel_launch import launch
from panel_plugins import command_line
from panel_startup import how_to_remove, listed

MARK = ".agent-console-data"
STOP_SECONDS = 20
LEFT_ALONE = 3


def by_hand(found):
    """The plugins somebody put there without the console."""
    records = found._records()
    return [p for p in found.registry.listed if p.id not in records or p.folder != found.folder / p.id]


def why_not_data(data_root):
    """Why the settings folder is not deleted whole, or ""."""
    if not data_root.exists():
        return f"{data_root} 本来就不在"
    if os.path.isjunction(data_root) or data_root.is_symlink():
        return ""  # only the link itself goes
    root = str(data_root.resolve()).casefold().rstrip("\\") + "\\"
    if not (data_root / MARK).is_file() or (str(APP_ROOT).casefold() + "\\").startswith(root):
        return f"{data_root} 在安装前就有别的内容，或者包着安装目录，不自动删。确认后请自己删"
    return ""


def links(data_root):
    return [str(path) for _, path, link in walk(data_root) if link] if data_root.is_dir() else []


def plan(data_root, remove_data, skip_plugins):
    found, _ = installer(data_root)
    records = found._records()
    if records and skip_plugins:
        print(f"插件不动（-SkipPlugins）：{'、'.join(sorted(records))}。它们的程序会留在电脑上。")
    for ident in sorted(records) if not skip_plugins else []:
        plugin = found._external(ident)
        what = [word for word, name in (("停止", "stop"), ("卸载", "uninstall")) if plugin and plugin.manage.get(name)]
        print(f"插件「{plugin.name if plugin else ident}」：" + (f"运行它的{'、'.join(what)}命令，" if what else "") + "删掉装进去的文件。"
              + ("它的数据也删。" if remove_data else "它的数据留着，以后重装会带回来。"))
    for plugin in by_hand(found):
        print(f"插件「{plugin.name}」是手工放进去的（{plugin.folder}），" + ("停掉它，文件随设置目录一起删；" if remove_data and not why_not_data(data_root) else "不动它；")
              + ("它自己的卸载命令不会跑，要跑就先在插件管理页点它的「卸载」。" if plugin.manage.get("uninstall") else "它没带卸载命令。"))
    if not remove_data:
        print(f"设置和缓存留在 {data_root}。要一起删，加 -RemoveData。")
    elif why := why_not_data(data_root):
        print(why + "。")
    elif os.path.isjunction(data_root) or data_root.is_symlink():
        print(f"设置目录 {data_root} 是个联接，只删联接，{os.path.realpath(data_root)} 里的东西不动。")
    else:
        print(f"删掉设置和缓存：{data_root}")
        for link in links(data_root):
            print(f"  {link} 是联接，只删联接，它指向的内容不动。")
    return 0


def remove_plugins(data_root, delete_data):
    found, problem = installer(data_root)
    if problem:
        print(f"设置文件 settings.json 用不了（{problem}），不知道插件装在哪。")
        return 1
    found.tell = lambda text: print(text, flush=True)  # with the console closed there is no page to look at
    failed = False
    for ident in sorted(found._records()):
        done = found.carry_out("remove", ident=ident, delete_data=delete_data)
        failed |= not done["ok"]
        print("\n".join([done["message"], *done.get("output", []), *done["next"]]), flush=True)
    return 1 if failed else 0


def remove_data(data_root):
    if why := why_not_data(data_root):
        print(why + "。")
        return LEFT_ALONE if data_root.exists() else 0
    if not (os.path.isjunction(data_root) or data_root.is_symlink()):
        found, _ = installer(data_root)
        for plugin in by_hand(found):  # it runs in there, and would hold on to its folder
            try:
                if args := command_line(plugin, "stop"):
                    print(f"停掉手工放进去的插件「{plugin.name}」，最多等 {STOP_SECONDS} 秒。", flush=True)
                    process = launch(plugin, args, "stop")
                    try:
                        process.wait(STOP_SECONDS)
                    except subprocess.TimeoutExpired:
                        kill_tree(process.pid)  # whatever it is waiting for; the folder tells whether that matters
                        print(f"插件「{plugin.name}」的停止命令 {STOP_SECONDS} 秒还没跑完，不等了，已结束它。", flush=True)
            except (OSError, ValueError):
                print(f"插件「{plugin.name}」没停下来。")
    try:
        remove_tree(data_root, seconds=10)  # programs just stopped need a moment to let go
        print(f"删掉了设置和缓存：{data_root}")
        return 0
    except OSError as err:
        last = err.filename or data_root
    print(f"设置目录没删干净：{last} 还被占用。关掉用着它的程序，再手动删 {data_root}。")
    return 1


def left(data_root):
    """Set up by the managers themselves, at their own places: only they know all of it, so it is only told."""
    found, _ = installer(data_root)
    rows = listed(found.sources()[0].values())
    if rows:
        print("还有这些会自己启动，是各家主程序的，中控台没动。不要了就用那一家自己的卸载程序；它已经不在了，再用后面这条命令删：")
    for entry, kind, name, _ in rows:
        print(f"  「{entry['name']}」的{'开机启动项' if kind == 'run' else '计划任务'} {name}：{how_to_remove(kind, name)}")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["plan", "plugins", "data", "left"])
    parser.add_argument("--remove-data", action="store_true")
    parser.add_argument("--delete-data", action="store_true")
    parser.add_argument("--skip-plugins", action="store_true")
    options = parser.parse_args()
    sys.stdout.reconfigure(errors="replace")
    if not panel_config.named_data_root():
        print(f"{APP_ROOT} 里没有记着设置目录在哪，什么都没动。")
        return 1
    program_env(DATA_ROOT, shortcut_python())
    data_root = DATA_ROOT.absolute()
    ours(data_root)
    try:
        if options.step == "plan":
            return plan(data_root, options.remove_data, options.skip_plugins)
        if options.step == "plugins":
            return remove_plugins(data_root, options.delete_data)
        return remove_data(data_root) if options.step == "data" else left(data_root)
    except InstallError as err:  # which plugins there are is not known, so nothing is done as if there were none
        print(f"{err}。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
