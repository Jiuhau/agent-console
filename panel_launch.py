"""Running a plugin's own commands, the log of it, and the note with which an installer says "hands off".

Everything lives in `.install` next to the plugin's folder:
    logs/<id>.log   what was run, when, whether it worked, and what the program printed
    hold/<id>       somebody is changing this plugin's files right now (docs/plugin-contract.md)

A `start` command usually is the service itself, so its output file stays open for hours. The log is therefore
opened so that every write lands at the end whoever makes it, and is shortened in place: it is never renamed.
"""
from contextlib import suppress
import ctypes
from ctypes import wintypes
import json
import msvcrt
import os
from pathlib import Path
import subprocess
import time

from panel_guard import check, ours

WORK = ".install"
LOG_LIMIT = 1024 * 1024
LOG_KEEP = 256 * 1024
HOLD_SECONDS = 120  # a note older than this was left behind by an installer that broke off

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
_kernel.CreateFileW.restype = wintypes.HANDLE
APPEND_ONLY = 0x0004 | 0x0080 | 0x0100 | 0x00100000  # FILE_APPEND_DATA, attributes, SYNCHRONIZE; not FILE_WRITE_DATA
SHARE_ALL = 0x7


def log_path(plugin):
    return plugin.folder.parent / WORK / "logs" / f"{plugin.id}.log"


def hold_path(plugin):
    return plugin.folder.parent / WORK / "hold" / plugin.id


def on_hold(plugin, now=None):
    """An installer outside the console is changing this plugin's files."""
    try:
        age = (time.time() if now is None else now) - hold_path(plugin).stat().st_mtime
    except OSError:
        return False
    return abs(age) < HOLD_SECONDS


# ---------- the log ----------
def open_log(path):
    """For appending only, by Windows' own rule rather than Python's, so it also holds for the program it is handed to."""
    path.parent.mkdir(parents=True, exist_ok=True)
    check(path)  # Python does not see this one
    handle = _kernel.CreateFileW(str(path), APPEND_ONLY, SHARE_ALL, None, 4, 0x80, None)  # OPEN_ALWAYS
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_APPEND), "ab", buffering=0)


def write_log(plugin, text):
    """One line from the console itself. A log that cannot be written must not stop anything."""
    with suppress(OSError), open_log(log_path(plugin)) as out:
        out.write(f"-- {time.strftime('%F %T')} {text}\n".encode("utf-8"))


def _hidden(data, secret):
    return data.replace(secret, b"*" * len(secret)) if secret else data


def tidy_log(plugin, secret=""):
    """Blank out the plugin's token should its program have printed it, and cut a long log down to its end."""
    path, secret = log_path(plugin), secret.encode("utf-8")
    # Looked at every few seconds: nothing to do while neither the log nor the token is another one.
    with suppress(OSError):
        if plugin.tidied == (path.stat().st_size, secret):
            return
    try:
        with path.open("r+b") as file:
            size = file.seek(0, os.SEEK_END)
            plugin.tidied = (size, secret)
            long = size > LOG_LIMIT
            file.seek(size - LOG_KEEP if long else 0)
            data = file.read()
            if not long:
                at = data.find(secret) if secret else -1
                while at >= 0:
                    file.seek(at)
                    file.write(b"*" * len(secret))
                    at = data.find(secret, at + len(secret))
                return
            file.truncate(0)
        with open_log(path) as out:
            out.write("-- 前面的内容太长，已经删掉\n".encode("utf-8") + _hidden(data[data.find(b"\n") + 1:], secret))
    except OSError:
        pass  # not there yet, or not ours to change; the next round tries again


# ---------- the programs ----------
def launch(plugin, args, action, *, keep_data=True, how="", popen=subprocess.Popen):
    """Start one `manage` command, without a command interpreter and without waiting for it."""
    ours(plugin.folder)
    env = {**os.environ, "AGENT_CONSOLE_ACTION": action, "AGENT_CONSOLE_PLUGIN_DIR": str(plugin.folder),
           "AGENT_CONSOLE_KEEP_DATA": "1" if keep_data else "0"}
    options = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    # As the manifest writes it: what %VARIABLES% stand for is nobody's business in a log.
    command = json.dumps(plugin.manage[action]["command"], ensure_ascii=False)
    try:
        # A file, not a pipe: a service left running would hold a pipe open for ever.
        out = open_log(log_path(plugin))
    except OSError:
        out = None
    try:
        if out:
            with suppress(OSError):
                out.write(f"\n== {time.strftime('%F %T')} {how or action}：{command}\n".encode("utf-8"))
        return popen(args, cwd=plugin.folder, stdin=subprocess.DEVNULL, stdout=out or subprocess.DEVNULL,
                     stderr=out or subprocess.DEVNULL, env=env, **options)
    finally:
        if out:
            out.close()
