"""What differs from one computer to the next. The code carries general defaults only.

`<data dir>/config.json` (see docs/config.md) overrides any of them. The data dir is, in order:
AGENT_CONSOLE_DATA_DIR, `dataDir` in the `local.json` the installer writes next to the program, and
`%LOCALAPPDATA%/AgentConsole`.
"""
from dataclasses import dataclass, fields, replace
import json
import os
from pathlib import Path

import panel_guard

APP_ROOT = Path(__file__).resolve().parent
CONFIG_FILE = "config.json"


def _json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def expand(value):
    """`~` and %VARIABLES% in a configured path."""
    return os.path.expandvars(os.path.expanduser(value))


def _folder(given):
    return Path(expand(given)) if isinstance(given, str) and given.strip() else None


def installed_data_root(app_root=APP_ROOT):
    """The settings folder the installer wrote down, whatever this one run was told. None when it was not installed."""
    return _folder(_json(Path(app_root) / "local.json").get("dataDir"))


def named_data_root(app_root=APP_ROOT):
    """The settings folder somebody named: the environment, or the installer. None when nobody did."""
    return _folder(os.environ.get("AGENT_CONSOLE_DATA_DIR")) or installed_data_root(app_root)


def data_root(app_root=APP_ROOT):
    """The same, or where it usually is. That last one is a guess, good for looking; what changes something asks
    `named_data_root` whether there is more to go by."""
    return named_data_root(app_root) or (panel_guard.local_app_data() or Path.home() / "AppData/Local") / "AgentConsole"


@dataclass(frozen=True)
class Config:
    # 看护插件的数据接口
    pluginCheckSeconds: int = 5  # how often the health check is asked
    pluginRetrySeconds: int = 20  # pause after the first start that did not work; doubles every time
    pluginRetryMaxSeconds: int = 300
    pluginRetryTimes: int = 5  # in a row, then the user is told instead
    pluginOftenTimes: int = 5  # brought back this often within pluginOftenMinutes: the user is told as well
    pluginOftenMinutes: int = 30
    # Not a setting: what is wrong with the file itself, for people.
    problem: str = ""


# The private plugins leave after 180 seconds without a question, so the check has to come well within that.
LIMITS = {"pluginCheckSeconds": (2, 60), "pluginRetrySeconds": (5, 3600), "pluginRetryMaxSeconds": (5, 3600), "pluginRetryTimes": (1, 50),
          "pluginOftenTimes": (2, 50), "pluginOftenMinutes": (5, 1440)}


def make(values):
    """A Config from plain JSON values; a wrong type falls back to the default."""
    chosen = {}
    for item in fields(Config):
        if item.name == "problem":
            continue
        value = values.get(item.name)
        if type(value) is int and LIMITS[item.name][0] <= value <= LIMITS[item.name][1]:
            chosen[item.name] = value
    return Config(**chosen)


def read_object(path):
    """(value, problem, unreadable) of a JSON settings file, from one reading. `problem` says for people why it cannot be
    used; `unreadable` that its content was not even seen, so it may be fine. A missing file is empty and no problem."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}, "", False
    except json.JSONDecodeError as err:
        return {}, f"第 {err.lineno} 行第 {err.colno} 列语法错误", False
    except UnicodeError:
        return {}, "编码不是 UTF-8", False
    except (ValueError, RecursionError):
        return {}, "无法解析内容", False
    except OSError as err:
        return {}, f"无法读取（{err.strerror}）", True
    return (value, "", False) if isinstance(value, dict) else ({}, "根节点必须是 JSON 对象", False)


def file_problem(path):
    return read_object(path)[1]


def load(root):
    path = Path(root) / CONFIG_FILE
    return replace(make(_json(path)), problem=file_problem(path))
