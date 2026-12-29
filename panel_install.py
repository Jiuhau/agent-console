"""Install, update and remove external plugins from a list of install sources.

Everything happens inside the first external plugin folder:
    <folder>/<id>/        the installed plugin
    <folder>/.install/    downloads, journal, records, previous versions, kept user data, command logs

The journal is written before every step that changes something. A step that fails and a console that was
closed half way are put right by the same code (`_recover`), so an install or update is either complete or
as if it never happened. A removal that already started deleting is finished instead.
"""

from contextlib import suppress
import ctypes
from ctypes import wintypes
import hashlib
import http.client
import json
import math
import msvcrt
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import threading
import time
from urllib.parse import unquote, urlsplit
import urllib.error
import urllib.request
import zipfile

from panel_data import read_json, write_json
from panel_launch import WORK, launch, log_path
from panel_location import command_text
from panel_plugins import MANIFEST, MANIFEST_LIMIT, RESERVED_PAGES, PluginError, Registry, command_line, parse_manifest, request, safe_icon, tidy, token_path, token_to_hide

ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
SHA_RE = re.compile(r"[0-9a-f]{64}")
DOWNLOAD_LIMIT = 300 * 1024 * 1024
UNPACKED_LIMIT = 1024 * 1024 * 1024
FILE_LIMIT = 20000
SOURCE_LIMIT = 200
CHUNK = 64 * 1024
FIELDS = {"id": 40, "name": 40, "version": 40, "url": 1000, "sha256": 64, "description": 300}
ACTIONS = {"install": "安装", "update": "更新", "uninstall": "卸载"}
# Device names and characters Windows treats specially; an archive must not contain them.
RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)\s*(\..*)?")
FORBIDDEN = set('<>:"\\|?*')
# Phases in which the plugin folder holds something that has not been accepted yet.
HELD_PHASES = frozenset({"placing", "swapping", "command", "check", "removing"})
# How a line begins that an install, update or uninstall command prints for the user: what to do next, what it left behind.
FOR_THE_USER = ("下一步：", "还留着：")
OUTPUT_LINES = 20  # of what a command printed that did not work
LINE_LIMIT = 300
# What does not belong to the program in its log (the lines panel_launch.py writes), and what only a terminal understands.
OUR_LINE = re.compile(r"(==|--) \d{4}-\d\d-\d\d \d\d:\d\d:\d\d ")
FOR_TERMINALS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x08\x0b-\x1f\x7f]")


# How long to go on when Windows says no: who has a file open for a moment is a virus scanner, a page that is reading it,
# or a program that is just being ended.
PATIENCE = 3


def patiently(act, *args, seconds=None):
    until = time.monotonic() + (PATIENCE if seconds is None else seconds)
    while True:
        try:
            return act(*args)
        except OSError as err:
            # 145: a folder still holds a file that goes as soon as the last program lets go of it
            if not (isinstance(err, PermissionError) or getattr(err, "winerror", None) == 145) or time.monotonic() >= until:
                raise
            time.sleep(0.1)


def in_words(err):
    """Why it broke off, for people."""
    if isinstance(err, OSError):
        return f"{err.strerror or '文件读写失败'}（{err.filename or type(err).__name__}）"
    return str(err) if isinstance(err, ValueError) else f"发生意外错误（{type(err).__name__}）"


class InstallError(ValueError):
    """Why an install action did not happen, written for people."""


class CommandFailed(InstallError):
    """One of the plugin's own programs did not work. `output`: what it printed, line by line."""

    def __init__(self, text, output):
        super().__init__(text)
        self.output = output


class AlreadyThere(InstallError):
    """The chosen package is what is installed."""


# ---------- where a package comes from ----------
def location(url, base=None):
    """('https', url) or ('file', path). Nothing else is ever fetched."""
    bad = InstallError("下载地址仅支持 HTTPS 网址或本机文件")
    if not isinstance(url, str) or not url.strip() or any(ord(c) < 32 for c in url):
        raise bad
    if re.match(r"(?i)[a-z]:[\\/]", url):
        path = Path(url)
    else:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme == "https":
            if not parts.hostname or "@" in parts.netloc or "\\" in url or " " in url:
                raise bad
            return "https", url
        if scheme == "file":
            if parts.netloc.lower() not in ("", "localhost"):
                raise bad
            text = unquote(parts.path)
            path = Path(text[1:] if re.match(r"/[A-Za-z]:", text) else text)
        elif scheme or url.startswith(("\\\\", "//")):
            raise bad
        elif base is None:
            raise InstallError("本机文件需填写完整路径，例如 D:\\安装包\\x.zip")
        else:
            path = Path(base) / url
    if str(path).startswith(("\\\\", "//")) or not path.is_absolute():
        raise bad  # a share on another computer is not a local file
    return "file", path


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme.lower() != "https":
            raise InstallError("下载地址跳转至非 HTTPS 地址，已中止")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(kind, where, target, sha256, *, context=None, proxies=None, limit=DOWNLOAD_LIMIT):
    """Copy a package to `target` and check it is whole and is the one the list names."""
    digest, total, expected = hashlib.sha256(), 0, None
    cut = InstallError("下载中断，未做任何更改")
    try:
        if kind == "file":
            try:
                source = where.open("rb")
            except OSError:
                raise InstallError(f"无法读取安装包 {where}") from None
            expected = where.stat().st_size
        else:
            handlers = [_HttpsOnly()]
            if context is not None:
                handlers.append(urllib.request.HTTPSHandler(context=context))
            if proxies is not None:
                handlers.append(urllib.request.ProxyHandler(proxies))
            opener = urllib.request.build_opener(*handlers)
            try:
                source = opener.open(urllib.request.Request(where, headers={"User-Agent": "agent-console"}), timeout=60)
            except urllib.error.HTTPError as err:
                raise InstallError(f"下载地址返回 HTTP {err.code}") from None
            except OSError:
                raise InstallError("无法连接下载地址，未做任何更改") from None
            if urlsplit(source.url).scheme.lower() != "https":
                source.close()
                raise InstallError("下载地址跳转至非 HTTPS 地址，已中止")
            length = source.headers.get("Content-Length", "")
            expected = int(length) if length.isdigit() else None
        with source, target.open("wb") as out:
            while chunk := source.read(CHUNK):
                total += len(chunk)
                if total > limit:
                    raise InstallError("安装包超过 300 MB")
                digest.update(chunk)
                out.write(chunk)
    except (OSError, http.client.HTTPException):
        raise cut from None
    if expected is not None and total != expected:
        raise cut
    if digest.hexdigest() != sha256:
        raise InstallError("SHA-256 校验不匹配，已中止，未更改插件")


# ---------- unpacking ----------
def _entry_parts(info):
    """The path of one archive entry as safe parts, or InstallError."""
    name = info.filename[:-1] if info.filename.endswith("/") else info.filename
    parts = name.split("/")
    for part in parts:
        if (part in ("", ".", "..") or part[-1] in ". " or RESERVED.fullmatch(part)
                or any(c in FORBIDDEN or ord(c) < 32 for c in part)):
            raise InstallError(f"安装包里有不安全的路径：{info.filename!r}")
    if stat.S_ISLNK(info.external_attr >> 16):
        raise InstallError(f"安装包里有链接：{info.filename!r}")
    return parts


