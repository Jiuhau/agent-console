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
        return f"{data_root} 不存在"
    if os.path.isjunction(data_root) or data_root.is_symlink():
        return ""  # only the link itself goes
    root = str(data_root.resolve()).casefold().rstrip("\\") + "\\"
    if not (data_root / MARK).is_file() or (str(APP_ROOT).casefold() + "\\").startswith(root):
        return f"{data_root} 安装前已有其他内容或包含安装目录，不自动删除。请核对后仅删除所需文件"
    return ""


def links(data_root):
    return [str(path) for _, path, link in walk(data_root) if link] if data_root.is_dir() else []


def plan(data_root, remove_data, skip_plugins):
    found, _ = installer(data_root)
    records = found._records()
    if records and skip_plugins:
        print(f"跳过插件卸载（-SkipPlugins）：{'、'.join(sorted(records))}。外部程序将保留。若同时删除设置目录，其中的插件和数据也会删除。")
    for ident in sorted(records) if not skip_plugins else []:
        plugin = found._external(ident)
        what = [word for word, name in (("停止", "stop"), ("卸载", "uninstall")) if plugin and plugin.manage.get(name)]
        print(f"插件「{plugin.name if plugin else ident}」：" + (f"执行{'、'.join(what)}命令，" if what else "") + "删除插件文件和上一版备份。目录外的程序和数据由插件自行处理，可能保留。"
              + ("同时删除插件数据，无法恢复。" if remove_data else "保留插件数据。重装时恢复，同名程序文件仍留在备份目录。"))
    for plugin in by_hand(found):
        print(f"插件「{plugin.name}」为手动安装（{plugin.folder}），" + ("将尝试停止插件，设置目录内的文件会随目录删除；" if remove_data and not why_not_data(data_root) else "保留插件文件；")
              + ("不会执行卸载命令，外部程序可能保留。如需卸载请先在插件管理页点击「卸载」。" if plugin.manage.get("uninstall") else "未提供卸载命令，外部程序可能保留。"))
    if not remove_data:
        print(f"保留设置与缓存目录：{data_root}。如需一并删除请加 -RemoveData。")
    elif why := why_not_data(data_root):
        print(why + "。")
    elif os.path.isjunction(data_root) or data_root.is_symlink():
        print(f"设置目录 {data_root} 是联接，仅删除联接本身，不改动 {os.path.realpath(data_root)}。")
    else:
        print(f"删除设置与缓存目录及其中的插件文件和数据，无法恢复：{data_root}")
        for link in links(data_root):
            print(f"  {link} 是联接，只删联接，它指向的内容不动。")
    return 0


def remove_plugins(data_root, delete_data):
    found, problem = installer(data_root)
    if problem:
        print(f"设置文件 settings.json 无效（{problem}），无法确定插件目录。")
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
                    print(f"正在停止手动安装的插件「{plugin.name}」（最多等待 {STOP_SECONDS} 秒）。", flush=True)
                    process = launch(plugin, args, "stop")
                    try:
                        process.wait(STOP_SECONDS)
                    except subprocess.TimeoutExpired:
                        kill_tree(process.pid)  # whatever it is waiting for; the folder tells whether that matters
                        print(f"插件「{plugin.name}」停止命令超时（{STOP_SECONDS} 秒），已强制结束。", flush=True)
            except (OSError, ValueError):
                print(f"插件「{plugin.name}」未能停止。")
    try:
        remove_tree(data_root, seconds=10)  # programs just stopped need a moment to let go
        print(f"已删除设置与缓存目录：{data_root}")
        return 0
    except OSError as err:
        last = err.filename or data_root
    print(f"设置目录未能完全删除：{last}。请检查占用情况，关闭相关程序后手动删除 {data_root}。")
    return 1


def left(data_root):
    """Set up by the managers themselves, at their own places: only they know all of it, so it is only told."""
    found, _ = installer(data_root)
    rows = listed(found.sources()[0].values())
    if rows:
        print("以下自启项属于各主程序，中控台未改动。如需移除请使用原程序卸载，若原程序已不存在可执行：")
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
