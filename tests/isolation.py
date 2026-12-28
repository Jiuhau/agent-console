"""Every test file imports this first. It turns all the places the console finds by itself to a temporary folder, and puts the
real ones out of bounds: this process and every program of ours it starts fail instead of writing there (panel_guard.py).

A program that knows nothing of the guard (a plugin made up for a test, a script given with -c) is not watched. So the
environment it inherits names no real place either: home and settings folders are temporary ones, and what a console or an AI
client around the tests put there is gone. Should the real places not be found out, nothing runs at all."""
import atexit
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [path for path in (str(ROOT), str(ROOT / "tests")) if path not in sys.path]


def known_folder(ident):
    """Asked of Windows, not of the environment: that is what tests change."""
    found = ctypes.c_wchar_p()
    ask = ctypes.windll.shell32.SHGetKnownFolderPath
    ask.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
    if ask(UUID(ident).bytes_le, 0, None, ctypes.byref(found)):
        raise OSError(f"no known folder {ident}")
    return Path(found.value)


# Asked before the environment is changed below: Windows looks at it for some of them.
LOCAL, HOME = known_folder("F1B32785-6FBA-4FCF-9D55-7B8E7F157091"), known_folder("5E6C858F-0E22-4760-9AFE-EA3317B67173")
MENU, STARTUP = known_folder("A77F5D77-2E2B-44C3-A6A2-ABA601054A51"), known_folder("B97D20BB-F46A-4C97-BA10-5E3608430854")


def account_folders(registry):
    """Where the AI clients keep their sign-ins: the usual places, and what the registry of accounts and the environment name."""
    places = [HOME / name for name in (".claude", ".claude.json", ".codex", ".gemini", ".kimi-code")]
    places += [Path(os.environ[name]) for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME") if os.environ.get(name)]
    if registry.is_file():
        for account in json.loads(registry.read_text(encoding="utf-8-sig"))["accounts"]:
            if account.get("home"):
                places.append(Path(os.path.expandvars(account["home"].replace("~", str(HOME), 1) if account["home"].startswith("~") else account["home"])))
    if wrong := [str(place) for place in places if not place.is_absolute()]:
        raise RuntimeError(f"账号目录不是完整路径：{wrong}")
    return places


def installed_folders(folders):
    """The program folder and the settings folder of the copy each shortcut in `folders` opens."""
    links = [str(folder / "Agent 中控台.lnk") for folder in folders if (folder / "Agent 中控台.lnk").is_file()]
    if not links:
        return []
    places = []
    # The copy in use may be anywhere; its shortcut knows where, and local.json there knows its settings folder.
    script = ("$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.Encoding]::UTF8;$s=New-Object -ComObject WScript.Shell;"
              "$env:LINKS -split '\\|'|%{$s.CreateShortcut($_).WorkingDirectory}")
    done = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
                          env={**os.environ, "LINKS": "|".join(links)})
    found = [line.strip() for line in done.stdout.decode("utf-8", "replace").splitlines()]
    if done.returncode or len(found) != len(links) or not all(found):
        raise RuntimeError(f"读不出快捷方式指向哪里，不知道该护住哪份中控台，测试不跑：{links} {done.stderr.decode('mbcs', 'replace')}")
    for folder in sorted({*found}):
        places.append(Path(folder))
        if places[-1].is_dir():  # else a shortcut left over from one that is gone
            places.append(Path(os.path.expandvars(json.loads((places[-1] / "local.json").read_text(encoding="utf-8-sig"))["dataDir"])))
    return places


def real_places():
    return [LOCAL / "AgentConsole", LOCAL / "Programs/AgentConsole", HOME / ".agents", MENU, STARTUP,
            *installed_folders((MENU, STARTUP)), *account_folders(Path(os.environ.get("AGENTS_REGISTRY_FILE") or HOME / ".agents/agents-registry.json"))]


if "AGENT_CONSOLE_PROTECTED" not in os.environ:
    os.environ["AGENT_CONSOLE_PROTECTED"] = "|".join(map(str, real_places()))
os.environ["AGENT_CONSOLE_FIXED_ROOT"] = tempfile.mkdtemp(prefix="console-test-")
atexit.register(shutil.rmtree, os.environ["AGENT_CONSOLE_FIXED_ROOT"], ignore_errors=True)
STAND_IN = Path(tempfile.mkdtemp(prefix="console-test-home-"))
atexit.register(shutil.rmtree, STAND_IN, ignore_errors=True)
for name in list(os.environ):
    if name.upper().startswith(("AGENT_", "AGENTS_", "CLAUDE", "CODEX", "HERDR", "KIMI", "GEMINI", "AGY")) and name not in ("AGENT_CONSOLE_PROTECTED", "AGENT_CONSOLE_FIXED_ROOT"):
        del os.environ[name]
for name, folder in {"USERPROFILE": "", "HOME": "", "APPDATA": "AppData/Roaming", "LOCALAPPDATA": "AppData/Local"}.items():
    (STAND_IN / folder).mkdir(parents=True, exist_ok=True)
    os.environ[name] = str(STAND_IN / folder)

import panel_guard  # noqa: E402,F401  from here on nothing real is written


# The tests run while somebody works at this computer: no console window of a program they start pops up in front.
def _without_window(self, *args, _start=subprocess.Popen.__init__, **options):
    options["creationflags"] = options.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
    _start(self, *args, **options)


subprocess.Popen.__init__ = _without_window


def stay_behind(root):
    """The same for a window of Tk: it can be shown, minimized and restored, but is see-through and never the active one."""
    user = ctypes.WinDLL("user32")
    user.GetParent.argtypes, user.GetParent.restype = [wintypes.HWND], wintypes.HWND
    user.GetWindowLongPtrW.argtypes, user.GetWindowLongPtrW.restype = [wintypes.HWND, ctypes.c_int], ctypes.c_ssize_t
    user.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    root.attributes("-alpha", 0)
    root.update_idletasks()
    window = user.GetParent(root.winfo_id()) or root.winfo_id()
    user.SetWindowLongPtrW(window, -20, user.GetWindowLongPtrW(window, -20) | 0x08000000)  # GWL_EXSTYLE, WS_EX_NOACTIVATE
    root.focus_force = root.lift = lambda *_: None
