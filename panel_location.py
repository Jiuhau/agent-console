"""Where this console is, for programs beside it, and how one of them reaches the console that is open.

    %LOCALAPPDATA%/AgentConsole/location.json   version, folders and command line of the installed copy. Always
                                                    there, wherever the settings folder is (docs/plugin-contract.md)
    <settings folder>/console-link.json             while the console is open: its port and a token good only for
                                                    handing it a command-line request

Run by install.ps1 as `python panel_location.py publish`.
"""
import ctypes
from ctypes import wintypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import sys

import panel_config
from panel_data import APP_ROOT, VERSION, plugin_dirs, read_json, write_json
from panel_guard import local_app_data, ours

INSTALLED = "installed-files.json"
LINK = "console-link.json"
CLI = "console_cli.py"


# ---------- where it is ----------
def location_file():
    """Its fixed place, or None when Windows does not say where per-user programs keep things."""
    base = local_app_data()
    return base / "AgentConsole/location.json" if base else None


def read_location():
    file = location_file()
    found = read_json(file, None) if file else None
    return found if isinstance(found, dict) else None


def console_python(executable=None):
    """The python.exe next to the one running: with pythonw.exe a command line would say nothing."""
    exe = Path(executable or sys.executable)
    beside = exe.with_name("python.exe")
    return beside if beside.is_file() else exe


def cli(app_root=APP_ROOT):
    return [str(console_python()), str(Path(app_root) / CLI)]


def command_text(*args, app_root=APP_ROOT):
    """A command line to copy into PowerShell."""
    return "& " + " ".join(f'"{part}"' for part in cli(app_root)) + "".join(f" {arg}" for arg in args)


def describe(app_root, data_root):
    settings = panel_config.read_object(Path(data_root) / "settings.json")[0]
    folders = plugin_dirs(Path(data_root), settings)
    return {"version": VERSION, "installDir": str(app_root), "dataDir": str(data_root),
            "pluginDir": str(folders[0]) if folders else "", "cli": cli(app_root)}


def publish(app_root=APP_ROOT):
    """Say where the installed copy is, with the settings folder it was installed with: this one run may have been told
    another. One that runs from its source is somebody trying something out and says nothing. uninstall.ps1 takes it away."""
    file, own = location_file(), panel_config.installed_data_root(app_root)
    if not file or not own or not (Path(app_root) / INSTALLED).is_file():
        return False
    found = describe(Path(app_root), own.absolute())
    if read_location() != found:
        write_json(file, found)
    return True


def same_path(one, other):
    return isinstance(one, (str, Path)) and os.path.normcase(os.path.abspath(one)) == os.path.normcase(os.path.abspath(other))


def program_env(data_root, python=None):
    """What a plugin's own programs get to know about this console (docs/plugin-contract.md)."""
    os.environ["AGENT_CONSOLE_DATA_DIR"] = str(Path(data_root).resolve())
    os.environ["AGENT_CONSOLE_PYTHON"] = str(python or sys.executable)


# ---------- the console that is open ----------
def instance_token(data_root):
    return hashlib.sha256(str(Path(data_root).resolve()).casefold().encode()).hexdigest()[:24]


def mutex_name(data_root):
    return "Local\\AgentConsole-" + instance_token(data_root)


class OtherConsole(RuntimeError):
    """Who answers is not the console of this settings folder, so it is asked for nothing."""


def console_open(data_root):
    """Whether a console is open for this settings folder, whatever version it is."""
    ours(data_root)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.argtypes, kernel.OpenMutexW.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenMutexW(0x00100000, False, mutex_name(data_root))  # SYNCHRONIZE
    if handle:
        kernel.CloseHandle(handle)
    return bool(handle)


def leave_link(data_root, port, token):
    write_json(Path(data_root) / LINK, {"pid": os.getpid(), "port": port, "token": token})


def drop_link(data_root):
    link = read_json(Path(data_root) / LINK, None)
    if isinstance(link, dict) and link.get("pid") == os.getpid():
        (Path(data_root) / LINK).unlink(missing_ok=True)


def ask_console(data_root, body, timeout=None):
    """Hand the open console a request and wait for the end of it. None when there is none that can be reached;
    OSError when it went away in the middle, OtherConsole when it is there for another settings folder."""
    ours(data_root)
    link = read_json(Path(data_root) / LINK, None)
    if not isinstance(link, dict) or type(link.get("port")) is not int or not isinstance(link.get("token"), str):
        return None

    def post(value, seconds):
        connection = http.client.HTTPConnection("127.0.0.1", link["port"], timeout=seconds)
        try:
            connection.request("POST", "/api/cli", json.dumps(value).encode("utf-8"),
                               {"X-Console-Token": link["token"], "Content-Type": "application/json"})
            reply = connection.getresponse()
            return json.loads(reply.read().decode("utf-8")) if reply.status == 200 else None
        except (http.client.HTTPException, ValueError):
            raise ConnectionError("the console broke off") from None
        finally:
            connection.close()

    try:
        hello = post({"command": "hello"}, 5)
    except OSError:
        return None  # closed without tidying up, or another program has that port now
    if not isinstance(hello, dict) or hello.get("pid") != link.get("pid"):
        return None
    if not same_path(hello.get("dataDir"), Path(data_root).resolve()):
        raise OtherConsole(f"当前运行的中控台使用设置目录 {hello.get('dataDir')}，而非 {data_root}。操作未提交。请退出该中控台或删除 {Path(data_root) / LINK} 后重试")
    return hello if body.get("command") == "hello" else post(body, timeout)


if __name__ == "__main__":
    if sys.argv[1:] != ["publish"]:
        raise SystemExit("python panel_location.py publish")
    raise SystemExit(0 if publish() else 1)
