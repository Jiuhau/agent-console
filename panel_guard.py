"""Keeps a trial run away from the real thing. Does nothing unless one of these is set, as the tests do for themselves
and for every program they start (tests/isolation.py):

    AGENT_CONSOLE_FIXED_ROOT   a folder that stands in for every place the console otherwise finds by itself: %LOCALAPPDATA%
                               (location.json, the usual settings and program folders), the Start menu and Startup folders
    AGENT_CONSOLE_PROTECTED    folders, separated by |, in which nothing may be written, renamed or deleted

The second is watched for the whole Python process, whoever does the writing. install.ps1 and uninstall.ps1 look at both too.

A trial run must not get hold of something real that is running either, and act on it: an open console, a plugin's program.
Whoever does that asks `ours` first, and what Windows starts by itself is looked for under other names (panel_startup.py).
"""
import os
from pathlib import Path
import sys
import tempfile

FIXED_ROOT = "AGENT_CONSOLE_FIXED_ROOT"
PROTECTED = "AGENT_CONSOLE_PROTECTED"

# Audit events that change something, and which of their arguments are paths.
CHANGES = {"os.remove": (0,), "os.rename": (0, 1), "os.rmdir": (0,), "os.mkdir": (0,), "os.truncate": (0,), "os.chmod": (0,), "os.link": (1,),
           "os.symlink": (1,), "os.utime": (0,), "shutil.rmtree": (0,), "shutil.move": (0, 1), "shutil.copyfile": (1,), "_winapi.CreateJunction": (1,)}
WRITING = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


class ProtectedPlace(RuntimeError):
    """A trial run was about to change something real. Not an OSError: nothing that shrugs off a full disk may swallow it."""


def _plain(path):
    return os.path.normcase(os.path.abspath(os.fsdecode(path)).removeprefix("\\\\?\\"))


def check(path):
    """Raise when `path` is, or lies in, a protected place, also when it only gets there through a link."""
    places = [_plain(place) for place in os.environ.get(PROTECTED, "").split("|") if place]
    if not places or isinstance(path, int) or path is None:
        return
    for spelled in {_plain(path), _plain(os.path.realpath(path))}:
        for place in places:
            if spelled == place or spelled.startswith(place.rstrip("\\") + "\\"):
                raise ProtectedPlace(f"测试或试跑要写真实位置，已拦下：{path}")


def ours(path):
    """Raise when this is a trial run and `path`, the folder of what is about to be acted on, is not part of it: neither in the
    folder that stands in for the fixed places nor in the one for temporary files. Outside a trial run everything is."""
    check(path)
    root = os.environ.get(FIXED_ROOT)
    if root:
        real = _plain(os.path.realpath(path)) + "\\"
        if not any(real.startswith(_plain(os.path.realpath(place)).rstrip("\\") + "\\") for place in (root, tempfile.gettempdir())):
            raise ProtectedPlace(f"测试或试跑要动不属于它的东西，已拦下：{path}")


def _watch(event, args):
    if event == "open":
        path, mode, flags = args
        if isinstance(mode, str) and set(mode) & set("wax+") or isinstance(flags, int) and flags & WRITING:
            check(path)
    elif event in CHANGES:
        for index in CHANGES[event]:
            check(args[index])


if os.environ.get(PROTECTED):
    sys.addaudithook(_watch)


def local_app_data():
    """Where per-user programs keep things, or None when nothing says so. What is written goes there or nowhere: a guess
    is good enough only for reading."""
    given = os.environ.get(FIXED_ROOT) or os.environ.get("LOCALAPPDATA")
    return Path(given) if given else None
