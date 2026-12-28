"""Plugin manifests: read, check, pick which ones are active, and talk to their local data interfaces.

The format is plugins/plugin.schema.json; docs/plugin-contract.md explains it. Plugins live in the configured
folders, one sub-folder each, and are reached over a loopback HTTP address with a token that only this process
reads. What a plugin can do beyond its own pages is what its manifest declares; no plugin is known by name here.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import http.client
import json
import os
from pathlib import Path
import re
import select
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit

from panel_guard import ours
from panel_launch import launch, tidy_log

API_VERSION = 1
MANIFEST = "plugin.json"
SCHEMA_FILE = Path(__file__).resolve().parent / "plugins/plugin.schema.json"
RESERVED_PAGES = frozenset({"todo", "plugins", "guide"})
LOOPBACK = {"127.0.0.1": "127.0.0.1", "localhost": "127.0.0.1", "::1": "::1"}
STATIC_TYPES = frozenset({".js", ".css", ".png", ".svg", ".ico"})
ICON_TAGS = frozenset({"svg", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "g"})
DATA_PATH_RE = re.compile(r"/[A-Za-z0-9._~/-]*(\?[A-Za-z0-9._~=&%-]*)?")
MANIFEST_LIMIT = 64 * 1024
REPLY_LIMIT = 4 * 1024 * 1024
HEALTH_SECONDS = 3
TODO_LIMIT = 100
CALL_SECONDS = 15

# What only one plugin at a time does for the whole console, as the plugin page calls it. The other thing to declare
# under `provides`, `signIn`, is not among them: each plugin answers for its own step of「开始使用」.
CAPABILITIES = {"addAgent": "添加 Agent", "openTask": "打开任务"}


class ManifestError(ValueError):
    """What is wrong with a manifest, written for people."""


class PluginError(ValueError):
    """A plugin's data interface could not be used. The message never contains the token."""


# ---------- schema ----------
def _check(value, rule, root, where):
    """The part of JSON Schema that plugin.schema.json uses."""
    if "$ref" in rule:
        rule = root["$defs"][rule["$ref"].rsplit("/", 1)[1]]
    kind = rule.get("type")
    types = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
    if kind and (not isinstance(value, types[kind]) or kind == "integer" and isinstance(value, bool)):
        raise ManifestError(f"{where} 类型不对，应为 {kind}")
    if "enum" in rule and value not in rule["enum"]:
        raise ManifestError(f"{where} 只能是 {'、'.join(map(str, rule['enum']))}")
    if kind == "string":
        if len(value) < rule.get("minLength", 0) or len(value) > rule.get("maxLength", 1 << 20):
            raise ManifestError(f"{where} 长度不对")
        if "pattern" in rule and not re.fullmatch(rule["pattern"].strip("^$"), value):
            raise ManifestError(f"{where} 格式不对")
    if kind == "integer" and not rule.get("minimum", value) <= value <= rule.get("maximum", value):
        raise ManifestError(f"{where} 超出范围")
    if kind == "array":
        if len(value) < rule.get("minItems", 0) or len(value) > rule.get("maxItems", 1 << 20):
            raise ManifestError(f"{where} 项数不对")
        for index, item in enumerate(value):
            _check(item, rule.get("items", {}), root, f"{where}[{index}]")
    if kind == "object":
        for key in rule.get("required", []):
            if key not in value:
                raise ManifestError(f"{where} 缺少 {key}")
        known = rule.get("properties", {})
        for key, item in value.items():
            if key in known:
                _check(item, known[key], root, f"{where}.{key}")
            elif rule.get("additionalProperties") is False:
                raise ManifestError(f"{where} 有不认识的字段 {key}")


def safe_icon(icon):
    """Icons go into the page as markup, so only plain shapes are accepted."""
    if not isinstance(icon, str) or len(icon) > 4000 or not icon.startswith("<svg ") or not icon.endswith("</svg>"):
        return False
    if re.search(r"<[!?]|\son[a-z]+\s*=|href|url\(|style\s*=", icon, re.I):
        return False
    return all(tag in ICON_TAGS for tag in re.findall(r"</?\s*([A-Za-z][\w:-]*)", icon))