def unpack(archive, dest):
    """Extract a zip into the empty folder `dest`; returns the folder that holds plugin.json."""
    try:
        with zipfile.ZipFile(archive) as package:
            infos = package.infolist()
            if len(infos) > FILE_LIMIT:
                raise InstallError("安装包超过 2 万个文件")
            entries = [(info, _entry_parts(info)) for info in infos]  # all checked before anything is written
            seen = [("/".join(parts).casefold(), info.is_dir()) for info, parts in entries]
            files = [name for name, is_dir in seen if not is_dir]
            if len(files) != len(set(files)):
                raise InstallError("安装包包含重名文件")
            dest.mkdir(parents=True)
            root = dest.resolve()
            total = 0
            for info, parts in entries:
                target = root.joinpath(*parts)
                if not target.resolve().is_relative_to(root):
                    raise InstallError(f"安装包里有不安全的路径：{info.filename!r}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with package.open(info) as source, target.open("xb") as out:
                    while chunk := source.read(CHUNK):
                        total += len(chunk)
                        if total > UNPACKED_LIMIT:
                            raise InstallError("解压后超过 1 GB")
                        out.write(chunk)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, EOFError):
        raise InstallError("无法打开安装包（需为未加密的 zip 文件）") from None
    except OSError as err:
        raise InstallError(f"解压失败：{err.strerror or '无法写入文件'}") from None
    if (root / MANIFEST).is_file():
        return root
    inner = [p for p in root.iterdir()]
    if len(inner) == 1 and inner[0].is_dir() and (inner[0] / MANIFEST).is_file():
        return inner[0]
    raise InstallError(f"安装包缺少 {MANIFEST}")


def read_package(path):
    """(id, name, version) as the plugin.json in the package gives them. Everything else is checked once it is unpacked."""
    try:
        with zipfile.ZipFile(path) as package:
            names = package.namelist()
            tops = {name.split("/")[0] for name in names}
            inner = f"{next(iter(tops))}/{MANIFEST}" if len(tops) == 1 else ""
            name = MANIFEST if MANIFEST in names else inner if inner in names else ""
            if not name:
                raise InstallError(f"{Path(path).name} 不是有效的插件安装包（缺少 {MANIFEST}）")
            with package.open(name) as source:
                raw = source.read(MANIFEST_LIMIT + 1)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, EOFError):
        raise InstallError("无法打开安装包（需为未加密的 zip 文件）") from None
    except OSError as err:
        raise InstallError(f"无法读取安装包 {path}（{err.strerror or '文件不存在'}）") from None
    try:
        data = json.loads(raw.decode("utf-8-sig")) if len(raw) <= MANIFEST_LIMIT else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise InstallError(f"无法解析安装包中的 {MANIFEST}")
    ident, name, version = (data.get(key) for key in ("id", "name", "version"))
    if not (isinstance(ident, str) and ID_RE.fullmatch(ident) and all(isinstance(v, str) and 0 < len(v.strip()) <= 40 for v in (name, version))):
        raise InstallError(f"{MANIFEST} 缺少 id、name 或 version，或格式有误")
    return ident, name, version


# ---------- files of an installed plugin ----------
def _is_link(path):
    return os.path.islink(path) or os.path.isjunction(path)


def walk(root):
    """(relative path, path, is_link) for every file under root. Links are reported, never followed."""
    stack = [Path(root)]
    while stack:
        with os.scandir(stack.pop()) as entries:
            for entry in entries:
                path = Path(entry.path)
                if _is_link(path):
                    yield path.relative_to(root).as_posix(), path, True
                elif entry.is_dir(follow_symlinks=False):
                    if entry.name != "__pycache__":
                        stack.append(path)
                else:
                    yield path.relative_to(root).as_posix(), path, False


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot(root, skip=()):
    skip = set(skip)
    return {rel: file_hash(path) for rel, path, link in walk(root) if not link and rel not in skip}


def declared(rel, user_data):
    return any(rel == name or rel.startswith(name + "/") for name in user_data)


def user_files(root, files, user_data, *, changed=False):
    """What in `root` is the user's: declared user data, links, and whatever was not put there by an install. A file that
    was, and is another one now, belongs to the program all the same; `changed` asks for those as well."""
    return sorted(rel for rel, path, link in walk(root)
                  if declared(rel, user_data) or link or rel not in files or changed and files[rel] != file_hash(path))


def fitting(source, root, names, user_data):
    """Which of these files of the user go into the new version unpacked in `root`: a file the package brings itself is
    the package's, or a spoiled one would come back for ever and no longer be in the records."""
    shipped = {rel for rel, _, _ in walk(root)}
    return [rel for rel in names if rel not in shipped or declared(rel, user_data) or _is_link(source / rel)]


def copy_files(source, dest, names):
    for rel in names:
        origin, target = source / PurePosixPath(rel), dest / PurePosixPath(rel)
        if not os.path.lexists(origin):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.path.isjunction(origin):
            # Where the user pointed a folder somewhere else, that wins over what a package ships there.
            if not _is_link(target):
                if target.is_dir():
                    remove_tree(target)
                elif target.exists():
                    target.unlink()
                import _winapi
                _winapi.CreateJunction(os.readlink(origin).removeprefix("\\\\?\\"), str(target))
            continue
        if _is_link(target) or target.is_dir():
            continue
        if target.exists():
            os.chmod(target, stat.S_IWRITE)  # an earlier copy of a read-only file is read-only too
        shutil.copy2(origin, target, follow_symlinks=False)


def copy_all(source, dest):
    copy_files(source, dest, [rel for rel, _, _ in walk(source)])


def remove_tree(path, seconds=None):
    """Delete a folder of ours. A link is removed itself, never what it points to."""
    if not os.path.lexists(path):
        return
    if _is_link(path):
        os.rmdir(path) if os.path.isdir(path) else os.unlink(path)
        return

    def writable(function, target, _error):
        os.chmod(target, stat.S_IWRITE)
        function(target)

    patiently(lambda: shutil.rmtree(path, onexc=writable) if os.path.lexists(path) else None, seconds=seconds)


def vacant(folder):
    """There is not a single file in it."""
    return not _is_link(folder) and os.path.isdir(folder) and next(walk(folder), None) is None


def move(source, target):
    """Rename a folder, waiting a little for whatever still has it open."""
    target.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(20):
        try:
            os.rename(source, target)
            return
        except PermissionError:
            if attempt == 19:
                raise InstallError("文件被占用（请关闭相关程序或目录窗口后重试）") from None
            time.sleep(0.25)


def newer(offered, installed):
    numbers = lambda text: [int(n) for n in re.findall(r"\d+", text)]
    return offered != installed and numbers(offered) >= numbers(installed)


def summarize(names):
    """'data/（3 个文件）、config.json' from a list of relative paths."""
    groups = {}
    for name in names:
        top, _, rest = name.partition("/")
        groups[top + ("/" if rest else "")] = groups.get(top + ("/" if rest else ""), 0) + 1
    return [f"{top}（{count} 个文件）" if top.endswith("/") else top for top, count in sorted(groups.items())]


def log_size(plugin):
    with suppress(OSError):
        return log_path(plugin).stat().st_size
    return 0


def printed(plugin, start, tokens):
    """The lines its program wrote to its log since that was `start` bytes long (the end of them, if it is a lot), without
    the plugin's token: they are for the page."""
    try:
        with log_path(plugin).open("rb") as log:
            log.seek(max(start, log.seek(0, os.SEEK_END) - 1024 * 1024))
            raw = log.read()
    except OSError:
        return []
    for token in filter(None, tokens):
        raw = raw.replace(token.encode("ascii"), b"***")
    lines = []
    for line in raw.splitlines():
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError:
            text = line.decode("mbcs", "replace")  # what a program prints that was not told which encoding to use
        text = FOR_TERMINALS.sub("", text).rstrip()
        if text and not OUR_LINE.match(text):
            lines.append(text[:LINE_LIMIT])
    return lines


