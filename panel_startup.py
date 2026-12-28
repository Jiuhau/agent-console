"""What Windows starts by itself: the user's Run entries and scheduled tasks. Only read here, never changed.

A trial run (panel_guard.py) looks under names of its own, made from the folder that stands in for the fixed places.
"""
import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import re
import subprocess
import winreg

from panel_guard import FIXED_ROOT

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _trial():
    root = os.environ.get(FIXED_ROOT)
    return "AgentConsoleTrial-" + hashlib.sha256(os.path.normcase(os.path.abspath(root)).encode()).hexdigest()[:16] if root else ""


def run_key():
    return f"Software\\{_trial()}\\Run" if _trial() else RUN_KEY


def task_name(name):
    return f"{_trial()}-{name}" if _trial() else name


def run_entries():
    """{name: command line} of what starts when this user signs in."""
    found = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key()) as key:
            for index in range(winreg.QueryInfoKey(key)[1]):
                name, value, _ = winreg.EnumValue(key, index)
                if isinstance(value, str):
                    found[name] = value
    except OSError:
        pass
    return found


def task_entries(names):
    """{name: command line} of those of the named scheduled tasks that exist."""
    found = {}
    for name in names:
        done = subprocess.run(["schtasks", "/query", "/tn", task_name(name), "/xml"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if done.returncode:
            continue
        text = done.stdout.decode("mbcs", "replace")
        part = lambda tag: (re.search(rf"<{tag}>(.*?)</{tag}>", text, re.S) or [None, ""])[1]
        plain = lambda value: value.replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").replace("&apos;", "'").replace("&amp;", "&").strip()
        found[name] = f'"{plain(part("Command")).strip(chr(34))}" {plain(part("Arguments"))}'.strip()
    return found


def arguments(command):
    split = ctypes.windll.shell32.CommandLineToArgvW
    split.argtypes, split.restype = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)], ctypes.POINTER(wintypes.LPWSTR)
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    count = ctypes.c_int()
    values = split(command, ctypes.byref(count)) if command.strip() else None
    if not values:
        return []
    try:
        return [values[index] for index in range(count.value)]
    finally:
        free(values)


def files_in(command):
    """The files a command line names: its program, and a script given to it."""
    command = os.path.expandvars(command)
    bare = re.match(r"(?i)[a-z]:[\\/].*?\.exe(?=\s|$)", command)  # a program written without quotes, spaces and all
    parts = [bare.group(), *arguments("x " + command[bare.end():])[1:]] if bare else arguments(command)
    return [Path(part) for part in parts if re.match(r"(?i)[a-z]:[\\/]", part) and Path(part).suffix]


def leads_somewhere(command):
    """Everything it needs is still there."""
    files = files_in(command)
    return bool(files) and all(path.is_file() for path in files)


def listed(entries):
    """[(entry of the source list, "run" or "task", name, command)] of what the list says its managers may have set
    to start by themselves and is really there. `entries` are Installer.sources() values."""
    runs = run_entries()
    tasks = task_entries({s["task"] for e in entries for s in e["startup"] if "task" in s})
    return [(entry, kind, name, (runs if kind == "run" else tasks)[name])
            for entry in entries for item in entry["startup"] for kind, name in item.items()
            if name in (runs if kind == "run" else tasks)]


def how_to_remove(kind, name):
    if kind == "run":
        return f'reg delete "HKCU\\{run_key()}" /v "{name}" /f'
    return f'schtasks /delete /tn "{task_name(name)}" /f'