def loopback_address(url):
    """(host, port) for a plain http address on this computer, or ManifestError."""
    bad = ManifestError("数据接口只能是本机地址，例如 http://127.0.0.1:端口")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise bad from None
    if (parts.scheme != "http" or "@" in parts.netloc or parts.query or parts.fragment or parts.path not in ("", "/")
            or (parts.hostname or "") not in LOOPBACK or not port or "\\" in url):
        raise bad
    return LOOPBACK[parts.hostname], port


def inside(root, relative):
    """The file or folder `relative` under `root`, or None if it would leave it. Links are followed first."""
    if not isinstance(relative, str) or not relative or "\\" in relative or ":" in relative or relative.startswith("/") or "\0" in relative:
        return None
    try:
        base = Path(root).resolve()
        candidate = (base / relative).resolve()
        candidate.relative_to(base)
    except (OSError, ValueError):
        return None
    return candidate


class Plugin:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.id = self.folder.name
        self.name, self.version, self.api_version = self.id, "", None
        self.pages, self.extends, self.scripts, self.styles = [], [], [], []
        self.static = None
        self.api, self.todo, self.manage = {}, None, {}
        self.alerts = None
        self.user_data = []
        self.state, self.error = "ok", ""
        self.replaces = {}  # older names other plugins may still look for it under -> its page
        self.provides, self.tray = {}, []
        self.stamp = self.stamp_now()
        self.tidied = None  # the log as it was last looked through (panel_launch.tidy_log)

    def stamp_now(self):
        """Tells whether the manifest on disk is still the one that was read."""
        try:
            found = (self.folder / MANIFEST).stat()
        except OSError:
            return None
        return found.st_mtime_ns, found.st_size

    @property
    def remote(self):
        return bool(self.api.get("url"))