def process_started(pid):
    """When the running process `pid` began, or None. Tells a process apart from a later one with the same number."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code, times = wintypes.DWORD(), [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return None
        if not kernel.GetProcessTimes(handle, *map(ctypes.byref, times)):
            return None
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def kill_tree(pid):
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)


class Installer:
    def __init__(self, registry, *, default_sources, user_sources, on_change=None, context=None, proxies=None,
                 health_seconds=30, command_seconds=600, say_seconds=15):
        self.registry = registry
        self.default_sources, self.user_sources = Path(default_sources), Path(user_sources)
        self.on_change = on_change or (lambda: None)
        self.context, self.proxies = context, proxies  # only tests set these
        self.health_seconds, self.command_seconds = health_seconds, command_seconds
        self.tell, self.say_seconds = lambda text: None, say_seconds  # for who watches it in a window: each step, and that it still waits
        self.busy, self.last, self._seq = None, None, 0
        self._lock = threading.Lock()
        self._lock_file = None
        self._started = {}
        self._doing = None  # the journal being worked on, so a running command can be written into it
        self._said = []  # what its commands told the user
        self.thread = None

    # ---------- places ----------
    @property
    def folder(self):
        return self.registry.dirs[0] if self.registry.dirs else None

    @property
    def work(self):
        return self.folder / WORK

    def _journal(self):
        """What is under way or was left half done. None: nothing. {}: something, but it cannot be read."""
        if not self.folder:
            return None
        try:
            value = json.loads(patiently((self.work / "journal.json").read_text, "utf-8-sig", seconds=1))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def _note(self, journal, **changes):
        """On disk first: what is only remembered here has not happened for whoever puts it right."""
        patiently(write_json, self.work / "journal.json", {**journal, **changes})
        journal.update(changes)

    def _strike(self):
        patiently((self.work / "journal.json").unlink, True)

    def _records(self):
        """What was installed from here. Not being able to read it is not the same as nothing: then InstallError."""
        if not self.folder:
            return {}
        file = self.work / "installed.json"
        try:
            plugins = json.loads(patiently(file.read_text, "utf-8-sig", seconds=1))["plugins"]
        except FileNotFoundError:
            return {}
        except OSError as err:
            raise InstallError(f"无法读取安装记录：{in_words(err)}。可能被其他程序占用，请稍后重试。") from None
        except (ValueError, KeyError, TypeError):
            plugins = None
        if not isinstance(plugins, dict):
            raise InstallError(f"安装记录 {file} 已损坏，暂不操作。重命名该文件后重试，原有插件将按手动安装处理。")
        return plugins

    def _record(self, ident, record):
        records = self._records()
        records.pop(ident, None) if record is None else records.update({ident: record})
        patiently(write_json, self.work / "installed.json", {"plugins": records})

    def held(self):
        """Folders the registry must not load yet."""
        journal = self._journal()
        if journal == {} and not self.busy:  # which one it was is not known, but its old version is still set aside
            return frozenset(self.folder / name for name in self._set_aside("backup"))
        if not journal or journal.get("phase") not in HELD_PHASES:
            return frozenset()
        return frozenset({self._target(journal)})

    def _target(self, journal):
        """The folder an action works on. Only a plugin that somebody else put there may be under another name."""
        return Path(journal["folder"]) if isinstance(journal.get("folder"), str) else self.folder / journal["id"]

    # ---------- the list of sources ----------
    def _source_file(self, path):
        value = read_json(path, None)
        if value is None:
            return [], [f"无法读取来源清单 {path.name}"] if path.exists() else []
        items = value.get("items") if isinstance(value, dict) else None
        if not isinstance(items, list):
            return [], [f"安装来源清单 {path.name} 要写成 {{\"items\": [...]}}"]
        return items[:SOURCE_LIMIT], []

    @staticmethod
    def _manager(raw):
        """What an entry says about the plugin before it is here: its pages, its step on the「开始使用」page, signs that
        its program is already on this computer, a home page, how to install."""
        def text(value, limit):
            return isinstance(value, str) and 0 < len(value.strip()) <= limit

        def texts(value, limit, count):
            return isinstance(value, list) and len(value) <= count and all(text(v, limit) for v in value)

        def only(value, required, optional=()):
            return isinstance(value, dict) and set(required) <= set(value) <= {*required, *optional}

        homepage, guide, pages, setup, traces, startup = (raw.get("homepage", ""), raw.get("guide"), raw.get("pages", []), raw.get("setup"),
                                                          raw.get("traces", []), raw.get("startup", []))
        if not isinstance(homepage, str) or len(homepage) > 300 or homepage and location(homepage)[0] != "https":
            raise InstallError("homepage 只能是 https 网址")
        if guide is not None:
            bad = InstallError("guide 要写成 {needs: [文字], steps: [{text, commands}]}")
            if not only(guide, ["steps"], ["needs"]):
                raise bad
            needs, steps = guide.get("needs", []), guide["steps"]
            if not texts(needs, 200, 20) or not isinstance(steps, list) or not 0 < len(steps) <= 20:
                raise bad
            for step in steps:
                if not only(step, ["text"], ["commands"]) or not text(step["text"], 300) or not texts(step.get("commands", []), 500, 20):
                    raise bad
            guide = {"needs": needs, "steps": [{"text": s["text"], "commands": s.get("commands", [])} for s in steps]}
        if not isinstance(pages, list) or len(pages) > 10 or not all(
                only(p, ["id", "title", "icon", "order", "missing"]) and isinstance(p["id"], str) and ID_RE.fullmatch(p["id"])
                and p["id"] not in RESERVED_PAGES and text(p["title"], 20) and safe_icon(p["icon"]) and type(p["order"]) is int
                and text(p["missing"], 200) for p in pages) or len({p["id"] for p in pages}) != len(pages):
            raise InstallError("pages 要写成 [{id, title, icon, order, missing}]")
        if setup is not None:
            sign_in = setup.get("signIn") if isinstance(setup, dict) else None
            if (not only(setup, ["order", "text"], ["optional", "signIn"]) or type(setup["order"]) is not int or not text(setup["text"], 100)
                    or not isinstance(setup.get("optional", False), bool) or sign_in is not None
                    and not (only(sign_in, ["title", "text"]) and text(sign_in["title"], 40) and text(sign_in["text"], 100))):
                raise InstallError("setup 要写成 {order, text, optional, signIn: {title, text}}")
        if not isinstance(traces, list) or len(traces) > 10 or not all(
                only(t, ["file"], ["key"]) and text(t["file"], 300) and text(t.get("key", "x"), 40)
                or only(t, ["run"]) and text(t["run"], 100) for t in traces):
            raise InstallError("traces 要写成 [{file, key}] 或 [{run}]")
        if not isinstance(startup, list) or len(startup) > 10 or not all(
                (only(s, ["run"]) or only(s, ["task"])) and text(*s.values(), 200) for s in startup):
            raise InstallError("startup 要写成 [{run}] 或 [{task}]")
        return {"homepage": homepage, "guide": guide, "pages": pages, "setup": setup, "traces": traces, "startup": startup}

    @staticmethod
    def _planned(raw):
        """A manager whose package is not published yet: a name and what it brings, nothing to download."""
        ident, name, text = (raw.get(key) for key in ("id", "name", "description"))
        if not (isinstance(ident, str) and ID_RE.fullmatch(ident) and isinstance(name, str) and 0 < len(name) <= 40
                and isinstance(text, str) and len(text) <= 300 and raw["pages"]):
            raise InstallError("待发布的管家要写 id、name、description、pages")
        return {"id": ident, "name": name, "description": text, **Installer._manager(raw), "planned": True}

    @staticmethod
    def _source(raw, base):
        """One entry, checked; `base` is where relative file paths start, None if they are not allowed."""
        if not isinstance(raw, dict):
            raise InstallError("来源要写成一个对象")
        if base is not None and not raw.get("url") and isinstance(raw.get("pages"), list):
            return Installer._planned(raw)
        item = {}
        for key, limit in FIELDS.items():
            value = raw.get(key, "")
            if not isinstance(value, str) or len(value.strip()) > limit or not value.strip() and key != "description":
                raise InstallError(f"来源的 {key} 没填或太长")
            item[key] = value.strip()
        item["sha256"] = item["sha256"].lower()
        if not ID_RE.fullmatch(item["id"]):
            raise InstallError("标识只能用小写字母、数字和 -")
        if not SHA_RE.fullmatch(item["sha256"]):
            raise InstallError("校验值需为 64 位十六进制 SHA-256")
        kind, where = location(item["url"], base)
        item["kind"], item["where"] = kind, str(where)
        return {**item, **Installer._manager(raw)}

    def sources(self):
        """(entries by id, what is wrong). The user's own entry wins over the one that ships."""
        items, problems = {}, []
        for path, own in ((self.default_sources, False), (self.user_sources, True)):
            raws, wrong = self._source_file(path)
            problems += wrong
            for raw in raws:
                try:
                    item = self._source(raw, path.parent)
                except InstallError as err:
                    name = raw.get("id") if isinstance(raw, dict) else ""
                    problems.append(f"{path.name} 里的「{str(name)[:40]}」没用上：{err}")
                    continue
                # An address the user added for a listed manager keeps what the list says about installing it.
                before = items.get(item["id"], {})
                kept = {key: before[key] for key in ("homepage", "guide", "pages", "setup", "traces", "startup") if before.get(key) and not item[key]}
                items[item["id"]] = {**item, **kept, "own": own}
        return items, problems

    def add_source(self, raw):
        item = self._source(raw, None)
        raws, wrong = self._source_file(self.user_sources)
        if wrong:
            raise InstallError(wrong[0] + "，先改好它")
        kept = [r for r in raws if not (isinstance(r, dict) and r.get("id") == item["id"])]
        if len(kept) >= SOURCE_LIMIT:
            raise InstallError("自定义来源上限为 200 个，请先移除一项")
        write_json(self.user_sources, {"items": [*kept, {key: item[key] for key in FIELDS}]})
        return {"ok": True}

    def remove_source(self, ident):
        raws, wrong = self._source_file(self.user_sources)
        kept = [r for r in raws if not (isinstance(r, dict) and r.get("id") == ident)]
        if wrong or len(kept) == len(raws):
            raise InstallError("只能移除自定义来源")
        write_json(self.user_sources, {"items": kept})
        return {"ok": True}

    # ---------- for the page ----------
    def _external(self, ident):
        """The manifest in our folder for this id, if it is there."""
        if not self.folder or not ID_RE.fullmatch(ident or ""):
            return None
        target = self.folder / ident
        if not (target / MANIFEST).is_file():
            return None
        plugin = parse_manifest(target)
        return plugin if plugin.id == ident else None

    def _elsewhere(self, ident):
        """An external plugin with this id that does not live where we would install it."""
        for plugin in list(self.registry.listed):
            if plugin.id == ident and plugin.folder != self.folder / ident:
                return plugin
        return None

    def listing(self):
        """For the registry: every listed manager with the pages it would bring."""
        return [{"id": ident, "name": item["name"], "pages": item["pages"]} for ident, item in self.sources()[0].items() if item["pages"]]

    def _first(self, item):
        return min((page["order"] for page in item["pages"]), default=1 << 30)

    def managers(self):
        """The listed managers: what to call them, how to install them, and their step on the「开始使用」page."""
        rows = [(self._first(item), {"id": ident, "name": item["name"], "homepage": item["homepage"], "setup": item["setup"], "traces": item["traces"],
                                     "guide": item["guide"] or {"needs": [], "steps": []}, "package": not item.get("planned")})
                for ident, item in self.sources()[0].items() if item["pages"] or item["setup"]]
        return [row for _, row in sorted(rows, key=lambda r: (r[0], r[1]["id"]))]

    def overview(self):
        if not self.folder:
            return {"available": [], "managed": {}, "problems": ["未配置外部插件目录，无法安装插件"], "busy": None,
                    "last": self.last, "unfinished": ""}
        items, problems = self.sources()
        try:
            records = self._records()
        except InstallError as err:
            records, problems = {}, [*problems, str(err)]
        managed, available = {}, []
        for plugin in list(self.registry.listed):
            ours = plugin.folder == self.folder / plugin.id
            if not ours and (plugin.id in managed or plugin.state == "invalid"):
                continue
            record = records.get(plugin.id) if ours else None
            row = {"version": record["version"] if record else plugin.version, "updateTo": "",
                   "canUninstall": bool(record or plugin.manage.get("uninstall"))}
            if record and plugin.id in items and not items[plugin.id].get("planned") and newer(items[plugin.id]["version"], record["version"]):
                row["updateTo"] = items[plugin.id]["version"]
            managed[plugin.id] = row
        for ident, item in items.items():
            here = (self.folder / ident).exists() or self._elsewhere(ident)
            if here and not item["own"]:
                continue
            fills = [page["id"] for row in list(self.registry.missing) if row["id"] == ident for page in row["pages"]]
            pages = [page["title"] for page in sorted(item["pages"], key=lambda p: p["order"])]
            if item.get("planned"):
                # A manager with no package yet is only worth listing while a page it provides has nothing to show.
                if fills:
                    available.append({**{key: item[key] for key in ("id", "name", "description")},
                                      "fills": fills, "pages": pages, "planned": True})
                continue
            available.append({**{key: item[key] for key in ("id", "name", "version", "description", "url")},
                              "own": item["own"], "installed": bool(here), "fills": [] if here else fills, "pages": pages})
        journal, unfinished = self._journal(), ""
        if journal is not None and not self.busy:
            unfinished = f"上次{ACTIONS.get(journal.get('action'), '安装')}「{journal.get('name') or journal.get('id') or '插件'}」未完成"
        # What fills an empty page comes first, in the order of those pages.
        available.sort(key=lambda a: (self._first(items[a["id"]]) if a["fills"] else 1 << 30, a["id"]))
        return {"available": available, "managed": managed, "problems": problems,
                "busy": self.busy, "last": self.last, "unfinished": unfinished}

    # ---------- say first, then do ----------
    def picked(self, path):
        """A package file the user chose, as an entry of the list would describe it."""
        path = Path(path) if isinstance(path, str) and path.strip() else None
        if not path or not path.is_absolute() or str(path).startswith(("\\\\", "//")):
            raise InstallError("请选择本机安装包并填写完整路径")
        ident, name, version = read_package(path)
        try:
            digest = file_hash(path)
        except OSError:
            raise InstallError(f"无法读取安装包 {path}") from None
        return {"id": ident, "name": name.strip(), "version": version, "url": str(path), "sha256": digest, "kind": "file", "where": str(path),
                "picked": True}

    def damaged(self, ident, record):
        """Files of an installed plugin that are gone or not as they were put there; what it calls user data aside, and
        its token, which may be another one after every start."""
        target = self.folder / ident
        plugin, wrong = parse_manifest(target), []
        token = token_path(plugin) if plugin.remote else None
        for rel, digest in record["files"].items():
            if declared(rel, plugin.user_data) or target / PurePosixPath(rel) == token:
                continue
            try:
                if file_hash(target / PurePosixPath(rel)) != digest:
                    wrong.append(rel)
            except OSError:
                wrong.append(rel)
        return wrong

    def _action_for(self, item):
        """What choosing this package means here."""
        ident = item["id"]
        record = self._records().get(ident)
        if not record or not (self.folder / ident / MANIFEST).is_file():
            return "install"
        if item["version"] == record["version"]:
            if item["sha256"] != record["sha256"]:
                raise InstallError(f"已安装版本同为 {item['version']}，但内容与当前安装包不一致，请联系发布方更换版本号。")
            if not self.damaged(ident, record):
                raise AlreadyThere(f"「{item['name']}」{item['version']} 已安装，未做更改")
        return "update"

    def _by_hand(self, ident):
        """The plugin with this id that did not come from here, wherever it is."""
        return (None if self._records().get(ident) else self._external(ident)) or self._elsewhere(ident)

    def _make_way(self, ident):
        """Refuse to install over what somebody else put there, and say what to do about it."""
        target, other = self.folder / ident, self._by_hand(ident)
        if other:
            how = (f"请先在插件管理页点击「卸载」，或运行 {command_text('plugin', 'remove', ident)}，再重新选择此包。"
                   if other.manage.get("uninstall") else "该插件未提供卸载命令，请先关闭相关程序并移走目录后重试。")
            raise InstallError(f"「{other.name}」（{ident}）已手动安装在 {other.folder}，不会覆盖。{how}")
        if (target / MANIFEST).is_file():
            raise InstallError(f"「{ident}」已安装")
        if os.path.lexists(target) and not vacant(target):
            raise InstallError(f"{target} 目录非空，不会覆盖。请移走已有内容后重试。")

    def _prepare(self, ident, action, package=None):
        """Check the action makes sense now. Returns what the confirmation is bound to."""
        if not self.folder:
            raise InstallError("未配置外部插件目录，无法安装插件")
        if action not in ACTIONS or not isinstance(ident, str) or not ID_RE.fullmatch(ident):
            raise InstallError("不支持的操作")
        record = self._records().get(ident)
        target = self.folder / ident
        item = self.sources()[0].get(ident)
        if item and item.get("planned"):
            item = None
        if package:
            if package["id"] != ident or self._action_for(package) != action:
                raise InstallError("状态已变化，请重新选择安装包")
            item = package
        if action == "install":
            if not item:
                raise InstallError("来源清单中未找到该插件")
            self._make_way(ident)
        elif action == "update":
            if not record or not (target / MANIFEST).is_file():
                raise InstallError("仅支持更新由中控台安装的插件")
            if not item or not package and not newer(item["version"], record["version"]):
                raise InstallError("没有可用的新版本")
        else:
            plugin = self._external(ident) or self._by_hand(ident)
            if not plugin or not (record or plugin.manage.get("uninstall")):
                raise InstallError("手动安装的插件未提供卸载命令。请关闭程序后移走插件目录")
            item = None
        bound = [action, ident, item and [item[k] for k in ("version", "where", "sha256")], record and [record["version"], record["sha256"]]]
        token = hashlib.sha256(json.dumps(bound, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]
        return item, record, token

    def plan_file(self, path):
        """The same for a package file the user chose."""
        item = self.picked(path)
        return {**self.plan(item["id"], self._action_for(item), item), "file": item["where"]}

    def plan(self, ident, action, package=None):
        """What will happen, in words. Nothing is downloaded or changed."""
        if self.busy:
            raise InstallError("已有安装任务正在执行，请稍后重试")
        if self.pending():
            raise InstallError("上次插件操作未完成，请先点击「恢复」")
        item, record, token = self._prepare(ident, action, package)
        target = self.folder / ident
        source = f"{item['url']}（版本 {item['version']}）" if package else ""
        commands = "仅安装可信插件。插件命令直接运行，可能修改目录外的文件，且无法保证恢复。"
        deletes, keeps, can_delete = [], [], False
        if action == "install":
            name = item["name"]
            lines = [f"安装包：{source}" if package else f"从 {item['url']} 下载 v{item['version']}，SHA-256 校验通过后才安装。",
                     f"安装目录：{target}", commands, "安装后检查插件能否运行。任一步失败都会尝试撤销安装，恢复失败时请点击「恢复」。"]
            if ident in self.registry.disabled:
                lines.append("当前为停用状态，安装后保持停用。")
            if (self.work / "kept" / ident).is_dir():
                keeps = summarize([rel for rel, _, _ in walk(self.work / "kept" / ident)])
                lines.append(f"将恢复上次卸载保留的数据。同名程序文件使用安装包版本，旧文件仍在 {self.work / 'kept' / ident}。")
        elif action == "update":
            plugin = self._external(ident) or parse_manifest(target)
            name = item["name"]
            older = item["version"] != record["version"] and not newer(item["version"], record["version"])
            step = "版本不变，修复缺失或被修改的文件" if item["version"] == record["version"] else f"版本 {record['version']} → {item['version']}"
            lines = [f"{step}{'（低于当前版本）' if older else ''}。安装包：{item['url']}" if package
                     else f"{step}，从 {item['url']} 下载，SHA-256 校验通过后才更新。",
                     f"将替换 {target} 中的程序文件，包括改过的文件。除用户数据和目录联接外，同名文件以安装包为准。当前版本将覆盖 {self.work / 'previous' / ident} 中的旧备份。", commands,
                     "更新或检查失败时将尝试恢复当前版本。恢复失败时请点击「恢复」。"]
            keeps = summarize(user_files(target, record["files"], plugin.user_data))
        else:
            plugin = self._external(ident) or self._by_hand(ident)
            name, target = plugin.name, plugin.folder
            lines = []
            if plugin.manage.get("stop"):
                lines.append("先执行插件停止命令。")
            if plugin.manage.get("uninstall"):
                lines.append("插件卸载命令可能删除或保留目录外的程序和数据。")
            if record:
                keep = user_files(target, record["files"], plugin.user_data, changed=True)
                count = sum(1 for _, _, link in walk(target) if not link) - len(keep)
                deletes = [f"{target} 中的 {max(count, 0)} 个程序文件", "上一版备份及其中的数据（无法恢复）"]
                keeps = summarize(keep)
                can_delete = True
                if keeps:
                    lines.append(f"默认将数据移至 {self.work / 'kept' / ident}。重装时恢复，同名程序文件仍留在该目录。")
            else:
                lines.append(f"手动安装的插件由卸载命令处理，{target} 中的文件可能保留或被删除。")
        return {"ok": True, "id": ident, "action": action, "title": f"{ACTIONS[action]}「{name}」", "lines": lines,
                "deletes": deletes, "keeps": keeps, "canDeleteData": can_delete, "token": token}

    # ---------- one action at a time ----------
    def _acquire(self):
        busy = InstallError("已有安装任务正在执行，请稍后重试")
        if not self._lock.acquire(blocking=False):
            raise busy
        try:
            self.work.mkdir(parents=True, exist_ok=True)
            handle = (self.work / "lock").open("a+b")
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                handle.close()
                raise busy from None
        except BaseException:
            self._lock.release()
            raise
        self._lock_file = handle

    def _release(self):
        handle, self._lock_file = self._lock_file, None
        with suppress(OSError):
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        handle.close()
        self._lock.release()

    def _finish(self, ident, action, ok, message, output=()):
        self._doing = None
        self._seq += 1
        last = self.last = {"seq": self._seq, "id": ident, "action": action, "ok": ok, "message": message, "next": self._said if ok else [],
                            "output": [] if ok else list(output)[-OUTPUT_LINES:]}
        self.busy = None
        self.registry.forget_health(ident)
        self._release()
        try:
            self.on_change()
        except Exception:
            pass  # the action itself is finished; the page reads the state again anyway
        return {key: last[key] for key in ("ok", "message", "next", "output")}

    def apply(self, ident, action, token, delete_data=False, *, wait=False, package=None):
        """Do what `plan` described. Returns at once unless `wait`; progress and result are in `overview`."""
        if not self.folder:
            raise InstallError("未配置外部插件目录，无法安装插件")
        self._acquire()
        try:
            if self.pending():
                raise InstallError("上次插件操作未完成，请先点击「恢复」")
            self.busy = {"id": ident, "name": ident, "action": action, "stage": "准备"}
            self._said = []
            self._let_starts_finish()
            item, record, expected = self._prepare(ident, action, package)
            if token != expected:
                raise InstallError("状态已变化（来源清单或已装版本不一致），请重新确认")
            name = item["name"] if item else (self._external(ident) or self._by_hand(ident)).name
            self.busy["name"] = name
        except BaseException:
            self.busy = None
            self._release()
            raise

        def work():
            journal = {"action": action, "id": ident, "name": name, "phase": "start"}
            self._doing = journal
            try:
                if action == "uninstall":
                    message = self._uninstall(journal, record, delete_data is True)
                else:
                    message = (self._install if action == "install" else self._update)(journal, item, record)
            except BaseException as err:
                reason = in_words(err)
                forward = self._only_forward(journal)
                try:
                    finished, _ = self._recover()
                    ok = forward if finished is None else finished
                    message = (f"「{name}」{ACTIONS[action]}完成（收尾异常已恢复）" if ok
                               else f"{ACTIONS[action]}失败：{reason}，已恢复原状。")
                except Exception as again:
                    ok = False
                    message = (f"「{name}」{ACTIONS[action]}收尾未完成（{in_words(again)}），请处理后点击「恢复」。" if forward
                               else f"{ACTIONS[action]}失败：{reason}。恢复未完成（{in_words(again)}），请处理后点击「恢复」。")
                done = self._finish(ident, action, ok, message, err.output if isinstance(err, CommandFailed) else ())
                if not isinstance(err, Exception):
                    raise
                return done
            return self._finish(ident, action, True, message)

        if wait:
            return work()
        self.thread = threading.Thread(target=work, name="plugin-install", daemon=True)
        self.thread.start()
        return {"ok": True}

    def pending(self):
        return self._journal() is not None

    def working_on(self, ident):
        """In words, while this plugin's files are being changed or were left half changed; its program must stay off."""
        busy = self.busy
        if busy and busy["id"] == ident:
            return f"正在{ACTIONS.get(busy['action'], '安装')}此插件"
        journal = None if busy else self._journal()
        if journal and journal.get("id") == ident:
            return f"上次{ACTIONS.get(journal.get('action'), '安装')}未完成，请先到插件管理页点击「恢复」"
        return ""

    def _let_starts_finish(self):
        """After `busy` is set nothing new is started; wait for a start that was being given just then."""
        with self.registry.launching:
            pass

    def recover(self, *, wait=False):
        """Put right what a console that was closed half way left behind."""
        if not self.pending():
            return {"ok": True}
        self._acquire()
        journal = self._journal() or {}
        ident, action, name = journal.get("id", ""), journal.get("action", ""), journal.get("name") or "某个插件"
        self._said = []
        self.busy = {"id": ident, "name": name, "action": action, "stage": "恢复未完成操作"}
        self._let_starts_finish()

        def work():
            try:
                _, done = self._recover()
                return self._finish(ident, action, True, f"上次{ACTIONS.get(action, '安装')}「{name}」未完成，{done}。")
            except BaseException as err:
                done = self._finish(ident, action, False, f"「{name}」恢复失败：{in_words(err)}。处理后请在插件管理页点击「恢复」。")
                if not isinstance(err, Exception):
                    raise
                return done

        if wait:
            return work()
        self.thread = threading.Thread(target=work, name="plugin-recover", daemon=True)
        self.thread.start()
        return {"ok": True}

    # ---------- from a command line ----------
    def carry_out(self, command, *, package="", ident="", delete_data=False):
        """`plugin install` and `plugin remove` of console_cli.py, done to the end: by the open console when there is
        one, else by the command line itself. What went wrong is in the answer, for people."""
        try:
            if not self.folder:
                raise InstallError("未配置外部插件目录，无法安装插件")
            if self.pending():
                before = self.recover(wait=True)
                if not before["ok"]:
                    raise InstallError(before["message"])
            self.registry.scan()
            return self._install_file(package) if command == "install" else self._remove_plugin(ident, delete_data)
        except InstallError as err:
            return {"ok": False, "changed": False, "message": str(err), "next": []}
        except OSError as err:
            return {"ok": False, "changed": False, "message": f"操作失败：{in_words(err)}", "next": []}

    def _install_file(self, path):
        item = self.picked(path)
        record = self._records().get(item["id"])
        about = {"id": item["id"], "version": item["version"], "previous": record["version"] if record else ""}
        try:
            plan = self.plan_file(path)
        except AlreadyThere as same:
            return {"ok": True, "changed": False, "message": str(same), "next": [], **about}
        done = self.apply(item["id"], plan["action"], plan["token"], wait=True, package=item)
        return {**done, "changed": done["ok"], **about}

    def _remove_plugin(self, ident, delete_data):
        if not ID_RE.fullmatch(ident or ""):
            raise InstallError("标识只能用小写字母、数字和 -")
        record = self._records().get(ident)
        if not self._external(ident) and not self._by_hand(ident):
            if not record:
                return {"ok": True, "changed": False, "id": ident, "message": f"未安装「{ident}」，无需移除", "next": []}
            return {**self._forget(ident), "changed": True, "id": ident}
        plan = self.plan(ident, "uninstall")
        done = self.apply(ident, "uninstall", plan["token"], delete_data, wait=True)
        return {**done, "changed": done["ok"], "id": ident}

    def _forget(self, ident):
        """Its folder is gone already, so there is only the record to take back."""
        self._acquire()
        try:
            self._said = []
            self._record(ident, None)
            remove_tree(self.work / "previous" / ident)
        except BaseException:
            self._release()
            raise
        return self._finish(ident, "uninstall", True, f"「{ident}」目录已不存在，已删除安装记录和上一版备份")

    # ---------- commands and health ----------
    def _stage(self, text):
        if self.busy:
            self.busy = {**self.busy, "stage": text}
            self.tell(f"「{self.busy['name']}」{text}")

    def _popen(self, plugin, args, action, keep_data):
        if not self.registry.owns(plugin):
            raise InstallError(f"{plugin.folder} 不在当前设置的插件目录内，拒绝执行命令")
        try:
            return launch(plugin, args, action, keep_data=keep_data)
        except OSError as err:
            raise InstallError(f"程序启动失败：{err.strerror}") from None

    @staticmethod
    def _kill(process):
        if process and process.poll() is None:
            kill_tree(process.pid)
            with suppress(subprocess.TimeoutExpired):
                process.wait(10)

    def _run(self, plugin, name, label, *, keep_data=True, check=True):
        """Run one `manage` command to its end. False if the plugin does not provide it."""
        args = command_line(plugin, name)
        if not args:
            return False
        self._stage(f"执行{label}命令")
        # The command may make the token, or take it away.
        written, token, output = log_size(plugin), token_to_hide(plugin), []
        process = self._popen(plugin, args, name, keep_data)
        until = time.monotonic() + self.command_seconds
        try:
            if self._doing is not None:
                self._note(self._doing, child=[process.pid, process_started(process.pid)])
            while True:
                left = until - time.monotonic()
                if left <= 0:
                    raise CommandFailed(f"{label}命令超时，已中止", output)
                try:
                    code = process.wait(min(left, self.say_seconds))
                    break
                except subprocess.TimeoutExpired:
                    if (left := until - time.monotonic()) > 0:
                        self.tell(f"正在等待「{plugin.name}」{label}命令完成（最多剩余 {math.ceil(left / 60)} 分钟）")
        except BaseException:
            self._kill(process)  # nobody else would: it holds on to the folder that is to be put right
            raise
        finally:
            if self._doing is not None and process.poll() is not None:
                with suppress(OSError):  # a command that is over does no harm in the journal
                    self._note(self._doing, child=None)
            output += printed(plugin, written, {token, token_to_hide(plugin)})  # in place: what is raised above has it too
            if name in ACTIONS:
                said = [line.strip() for line in output if line.strip().startswith(FOR_THE_USER)][:10]
                self._said = self._said + [line for line in said if line not in self._said]
            tidy(plugin)
        if code and check:
            raise CommandFailed(f"{label}命令失败（退出码 {code}），日志：{log_path(plugin)}", output)
        return True

    def _answers(self, plugin, timeout=1.5):
        """(the health check passes, its reply)."""
        if not plugin.remote or plugin.state != "ok":
            return False, None
        try:
            status, value = request(plugin, "GET", plugin.manage.get("health", {}).get("path", "/health"), timeout=timeout)
        except PluginError:
            return False, None
        return status == 200, value

    def _start(self, plugin):
        args = command_line(plugin, "start")
        if args:
            self._started[plugin.id] = self._popen(plugin, args, "start", True)

    def _stop(self, plugin):
        """Stop its program if it says how; refuse to go on while it still answers."""
        with suppress(ValueError):
            self._run(plugin, "stop", "停止", check=False)  # already stopped is fine
        self._kill(self._started.pop(plugin.id, None))
        other = self.registry.started.pop(plugin.id, None)  # started from the page or by the console itself
        if other and plugin.manage.get("stop"):
            with suppress(subprocess.TimeoutExpired):
                other.wait(10)  # it was asked to leave; this also catches one that was not listening yet
            self._kill(other)
        if not plugin.remote:
            return
        deadline = time.monotonic() + min(10, self.health_seconds)
        while self._answers(plugin)[0]:
            if time.monotonic() > deadline:
                raise InstallError("插件仍在运行且无法停止，请手动关闭后重试")
            time.sleep(0.2)

    def _health(self, ident):
        """Accepted by the registry, and its program answers if it has one."""
        self._stage("健康检查")
        target = self.folder / ident
        trial = Registry(self.registry.dirs)
        plugin = trial.get(ident)
        if not plugin or plugin.folder != target or plugin.state != "ok":
            reason = next((p.error for p in trial.listed if p.folder == target and p.error), "无法加载插件")
            raise InstallError(f"健康检查失败：{reason}")
        if not plugin.remote:
            return plugin
        written = log_size(plugin)
        self._start(plugin)
        deadline = time.monotonic() + self.health_seconds
        while True:
            ok, value = self._answers(plugin)
            if ok:
                break
            process = self._started.get(ident)
            if process and process.poll():
                raise CommandFailed(f"健康检查失败：启动后立即退出（日志：{log_path(plugin)}）", printed(plugin, written, {token_to_hide(plugin)}))
            if time.monotonic() > deadline:
                raise InstallError(f"健康检查失败：等待 {self.health_seconds} 秒无响应")
            time.sleep(0.2)
        running = value.get("version") if isinstance(value, dict) else None
        if isinstance(running, str) and running != plugin.version:
            raise InstallError(f"健康检查失败：响应版本为 {running}，安装版本为 {plugin.version}（可能旧程序未退出）")
        return plugin

    # ---------- install and update ----------
    def _package(self, journal, item):
        """Download, check and unpack into staging. Nothing outside .install is touched yet."""
        staging = self.work / "staging"
        remove_tree(staging)
        staging.mkdir(parents=True)
        self._note(journal, phase="download")
        self._stage("下载")
        archive = staging / "package.zip"
        fetch(item["kind"], Path(item["where"]) if item["kind"] == "file" else item["where"], archive, item["sha256"],
              context=self.context, proxies=self.proxies)
        self._stage("解包")
        root = unpack(archive, staging / "files")
        plugin = parse_manifest(root)
        if plugin.state != "ok":
            raise InstallError(f"安装包说明文件无效：{plugin.error}")
        if plugin.id != item["id"] or plugin.version != item["version"]:
            raise InstallError(f"安装包内为 {plugin.id} {plugin.version}，与清单 {item['id']} {item['version']} 不一致")
        if plugin.manage.get("start") and not plugin.manage.get("stop"):
            raise InstallError("插件声明了启动命令但缺少停止命令，无法安全更新或恢复")
        return root, plugin

    def _install(self, journal, item, _record):
        ident = item["id"]
        root, fresh = self._package(journal, item)
        target, kept = self.work.parent / ident, self.work / "kept" / ident
        carried = fitting(kept, root, [rel for rel, _, _ in walk(kept)], fresh.user_data) if kept.is_dir() else []
        copy_files(kept, root, carried)
        if os.path.lexists(target):
            if not vacant(target):
                raise InstallError(f"{target} 已被其他程序创建")
            remove_tree(target)
        self._note(journal, phase="placing", inode=os.stat(root).st_ino)
        move(root, target)
        plugin = parse_manifest(target)
        if plugin.manage.get("install") or plugin.manage.get("start"):
            if plugin.remote and self._answers(plugin)[0]:
                raise InstallError("目标端口已有同类程序运行，请先关闭")
        if plugin.manage.get("install"):
            self._note(journal, phase="command", ran=True)
            self._run(plugin, "install", "安装")
        files = snapshot(target, carried)
        self._note(journal, phase="check")
        self._health(ident)
        record = {"version": item["version"], "sha256": item["sha256"], "url": item["url"], "files": files}
        self._note(journal, phase="done", record=record)
        self._commit(journal)
        return f"「{journal['name']}」已安装"

    def _update(self, journal, item, record):
        ident = item["id"]
        target, backup = self.folder / ident, self.work / "backup" / ident
        root, fresh = self._package(journal, item)
        old = parse_manifest(target)
        running = self._answers(old)[0]
        self._note(journal, phase="stopping", wasRunning=running)
        self._stage("停止旧版本")
        self._stop(old)
        # The user's files go into the new version; the old folder stays whole for going back.
        data = [*old.user_data, *fresh.user_data]
        carried = fitting(target, root, user_files(target, record["files"], data), data)
        copy_files(target, root, carried)
        remove_tree(backup)
        self._note(journal, phase="swapping", inode=os.stat(root).st_ino)
        move(target, backup)
        move(root, target)
        plugin = parse_manifest(target)
        name = "update" if plugin.manage.get("update") else "install"
        if plugin.manage.get(name):
            self._note(journal, phase="command", ran=True)
            self._run(plugin, name, ACTIONS[name])
        files = snapshot(target, carried)
        self._note(journal, phase="check")
        self._health(ident)
        previous = {key: record[key] for key in ("version", "sha256", "url", "files")}
        self._note(journal, phase="done",
                   record={"version": item["version"], "sha256": item["sha256"], "url": item["url"], "files": files, "previous": previous})
        self._commit(journal)
        return f"「{journal['name']}」已更新至 {item['version']}，上一版本已保留"

    def _commit(self, journal):
        """Everything passed: keep the old version, write the record, clean up. Safe to run twice."""
        ident = journal["id"]
        backup, previous = self.work / "backup" / ident, self.work / "previous" / ident
        if backup.is_dir():
            remove_tree(previous)
            move(backup, previous)
        self._record(ident, journal["record"])
        if journal["action"] == "install":  # an update takes nothing from there, so what is there may be the only one
            self._clear_kept(ident, journal["record"]["files"])
        remove_tree(self.work / "staging")
        self._strike()

    def _clear_kept(self, ident, files):
        """What was kept is back in place. What stayed behind because the package brings its own is not to be lost without a word."""
        kept, behind = self.work / "kept" / ident, False
        for rel, path, link in list(walk(kept)) if kept.is_dir() else []:
            if not link and rel in files:
                behind = True
            elif link:
                remove_tree(path)
            else:
                os.chmod(path, stat.S_IWRITE)
                path.unlink()
        if not behind:
            remove_tree(kept)

    # ---------- removal ----------
    def _uninstall(self, journal, record, delete_data):
        ident = journal["id"]
        plugin = self._external(ident) or self._by_hand(ident)
        target, backup = plugin.folder, self.work / "backup" / ident
        self._note(journal, phase="stopping", wasRunning=self._answers(plugin)[0], deleteData=delete_data,
                   inode=os.stat(target).st_ino, record=record, userData=plugin.user_data, folder=str(target))
        self._stage("停止插件")
        if record or plugin.manage.get("stop"):  # else its own command is the only one that knows what is to be stopped
            self._stop(plugin)
        remove_tree(backup)
        if plugin.manage.get("uninstall"):
            # A whole copy first: the command may fail half way, or delete more than it should.
            self._note(journal, phase="saving")
            copy_all(target, backup)
            self._note(journal, phase="command", ran=True)
            self._run(plugin, "uninstall", "卸载", keep_data=not delete_data)
        if not record:
            remove_tree(backup)
            self._strike()
            if os.path.isdir(target) and vacant(target):
                with suppress(OSError):
                    remove_tree(target)  # a command that runs in its own folder cannot take that away
            left = f"。{target} 仍有残留文件未删除；如需改用安装包，请先移走该目录" if (target / MANIFEST).is_file() else ""
            return f"「{journal['name']}」卸载命令执行完成{left}"
        self._note(journal, phase="moving")
        if self._ours(target, journal):
            remove_tree(self.work / "trash" / ident)
            move(target, self.work / "trash" / ident)
        self._note(journal, phase="removing")
        self._remove(journal)
        return f"「{journal['name']}」已卸载" + ("，插件目录内的数据已删除" if delete_data else "，插件目录内的数据已保留")

    def _remove(self, journal):
        """The part of a removal that only goes forward. Safe to run again."""
        ident = journal["id"]
        self._stage("删除文件")
        trash = self.work / "trash" / ident
        backup, kept = self.work / "backup" / ident, self.work / "kept" / ident
        if not journal["deleteData"]:
            own = lambda root: user_files(root, journal["record"]["files"], journal["userData"], changed=True)
            if backup.is_dir():  # as it was before the uninstall command, plus what that command wrote anew
                if trash.is_dir():
                    copy_files(trash, kept, [rel for rel in own(trash) if not os.path.lexists(backup / rel)])
                copy_files(backup, kept, own(backup))
            elif trash.is_dir():
                copy_files(trash, kept, own(trash))
        remove_tree(trash)
        remove_tree(backup)
        remove_tree(self.work / "previous" / ident)
        if journal["deleteData"]:
            remove_tree(kept)
        self._record(ident, None)
        self._strike()

    # ---------- putting right ----------
    def _only_forward(self, journal):
        """Past a certain point there is no going back, only finishing: accepted, or already taken out of its folder."""
        return journal["phase"] in ("done", "removing") or (
            journal["phase"] == "moving" and not self._target(journal).exists() and (self.work / "trash" / journal["id"]).is_dir())

    def _set_aside(self, where):
        """The plugins that have a folder in this part of .install."""
        folder = self.work / where
        return sorted(p.name for p in folder.iterdir() if ID_RE.fullmatch(p.name) and p.is_dir()) if folder.is_dir() else []

    def _without_journal(self):
        """The journal is spoiled (the power went, say), so what was under way is not known. The only copy of somebody's
        data may be the one set aside: it goes back where nothing is, and is kept for the user where something is.
        Nothing is deleted. Returns what was done, for people."""
        told = []
        for where in ("backup", "trash"):
            for ident in self._set_aside(where):
                source, target = self.work / where / ident, self.folder / ident
                # One put there by hand may be under another name.
                here = os.path.lexists(target) or any(parse_manifest(p).id == ident for p in self.folder.iterdir() if (p / MANIFEST).is_file())
                if not here and (source / MANIFEST).is_file():
                    move(source, target)
                    told.append(f"已恢复「{ident}」原目录")
                elif vacant(source):
                    remove_tree(source)
                else:
                    kept = self.work / "rescued" / f"{ident}-{time.strftime('%Y%m%d-%H%M%S')}-{where}"
                    move(source, kept)
                    told.append(f"「{ident}」另有文件保留于 {kept}，如数据异常可从中恢复")
        return told

    def _recover(self):
        """Finish or undo whatever the journal describes. Returns (whether the action is now finished; None when there was
        nothing to do, what was done, for people)."""
        file = self.work / "journal.json"
        journal = self._journal()
        if journal is None:
            return None, "无待恢复操作"
        if not journal:
            # Read once more: it may have been in use only, and it is all that tells what to do.
            raw = patiently(file.read_bytes)
            try:
                journal = json.loads(raw.decode("utf-8-sig"))
            except ValueError:
                pass
            journal = journal if isinstance(journal, dict) else {}
        ident, action, phase = journal.get("id"), journal.get("action"), journal.get("phase")
        if not isinstance(ident, str) or not ID_RE.fullmatch(ident) or action not in ACTIONS or not isinstance(phase, str):
            told = self._without_journal()
            patiently(os.replace, file, self.work / "journal.bad.json")
            return False, "；".join(["操作记录已损坏，已移至 journal.bad.json", *told, "请在插件管理页核对插件状态，如有异常请重新安装"])
        self._doing = journal
        child = journal.get("child")
        if child and child[1] and process_started(child[0]) == child[1]:
            kill_tree(child[0])  # a command of ours that outlived the console must not go on changing things
            for _ in range(100):
                if process_started(child[0]) != child[1]:
                    break
                time.sleep(0.1)
            else:
                raise InstallError("上次命令仍在运行且无法停止")
        target = self._target(journal)
        if phase == "done":
            self._commit(journal)
            return True, "已完成收尾记录"
        if self._only_forward(journal):
            self._remove(journal)
            return True, "已完成剩余删除"
        if phase not in ("start", "download"):
            self._stage("操作失败，正在恢复原状")
            {"install": self._undo_install, "update": self._undo_update, "uninstall": self._undo_uninstall}[action](journal, target)
        remove_tree(self.work / "staging")
        self._strike()
        return False, "已恢复原状"

    def _ours(self, target, journal):
        return os.path.isdir(target) and os.stat(target).st_ino == journal.get("inode")

    def _quietly(self, plugin, name, label):
        """A command run while putting things back: a failure must not stop the rest."""
        with suppress(ValueError):
            self._run(plugin, name, label)

    def _undo_install(self, journal, target):
        if not self._ours(target, journal):
            return  # the rename never happened, so whatever is there is not ours
        plugin = parse_manifest(target)
        if journal["phase"] in ("command", "check"):  # before that nothing of it has been started
            self._stop(plugin)
            if journal.get("ran"):
                self._quietly(plugin, "uninstall", "卸载")
        remove_tree(target)

    def _undo_update(self, journal, target):
        backup = self.work / "backup" / journal["id"]
        if journal["phase"] != "stopping" and backup.is_dir():
            if self._ours(target, journal):
                if journal["phase"] in ("command", "check"):
                    self._stop(parse_manifest(target))
                remove_tree(target)
            move(backup, target)
        old = parse_manifest(target)
        if journal.get("ran"):  # the new version's command may have changed things outside the folder
            self._quietly(old, "update" if old.manage.get("update") else "install", "安装")
        if journal.get("wasRunning") and not self._answers(old)[0]:
            with suppress(ValueError):
                self._start(old)

    def _undo_uninstall(self, journal, target):
        backup = self.work / "backup" / journal["id"]
        if journal.get("ran") and backup.is_dir():
            target.mkdir(exist_ok=True)
            copy_all(backup, target)  # whatever its uninstall command had already taken
            self._quietly(parse_manifest(target), "install", "安装")
        remove_tree(backup)
        plugin = parse_manifest(target)
        if journal.get("wasRunning") and not self._answers(plugin)[0]:
            with suppress(ValueError):
                self._start(plugin)
