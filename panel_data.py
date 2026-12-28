"""The console's own files: settings, and the shared account registry it reads."""

import contextlib
import json
import os
import tempfile
import time
from pathlib import Path

import panel_config

APP_NAME = "Agent 中控台"
VERSION = "2.5.0"  # the only place it is written; scripts/build_package.py and install.ps1 read it from here
DATA_ROOT = panel_config.data_root()
REGISTRY_FILE = Path(os.environ.get("AGENTS_REGISTRY_FILE") or Path.home() / ".agents/agents-registry.json")
APP_ROOT = Path(__file__).resolve().parent
THEMES = frozenset({"dark", "light"})


def read_json(path, default):
    try:
        with path.open(encoding="utf-8-sig") as file:
            return json.load(file)
    except (OSError, ValueError):
        return default


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as file:
            name = file.name
            json.dump(value, file, indent=2, ensure_ascii=False)
            file.write("\n")
        os.replace(name, path)
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)


def load_registry(path=None):
    """The shared client/account registry, or its last good copy."""
    path = Path(path or REGISTRY_FILE)
    for candidate in (path, path.with_name(path.name + ".last-good")):
        value = read_json(candidate, None)
        if isinstance(value, dict) and isinstance(value.get("clients"), list) and isinstance(value.get("accounts"), list):
            return value
    return {"clients": [], "accounts": []}


# The AI clients that come first in every list of accounts. Any other follows, all in registry order.
CLIENT_ORDER = ("codex", "claude", "agy", "kimi")


def read_accounts(path=None):
    """The registered accounts in display order, as plugin pages get them from `host.accounts()`."""
    data = load_registry(path)
    vendors = {c.get("id"): field(c.get("label")) for c in data["clients"] if isinstance(c, dict)}
    rows = []
    for a in data["accounts"]:
        if not isinstance(a, dict) or not all(isinstance(a.get(k), str) and a[k] for k in ("id", "client")):
            continue
        vendor = vendors.get(a["client"]) or a["client"]
        label, command = field(a.get("label")), field(a.get("command"))
        short = command if command and (not label or label.startswith(vendor)) else label or a["id"]
        rows.append({"id": a["id"], "client": a["client"], "vendor": vendor, "label": f"{vendor} · {short}", "command": command or short})
    return sorted(rows, key=lambda row: CLIENT_ORDER.index(row["client"]) if row["client"] in CLIENT_ORDER else len(CLIENT_ORDER))


def field(value, limit=64):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def plugin_dirs(root, value):
    """Folders whose sub-folders are external plugins: `pluginDirs` in settings.json, else `plugins` next to it.
    A relative entry is relative to the settings folder."""
    raw = value.get("pluginDirs")
    if not isinstance(raw, list):
        return [root / "plugins"]
    return [root / os.path.expandvars(d) for d in raw if isinstance(d, str) and d.strip()][:20]


def disabled_plugins(value):
    raw = value.get("disabledPlugins")
    return {i for i in raw if isinstance(i, str)} if isinstance(raw, list) else set()


class Settings:
    def __init__(self, data_root):
        self.path = data_root / "settings.json"
        self.writable = True
        self.value, self.problem, unreadable = panel_config.read_object(self.path)
        if self.problem:
            # Another program may have held it, or been writing it, just then: judge again before touching it.
            time.sleep(0.2)
            self.value, self.problem, unreadable = panel_config.read_object(self.path)
        if unreadable:
            self.writable = False  # it may be fine: leave it, and changes hold for this run only
        elif self.problem:
            self._set_aside()

    def _set_aside(self):
        """A file whose content is wrong is the user's work with a slip in it: keep it, and never write over it."""
        backup = self.path.with_name(f"{self.path.name}.bad-{time.strftime('%Y%m%d-%H%M%S')}")
        try:
            os.rename(self.path, backup)
        except OSError:
            self.writable = False
            return
        self.value = {"brokenSettings": {"file": backup.name, "why": self.problem}}
        with contextlib.suppress(OSError):
            write_json(self.path, self.value)

    def broken(self):
        """(what is wrong, the name of the copy or "") while the user has not been told yet."""
        note = self.value.get("brokenSettings")
        if isinstance(note, dict) and isinstance(note.get("file"), str):
            return str(note.get("why") or "")[:200], note["file"][:100]
        return (self.problem, "") if self.problem and not self.writable else None

    def broken_seen(self):
        self.problem = ""
        self._save({key: value for key, value in self.value.items() if key != "brokenSettings"})

    def _save(self, copy):
        if copy != self.value:
            if self.writable:
                write_json(self.path, copy)
            self.value = copy

    def position(self, x, y):
        copy = {**self.value, "position": [x, y]}
        self._save(copy)

    def theme(self):
        raw = self.value.get("theme")
        return raw if raw in THEMES else "dark"

    def set_theme(self, theme):
        if theme not in THEMES:
            raise ValueError(f"Unsupported theme: {theme}")
        copy = {**self.value, "theme": theme}
        self._save(copy)
        return theme

    def plugin_dirs(self):
        return plugin_dirs(self.path.parent, self.value)

    def disabled_plugins(self):
        return disabled_plugins(self.value)

    def set_plugin_enabled(self, ident, enabled):
        disabled = self.disabled_plugins()
        disabled.discard(ident) if enabled else disabled.add(ident)
        copy = {**self.value, "disabledPlugins": sorted(disabled)}
        self._save(copy)
        return disabled

    def guide(self):
        """What became of the「开始使用」page: {} before it was ever decided, else state open/closed."""
        raw = self.value.get("guide")
        return raw if isinstance(raw, dict) else {}

    def set_guide(self, **changes):
        copy = {**self.value, "guide": {**self.guide(), **changes}}
        try:
            self._save(copy)
        except OSError:
            self.value = copy  # a full disk must not keep the console from opening; it holds for this run
        return self.guide()

    def window_size(self):
        raw = self.value.get("size")
        if isinstance(raw, list) and len(raw) == 2 and all(type(v) is int and v > 0 for v in raw):
            return raw[0], raw[1]
        return None

    def set_geometry(self, x, y, width=None, height=None):
        copy = {**self.value, "position": [int(x), int(y)]}
        if width and height:
            copy["size"] = [int(width), int(height)]
        self._save(copy)