def parse_manifest(folder, schema=None):
    """Read one plugin.json. A wrong one comes back with state 'invalid' or 'incompatible', never as an exception."""
    plugin = Plugin(folder)
    try:
        path = plugin.folder / MANIFEST
        if path.stat().st_size > MANIFEST_LIMIT:
            raise ManifestError("说明文件太大")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ManifestError("说明文件应是一个对象")
        _load(plugin, data, schema or json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
    except ManifestError as err:
        plugin.state, plugin.error = "invalid", str(err)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        plugin.state, plugin.error = "invalid", "说明文件读不出来"
    return plugin


def _load(plugin, data, schema):
    ident = data.get("id")
    if not isinstance(ident, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", ident):
        raise ManifestError("标识不对")
    plugin.id = ident
    for key in ("name", "version"):
        if isinstance(data.get(key), str) and 0 < len(data[key]) <= 40:
            setattr(plugin, key, data[key])
    version = data.get("apiVersion")
    if type(version) is int and version != API_VERSION:
        # Only the plain facts are taken, enough to say so where its pages would have been. Nothing is loaded.
        plugin.api_version, plugin.state = version, "incompatible"
        plugin.error = f"它用的接口版本是 {version}，这个中控台支持 {API_VERSION}"
        for page in data.get("pages") if isinstance(data.get("pages"), list) else []:
            if (isinstance(page, dict) and isinstance(page.get("id"), str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", page["id"])
                    and isinstance(page.get("title"), str) and 0 < len(page["title"]) <= 20 and safe_icon(page.get("icon"))
                    and type(page.get("order")) is int):
                plugin.pages.append({k: page[k] for k in ("id", "title", "icon", "order")})
        return
    _check(data, schema, schema, "说明")
    plugin.api_version = data["apiVersion"]
    plugin.pages = [dict(p) for p in data.get("pages", [])]
    plugin.extends = list(data.get("extends", []))
    plugin.api = dict(data.get("api", {}))
    plugin.todo = data.get("todo")
    plugin.alerts = data.get("alerts")
    plugin.manage = dict(data.get("manage", {}))
    for name in data.get("userData", []):
        name = name.rstrip("/")
        # Judged by how it is written, not by where it leads: the user may have linked that folder to another drive.
        if "\\" in name or ":" in name or "\0" in name or any(part in ("", ".", "..") for part in name.split("/")):
            raise ManifestError(f"用户数据 {name} 要写插件目录内的相对路径")
        plugin.user_data.append(name)
    for page in plugin.pages:
        if not safe_icon(page["icon"]):
            raise ManifestError(f"页面 {page['id']} 的图标只能用简单的 SVG 图形")
        if page["id"] in RESERVED_PAGES:
            raise ManifestError(f"页面标识 {page['id']} 是外壳保留的")
    ids = [p["id"] for p in plugin.pages]
    if len(ids) != len(set(ids)):
        raise ManifestError("页面标识重复")
    replaces = data.get("replaces", {})
    for target, page in replaces.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", target) or page not in ids:
            raise ManifestError(f"replaces 要写成「旧名字: 本插件的页面标识」，{target[:40]} 这一项不对")
    plugin.replaces = dict(replaces)
    slots = [p["slot"] for p in plugin.pages if p.get("slot")]
    if len(slots) != len(set(slots)):
        raise ManifestError("扩展位的名字重复")
    plugin.provides, plugin.tray = dict(data.get("provides", {})), list(data.get("tray", []))
    for name, given in plugin.provides.items():
        if given.get("page", ids[0] if ids else None) not in ids and (name == "openTask" or "page" in given):
            raise ManifestError(f"provides.{name} 的 page 要是自己的页面")
    for item in plugin.tray:
        if ("page" in item) == ("path" in item):
            raise ManifestError("tray 的每一项要写 page 或 path，只写一个")
        if "page" in item and item["page"] not in ids:
            raise ManifestError(f"tray 里「{item['label']}」的 page 要是自己的页面")
    if plugin.manage.get("autostart") and not (plugin.manage.get("start") and plugin.api.get("url")):
        raise ManifestError("autostart 要和 start 命令、数据接口一起写")
    scripts, styles = data.get("scripts", []), data.get("styles", [])
    if scripts or styles or "static" in data:
        plugin.static = inside(plugin.folder, data.get("static", ""))
        if not plugin.static or not plugin.static.is_dir():
            raise ManifestError("静态文件目录要在插件自己的目录里")
        for name, suffix in [(n, ".js") for n in scripts] + [(n, ".css") for n in styles]:
            found = inside(plugin.static, name)
            if not found or not found.is_file() or found.suffix != suffix or not re.fullmatch(r"[A-Za-z0-9._/-]+", name):
                raise ManifestError(f"静态文件 {name} 不在插件的静态目录里")
        plugin.scripts, plugin.styles = list(scripts), list(styles)
    api = plugin.api
    if api:
        if "url" not in api or "tokenFile" not in api:
            raise ManifestError("数据接口要同时写本机地址和令牌文件位置")
        loopback_address(api["url"])
    paths = [("todo", (plugin.todo or {}).get("path")), ("health", plugin.manage.get("health", {}).get("path")),
             ("alerts", (plugin.alerts or {}).get("path")), *(("tray", t.get("path")) for t in plugin.tray), *(("timeouts", t["path"]) for t in api.get("timeouts", []))]
    for part, value in paths:
        if value is not None and not _data_path(value):
            raise ManifestError(f"{part} 的接口路径不对")
    if plugin.alerts is not None and not api.get("url"):
        raise ManifestError("alerts 要和数据接口一起写")
    asks = [f"provides.{name}" for name in ("addAgent", "signIn") if name in plugin.provides] + \
        ["tray 的 path" for t in plugin.tray if "path" in t]
    if asks and not api.get("url"):
        raise ManifestError(f"{asks[0]} 要和数据接口一起写")


def _data_path(path):
    return isinstance(path, str) and bool(DATA_PATH_RE.fullmatch(path)) and not path.startswith("//") \
        and not any(part in (".", "..") for part in path.split("?")[0].split("/"))


def token_path(plugin):
    return plugin.folder / os.path.expandvars(plugin.api["tokenFile"])  # an absolute one stays as it is


_tokens = {}
_token_lock = threading.Lock()


def read_token(plugin):
    path = token_path(plugin)
    with _token_lock:
        try:
            info = path.stat()
            stamp = info.st_mtime_ns, info.st_size
            cached = _tokens.get(path)
            if cached and cached[0] == stamp:
                return cached[1]
            _tokens.pop(path, None)
            token = path.read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeError):
            _tokens.pop(path, None)
            raise PluginError("还没启动过（读不到它的令牌文件）") from None
        if not token or len(token) > 4000 or not token.isascii() or not token.isprintable():
            raise PluginError("令牌文件内容不对")
        _tokens[path] = stamp, token
        return token


def token_to_hide(plugin):
    """The plugin's token, "" while there is none."""
    try:
        return read_token(plugin) if plugin.remote else ""
    except PluginError:
        return ""


def tidy(plugin):
    """Keep the plugin's log short and free of its token."""
    tidy_log(plugin, token_to_hide(plugin))


class Connections:
    """Lease one connection to one caller. Only fully consumed replies go back."""
    idle_seconds = 30

    def __init__(self):
        self.lock = threading.Lock()
        self.idle = {}
        self.closed = False

    def expire(self):
        with self.lock:
            self._expire()

    def _expire(self):
        now = time.monotonic()
        for key, entries in list(self.idle.items()):
            while entries and now - entries[0][0] >= self.idle_seconds:
                entries.pop(0)[1].close()
            if not entries:
                del self.idle[key]

    def take(self, address, timeout):
        with self.lock:
            self._expire()
            entries = self.idle.get(address)
            if entries:
                _, conn = entries.pop()
                if not entries:
                    del self.idle[address]
                conn.timeout = timeout
                return conn
        return http.client.HTTPConnection(*address, timeout=timeout)

    def put(self, address, conn):
        with self.lock:
            if not self.closed and len(self.idle.get(address, ())) < 4:
                self.idle.setdefault(address, []).append((time.monotonic(), conn))
                return
        conn.close()

    def close(self):
        with self.lock:
            self.closed = True
            for entries in self.idle.values():
                for _, conn in entries:
                    conn.close()
            self.idle.clear()


_connections = Connections()


def _exchange(pool, address, method, path, payload, token, timeout):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    for attempt in range(2):
        conn = pool.take(address, timeout)
        reused = conn.sock is not None
        keep = False
        try:
            if reused:
                conn.sock.settimeout(timeout)
                # A peer can close an idle socket without a Connection header.
                if select.select([conn.sock], [], [], 0)[0]:
                    if not attempt:
                        continue
                    raise ConnectionResetError
            conn.request(method, path, payload, headers)
            response = conn.getresponse()
            raw = response.read(REPLY_LIMIT + 1)
            if response.length and len(raw) <= REPLY_LIMIT:
                raise http.client.IncompleteRead(raw, response.length)
            keep = not response.will_close and response.isclosed() and len(raw) <= REPLY_LIMIT
            return response.status, raw
        except (OSError, http.client.HTTPException) as error:
            # Never replay a POST whose effects may already have taken place.
            if not reused or attempt or method != "GET" or isinstance(error, socket.timeout):
                raise PluginError("没启动（连不上它的本机端口）") from None
        finally:
            if keep:
                pool.put(address, conn)
            else:
                conn.close()


_json_strings = re.compile(r'"(?:[^"\\]|\\.)*"')


def _contains_token(text, token):
    if token in text:
        return True
    if "\\" not in text:
        return False
    # Inspect each escaped literal, including keys and overwritten duplicate keys.
    return any("\\" in literal and token in json.loads(literal)
               for literal in _json_strings.findall(text))


def _invalid_constant(_):
    raise ValueError


def _request(plugin, method, path, body, timeout, pool, raw_reply):
    if method not in ("GET", "POST") or not _data_path(path):
        raise PluginError("接口路径不对")
    ours(plugin.folder)
    token = read_token(plugin)
    address = loopback_address(plugin.api["url"])
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if method == "POST" else None
    status, raw = _exchange(pool, address, method, path, payload, token, timeout)
    if status in (401, 403):
        raise PluginError("令牌对不上，重启它再试")
    if len(raw) > REPLY_LIMIT:
        raise PluginError("它的回复太大")
    try:
        text = raw.decode("utf-8")
        value = json.loads(text, parse_constant=_invalid_constant)
        leaked = _contains_token(text, token)
    except (UnicodeError, ValueError, RecursionError):
        raise PluginError("它的回复读不懂") from None
    if leaked:
        raise PluginError("它的回复里带着令牌，已拦下")
    return status, raw if raw_reply else value


def request(plugin, method, path, body=None, timeout=15, *, pool=_connections):
    """One request to a plugin's own interface. Returns (status, value)."""
    return _request(plugin, method, path, body, timeout, pool, False)


def agent_accounts(status, value):
    """The accounts a plugin offers for「添加 Agent」, reduced to the plain fields the dialog shows."""
    text = lambda value, limit: " ".join(value.split())[:limit] if isinstance(value, str) else ""
    rows = value.get("accounts") if status == 200 and isinstance(value, dict) else None
    if not isinstance(rows, list):
        raise PluginError("给的账号名单读不懂")
    accounts = []
    for row in rows[:200]:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            continue
        item = {key: text(row.get(key), 200) for key in ("client", "vendor", "label", "command", "dispatch", "mode", "blocked")}
        quota = row.get("quota") if isinstance(row.get("quota"), list) else []
        item.update(id=row["id"][:120], canOpen=row.get("canOpen") is True, available=row.get("available") is not False,
                    quota=[{"label": text(w.get("label"), 40), "left": w["left"] if type(w.get("left")) in (int, float) else None}
                           for w in quota[:8] if isinstance(w, dict)])
        accounts.append(item)
    return accounts


def declared_seconds(plugin, path):
    """How long the manifest says this path may take, or None."""
    bare = path.split("?")[0]
    return next((t["seconds"] for t in plugin.api.get("timeouts", []) if t["path"] == bare), None)


def command_line(plugin, name):
    """The argument list of one `manage` command, or None. Never handed to a command interpreter."""
    command = plugin.manage.get(name, {}).get("command")
    if not command:
        return None
    args = [os.path.expandvars(part) for part in command]
    local = inside(plugin.folder, args[0])
    program = str(local) if local and local.is_file() else shutil.which(args[0])
    if not program:
        raise ValueError(f"找不到它要运行的程序 {args[0]}")
    if program.rstrip(". ").lower().endswith((".bat", ".cmd")):
        raise ValueError(f"{Path(program).name} 是批处理，运行它要经过命令行解释器，中控台不运行")
    return [program, *args[1:]]


class Registry:
    """Which plugins exist and which of them are in use. `scan` reads the folders again."""

    def __init__(self, dirs=(), disabled=(), listing=lambda: ()):
        self.listing = listing  # what could be installed (the source list): fills the place of pages nobody provides
        self.hold = frozenset  # folders that are half way through an install: not to be loaded yet
        self.dirs = [Path(d) for d in dirs]
        self.disabled = set(disabled)
        self._lock = threading.RLock()
        self._health = {}
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="plugin-health")
        self._connections = Connections()
        self.launching = threading.Lock()  # held while a start command is given, so an install action can wait for it
        self.started = {}  # plugin -> the process of its last start command
        self.tell = lambda plugin: {}  # what the console does about an interface that is not running
        self.listed, self._active = [], {}
        self.missing = []  # listed managers that are not here, with the pages they would bring
        self._offers, self._slots = {}, {}
        self.scan()

    @staticmethod
    def _folders(root):
        try:
            return sorted(p for p in root.iterdir() if p.is_dir() and (p / MANIFEST).is_file())
        except OSError:
            return []

    def scan(self):
        held = self.hold()
        chosen, extra = {}, []
        for plugin in [parse_manifest(f) for root in self.dirs for f in self._folders(root) if f not in held]:
            if plugin.id in chosen:
                plugin.state, plugin.error = "invalid", f"标识 {plugin.id} 和另一个插件重复"
                extra.append(plugin)
            else:
                chosen[plugin.id] = plugin
        pages = {}
        # One that can be used claims its pages before one that can only be announced.
        for plugin in sorted(chosen.values(), key=lambda p: (p.state != "ok", p.id)):
            if plugin.state == "ok" and plugin.id in self.disabled:
                plugin.state = "disabled"
            if plugin.state not in ("ok", "incompatible"):
                continue
            clash = next((page["id"] for page in plugin.pages if page["id"] in pages), None)
            if not clash:
                pages.update({page["id"]: plugin.id for page in plugin.pages})
            elif plugin.state == "incompatible":
                plugin.pages = []  # what is wrong with it is its version, not that somebody else has the page
                plugin.error += f"；这一页现在由插件「{chosen[pages[clash]].name}」提供"
            else:
                plugin.state, plugin.error = "invalid", f"页面标识 {clash} 和插件 {pages[clash]} 重复"
        active = {i: p for i, p in chosen.items() if p.state in ("ok", "incompatible")}
        # An extension only makes sense next to something it extends.
        for ident, plugin in list(active.items()):
            usable = {name for p in active.values() if p.state == "ok"
                      for name in (p.id, *p.replaces, *(page.get("slot") for page in p.pages))}
            if plugin.extends and not plugin.pages and not usable.intersection(plugin.extends):
                plugin.state, plugin.error = "disabled", "它扩展的页面没启用"
                del active[ident]
        order = lambda p: (min((page["order"] for page in p.pages), default=1 << 30), p.id)
        ranked = sorted(active.values(), key=order)
        offers, slots = {}, {}
        for plugin in ranked:
            for name in CAPABILITIES.keys() & plugin.provides.keys():
                offers.setdefault(name, plugin.id)
        for page, plugin in sorted(((page, p) for p in ranked for page in p.pages), key=lambda row: row[0]["order"]):
            if page.get("slot"):
                slots.setdefault(page["slot"], (plugin.id, page["id"]))
        present = {p.id for p in [*chosen.values(), *extra]}
        missing = []
        for entry in self.listing():
            free = [page for page in entry["pages"] if page["id"] not in pages]
            if free and entry["id"] not in present:
                missing.append({"id": entry["id"], "name": entry["name"], "pages": free})
                pages.update({page["id"]: entry["id"] for page in free})
        with self._lock:
            self._active = {p.id: p for p in ranked}
            self._offers, self._slots, self.missing = offers, slots, missing
            self.listed = sorted([*chosen.values(), *extra], key=order)
        return self

    # ---------- what is in use ----------
    def active(self):
        with self._lock:
            return list(self._active.values())

    def get(self, ident):
        """The plugin in use under this id, or the first one that also answers to it as an older name."""
        with self._lock:
            return self._active.get(ident) or next((p for p in self._active.values() if ident in p.replaces), None)

    def provider(self, name):
        """The plugin that does what `provides.<name>` declares (one of CAPABILITIES), or None. The first in navigation order has it."""
        with self._lock:
            return self._active.get(self._offers.get(name))

    def tray_items(self):
        """(plugin, item) for every tray entry declared by a plugin in use, in menu order."""
        rows = [(p, item) for p in self.active() if p.state == "ok" for item in p.tray]
        return sorted(rows, key=lambda row: row[1]["order"])

    def _overlooked(self, plugin):
        """In words: what it declares that another plugin already does."""
        with self._lock:
            offers, slots, active = dict(self._offers), dict(self._slots), dict(self._active)
        taken = [(f"「{CAPABILITIES[name]}」", offers[name]) for name in CAPABILITIES if name in plugin.provides and offers.get(name) != plugin.id]
        for page in plugin.pages:
            owner = slots.get(page.get("slot"), (plugin.id,))[0]
            if owner != plugin.id:
                taken.append((f"扩展位 {page['slot']} ", owner))
        return "；".join(f"{what}现在用的是插件「{active[owner].name}」的" for what, owner in taken if owner in active)

    def can_toggle(self, ident):
        """Only what is really in use, or was switched off by the user, has a switch."""
        with self._lock:
            return ident in self._active or any(p.id == ident and p.state == "disabled" and ident in self.disabled
                                                for p in self.listed)

    def page_ids(self):
        """Every page in navigation order, those of managers that are not installed included."""
        with self._lock:
            pages = [page for plugin in self._active.values() for page in plugin.pages] + [page for row in self.missing for page in row["pages"]]
        return [page["id"] for page in sorted(pages, key=lambda p: p["order"])]

    def static_file(self, ident, relative):
        with self._lock:
            plugin = self._active.get(ident)
        if not plugin or plugin.state != "ok" or not plugin.static:
            return None
        found = inside(plugin.static, relative)
        if not found or not found.is_file() or found.suffix.lower() not in STATIC_TYPES:
            return None
        return found

    # ---------- local data interfaces ----------
    def call(self, ident, method, path, body=None, timeout=None):
        return self._call(ident, method, path, body, timeout, False)

    def call_raw(self, ident, method, path, body=None, timeout=None):
        return self._call(ident, method, path, body, timeout, True)

    def _call(self, ident, method, path, body, timeout, raw_reply):
        plugin = self.get(ident)
        if not plugin or plugin.state != "ok" or not plugin.remote:
            raise PluginError("没有这个插件的数据接口")
        seconds = timeout or declared_seconds(plugin, path) or CALL_SECONDS
        if raw_reply:
            return _request(plugin, method, path, body, seconds, self._connections, True)
        return request(plugin, method, path, body, seconds, pool=self._connections)

    def health(self, ident, fresh=False):
        """('ok' | 'stopped', reason). Only plugins with a data interface can be stopped."""
        plugin = self.get(ident)
        if not plugin or not plugin.remote or plugin.state != "ok":
            return "ok", ""
        ident = plugin.id
        cached = self._health.get(ident)
        if cached and not fresh and time.monotonic() - cached[0] < HEALTH_SECONDS:
            return cached[1]
        try:
            status, _ = self.call(ident, "GET", plugin.manage.get("health", {}).get("path", "/health"), timeout=1.5)
            result = ("ok", "") if status == 200 else ("stopped", f"健康检查没通过（HTTP {status}）")
        except PluginError as err:
            result = ("stopped", str(err))
        self._health[ident] = (time.monotonic(), result)
        return result

    def check(self, plugins, fresh=False):
        """Ask several at once: waiting for ones that are not running must not add up."""
        remote = [p.id for p in plugins if p.remote and p.state == "ok"]
        if len(remote) > 1:
            list(self._pool.map(lambda ident: self.health(ident, fresh), remote))

    def expire_connections(self):
        self._connections.expire()

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._connections.close()

    def forget_health(self, ident):
        self._health.pop(ident, None)

    def owns(self, plugin):
        """It is in one of the plugin folders of this settings folder."""
        return any(Path(plugin.folder).absolute().is_relative_to(folder.absolute()) for folder in self.dirs)

    def start(self, ident, popen=subprocess.Popen, how=""):
        """Run the manifest's start command: an argument list, never a shell string. Whether it worked is for the health check."""
        plugin = self.get(ident)
        args = command_line(plugin, "start") if plugin and plugin.state == "ok" else None
        if not args:
            raise ValueError("这个插件没有提供启动方式")
        self.started[plugin.id] = launch(plugin, args, "start", how=how, popen=popen)
        self.forget_health(plugin.id)
        return {"ok": True}

    def running(self, ident):
        """The program last started for this plugin has not ended, whether or not its interface answers."""
        process = self.started.get(ident)
        return bool(process) and process.poll() is None

    def end(self, ident, seconds=10):
        """End the program last started here: its own stop command first, then that one process, not what it started."""
        plugin, process = self.get(ident), self.started.get(ident)
        try:
            args = command_line(plugin, "stop")
            if args:
                launch(plugin, args, "stop").wait(seconds)
                process.wait(seconds)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            process.kill()
            with suppress(subprocess.TimeoutExpired):
                process.wait(seconds)

    def todo(self, ident, problems=None):
        """A plugin's things that wait for the user, reduced to the plain fields the shell shows.
        What it says about a part it could not read is added to `problems`."""
        plugin = self.get(ident)
        path = plugin.todo.get("path", "/todo")
        status, value = self.call(ident, "GET", path, timeout=declared_seconds(plugin, path) or 5)
        if status != 200 or not isinstance(value, dict) or not isinstance(value.get("items"), list):
            raise PluginError("待处理的回复格式不对")
        if problems is not None and isinstance(value.get("message"), str) and value["message"]:
            problems.append(value["message"][:300])
        items = []
        own = plugin.todo.get("own", False)  # its page script draws the cards, so their fields are kept
        for raw in value["items"][:TODO_LIMIT]:
            if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not isinstance(raw.get("title"), str):
                continue
            if own and isinstance(raw.get("kind"), str) and raw["kind"] and raw["kind"] != "plugin":
                items.append({**raw, "id": f"{ident}:{raw['id'][:120]}", "own": True})
                continue
            item = {"id": f"{ident}:{raw['id'][:120]}", "kind": "plugin", "title": raw["title"][:200],
                    "label": str(raw.get("label") or plugin.name)[:20], "text": str(raw.get("text") or "")[:600]}
            if isinstance(raw.get("command"), str):
                item["command"] = raw["command"][:300]
            if isinstance(raw.get("task"), str) and raw["task"]:
                item["task"] = raw["task"][:120]
            if type(raw.get("at")) in (int, float):
                item["at"] = raw["at"]
            items.append(item)
        return items

    def alerts(self, ident):
        """What a plugin wants lit while its page is not open: dots on its own pages, and a mark that
        changes whenever its to-do list has changed."""
        plugin = self.get(ident)
        status, value = self.call(ident, "GET", plugin.alerts.get("path", "/alerts"), timeout=3)
        if status != 200 or not isinstance(value, dict):
            raise PluginError("提醒的回复格式不对")
        mine = {page["id"] for page in plugin.pages}
        pages = {}
        for page, row in (value.get("pages") if isinstance(value.get("pages"), dict) else {}).items():
            if page not in mine or not isinstance(row, dict):
                continue
            item = {}
            if isinstance(row.get("alert"), bool):
                item["alert"] = row["alert"]
            if type(row.get("badge")) is int and 0 <= row["badge"] < 100_000:
                item["badge"] = row["badge"]
            if item:
                pages[page] = item
        stamp = value.get("todo")
        return {"pages": pages, "todo": str(stamp)[:80] if isinstance(stamp, (str, int)) else ""}

    # ---------- for the page ----------
    def todo_sources(self):
        rows = [p for p in self.active() if p.state == "ok" and p.todo]
        return sorted(rows, key=lambda p: (p.todo["order"], p.id))

    def _page_row(self, plugin, page):
        """A page as the page script gets it: the slot only where it is the one in use."""
        row = {key: value for key, value in page.items() if key != "slot"}
        if self._slots.get(page.get("slot")) == (plugin.id, page["id"]):
            row["slot"] = page["slot"]
        return row

    def page_data(self):
        """What the page needs to build itself. No addresses or token locations, and no folder but that of the log
        of an interface that is not running."""
        rows = [{"id": row["id"], "name": row["name"], "pages": row["pages"], "extends": [], "replaces": {}, "provides": {},
                 "state": "missing", "reason": "", "canStart": False, "hasData": False, "scripts": [], "styles": []}
                for row in self.missing]
        self.check(self.active())
        for plugin in self.active():
            state, reason = plugin.state, plugin.error
            if state == "ok":
                state, reason = self.health(plugin.id)
            rows.append({"id": plugin.id, "name": plugin.name,
                         "pages": [self._page_row(plugin, p) for p in sorted(plugin.pages, key=lambda p: p["order"])],
                         "extends": plugin.extends, "replaces": plugin.replaces,
                         "provides": {name: given for name, given in plugin.provides.items() if name not in CAPABILITIES or self._offers.get(name) == plugin.id},
                         "state": state, "reason": reason, "canStart": bool(plugin.manage.get("start")), "hasData": plugin.remote,
                         **(self.tell(plugin) if state == "stopped" else {}),
                         "scripts": [f"/plugins/{plugin.id}/{n}" for n in plugin.scripts] if plugin.state == "ok" else [],
                         "styles": [f"/plugins/{plugin.id}/{n}" for n in plugin.styles] if plugin.state == "ok" else []})
        return {"apiVersion": API_VERSION, "plugins": rows}

    def describe(self):
        """Rows for the plugin page."""
        texts = {"ok": "运行中", "stopped": "没启动", "disabled": "已停用", "incompatible": "版本不兼容",
                 "invalid": "说明有错"}
        with self._lock:
            listed, active = list(self.listed), dict(self._active)
        rows = []
        self.check(active.values(), fresh=True)
        for plugin in listed:
            state, reason = plugin.state, plugin.error
            used = active.get(plugin.id) is plugin
            if state == "ok":
                state, reason = self.health(plugin.id)
                if used and state == "ok":
                    reason = self._overlooked(plugin)
            rows.append({"id": plugin.id, "name": plugin.name, "version": plugin.version, "apiVersion": plugin.api_version,
                         "state": state,
                         "stateText": "已启用" if state == "ok" and not plugin.remote else texts[state], "reason": reason,
                         "enabled": plugin.id not in self.disabled,
                         "canToggle": self.can_toggle(plugin.id) and (used or plugin.state == "disabled"),
                         "canStart": used and state == "stopped" and bool(plugin.manage.get("start")),
                         **(self.tell(plugin) if used and state == "stopped" else {})})
        return {"ok": True, "apiVersion": API_VERSION, "plugins": rows}
