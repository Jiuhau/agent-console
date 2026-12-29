"""Windows Agent 中控台 – unified desktop shell (Tk + WebView2 + native tray)."""

import argparse
from contextlib import suppress
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog

from console_server import ConsoleServer
import panel_config
import panel_guide
from panel_guard import ours
from panel_install import InstallError, Installer
from panel_launch import log_path
from panel_location import drop_link, instance_token, leave_link, mutex_name, program_env, publish
from panel_data import APP_NAME, APP_ROOT, DATA_ROOT, REGISTRY_FILE, THEMES, VERSION, Settings, field, read_accounts
from panel_plugins import PluginError, Registry, agent_accounts, declared_seconds
from panel_supervise import Supervisor
from webview_host import THEME_SURFACES, WebViewHost
from win_tray import TrayIcon, signal_tray

TITLE = APP_NAME

DEFAULT_WIDTH, DEFAULT_HEIGHT = 1180, 760
MIN_WIDTH, MIN_HEIGHT = 920, 580
SIZE_SETTLE_MS = 800
PENDING_SECONDS = 60
OPEN_AGENT_SECONDS = 330  # opening a window for an agent may take a few rounds
ALERT_SECONDS = 5  # how often an external plugin's alerts are asked for, unless its manifest says otherwise
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXICON, SM_CYICON = 11, 12
SM_CXSMICON, SM_CYSMICON = 49, 50


def high_dpi():
    if os.name == "nt":
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AgentConsole.Desktop")


def work_area(position=None):
    class MonitorInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("monitor", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    user = ctypes.windll.user32
    user.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user.MonitorFromPoint.restype = wintypes.HMONITOR
    user.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
    x, y = position or (0, 0)
    info = MonitorInfo(ctypes.sizeof(MonitorInfo))
    handle = user.MonitorFromPoint(wintypes.POINT(x, y), 2 if position else 1)
    if user.GetMonitorInfoW(handle, ctypes.byref(info)):
        r = info.work
        return r.left, r.top, r.right, r.bottom
    return 0, 0, user.GetSystemMetrics(0), user.GetSystemMetrics(1)


def window_place(size, position, area, dpi):
    """(width, height, x, y, least width, least height) to open with. The size the user left is kept
    as long as it fits the screen; only the size a new console starts with leaves a margin."""
    l, t, r, b = area
    edge, caption = round(8 * dpi), round(31 * dpi)  # the invisible border Windows puts around a window, and its title bar
    min_w = min(round(MIN_WIDTH * dpi), max(640, r - l - 40))
    min_h = min(round(MIN_HEIGHT * dpi), max(480, b - t - 80))
    if size:
        w, h = min(size[0], r - l), min(size[1], b - t - caption)
    else:
        w, h = min(round(DEFAULT_WIDTH * dpi), r - l - 36), min(round(DEFAULT_HEIGHT * dpi), b - t - 70)
    w, h = max(min_w, w), max(min_h, h)
    if position:
        x = max(l - edge, min(position[0], r - w - edge))
        y = max(t, min(position[1], b - h - caption))
    else:
        x, y = (l + r - w) // 2, (t + b - h) // 2
    return w, h, x, y, min_w, min_h


def dwm_attributes(theme):
    """Return Windows DWM attribute pairs matching the active dark/light theme."""
    if theme == "light":
        return (
            (20, 0),           # DWMWA_USE_IMMERSIVE_DARK_MODE = False
            (35, 0x00FBF7F4),  # DWMWA_CAPTION_COLOR (#f4f7fb)
            (34, 0x00E1D5CB),  # DWMWA_BORDER_COLOR (#cbd5e1)
        )
    return (
        (20, 1),           # DWMWA_USE_IMMERSIVE_DARK_MODE = True
        (35, 0x002A170F),  # DWMWA_CAPTION_COLOR (#0f172a)
        (34, 0x004A3020),  # DWMWA_BORDER_COLOR (#20304a)
    )


def native_style(root, theme="dark"):
    if os.name != "nt":
        return
    user = ctypes.windll.user32
    user.GetParent.argtypes = [wintypes.HWND]
    user.GetParent.restype = wintypes.HWND
    handle = user.GetParent(root.winfo_id())
    if not handle:
        return
    dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
    dwm.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    for attr_id, value in dwm_attributes(theme):
        attr = ctypes.c_int(value)
        dwm(handle, attr_id, ctypes.byref(attr), ctypes.sizeof(attr))
    user.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    # SWP_NOSIZE, NOMOVE, NOZORDER, NOACTIVATE (without it even a hidden window becomes the active one), FRAMECHANGED
    user.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020)


def apply_window_icons(root, icon_path):
    """Bind high-DPI big & small Win32 icons via LoadImageW + WM_SETICON."""
    if os.name != "nt":
        return ()
    icon_file = Path(icon_path)
    if not icon_file.is_file():
        return ()
    user = ctypes.windll.user32
    user.GetParent.argtypes = [wintypes.HWND]
    user.GetParent.restype = wintypes.HWND
    hwnd = user.GetParent(root.winfo_id()) or root.winfo_id()
    if not hwnd:
        return ()

    user.GetSystemMetrics.argtypes = [ctypes.c_int]
    user.GetSystemMetrics.restype = ctypes.c_int
    big_w, big_h = user.GetSystemMetrics(SM_CXICON), user.GetSystemMetrics(SM_CYICON)
    small_w, small_h = user.GetSystemMetrics(SM_CXSMICON), user.GetSystemMetrics(SM_CYSMICON)
    if hasattr(user, "GetDpiForWindow") and hasattr(user, "GetSystemMetricsForDpi"):
        user.GetDpiForWindow.argtypes = [wintypes.HWND]
        user.GetDpiForWindow.restype = wintypes.UINT
        user.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, wintypes.UINT]
        user.GetSystemMetricsForDpi.restype = ctypes.c_int
        dpi = user.GetDpiForWindow(hwnd)
        if dpi:
            big_w = user.GetSystemMetricsForDpi(SM_CXICON, dpi) or big_w
            big_h = user.GetSystemMetricsForDpi(SM_CYICON, dpi) or big_h
            small_w = user.GetSystemMetricsForDpi(SM_CXSMICON, dpi) or small_w
            small_h = user.GetSystemMetricsForDpi(SM_CYSMICON, dpi) or small_h
    big_w, big_h = max(big_w, 32), max(big_h, 32)
    small_w, small_h = max(small_w, 16), max(small_h, 16)

    user.LoadImageW.argtypes = [
        wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user.LoadImageW.restype = wintypes.HANDLE
    user.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user.SendMessageW.restype = ctypes.c_ssize_t

    handles = []
    big_icon = user.LoadImageW(None, str(icon_file), IMAGE_ICON, big_w, big_h, LR_LOADFROMFILE)
    if big_icon:
        user.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big_icon)
        handles.append(big_icon)
    small_icon = user.LoadImageW(None, str(icon_file), IMAGE_ICON, small_w, small_h, LR_LOADFROMFILE)
    if small_icon:
        user.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, small_icon)
        handles.append(small_icon)
    return tuple(handles)


def destroy_window_icons(handles):
    if os.name != "nt" or not handles:
        return
    user = ctypes.windll.user32
    user.DestroyIcon.argtypes = [wintypes.HICON]
    user.DestroyIcon.restype = wintypes.BOOL
    for hicon in handles:
        if hicon:
            user.DestroyIcon(hicon)


# On the main window, with the token of its settings folder: the title is the same for every console on the computer.
WINDOW_MARK = "AgentConsole.Window."


def _top(root):
    user = ctypes.windll.user32
    user.GetParent.argtypes, user.GetParent.restype = [wintypes.HWND], wintypes.HWND
    return user.GetParent(root.winfo_id()) or root.winfo_id()


def in_front(window):
    """Is this window the one the user is working in: the active window, not minimized and not put away.

    Asked of Windows rather than of Tk, which does not see the focus that goes into the web view's own child window.
    """
    user = ctypes.windll.user32
    user.GetForegroundWindow.argtypes, user.GetForegroundWindow.restype = [], wintypes.HWND
    user.GetAncestor.argtypes, user.GetAncestor.restype = [wintypes.HWND, ctypes.c_uint], wintypes.HWND
    front = user.GetForegroundWindow()
    if not front or user.GetAncestor(front, 2) != window:  # GA_ROOT: a dialog of ours counts as ours
        return False
    return bool(user.IsWindowVisible(window)) and not user.IsIconic(window)


def mark_window(root, token, on=True):
    user = ctypes.WinDLL("user32")
    user.SetPropW.argtypes, user.RemovePropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE], [wintypes.HWND, wintypes.LPCWSTR]
    user.SetPropW(_top(root), WINDOW_MARK + token, 1) if on else user.RemovePropW(_top(root), WINDOW_MARK + token)


def marked_window(token):
    """The window of the console that is open for this settings folder, or None."""
    user, found = ctypes.WinDLL("user32"), []
    user.GetPropW.argtypes, user.GetPropW.restype = [wintypes.HWND, wintypes.LPCWSTR], wintypes.HANDLE
    visit = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @visit
    def look(hwnd, _):
        if user.GetPropW(hwnd, WINDOW_MARK + token):
            found.append(hwnd)
        return not found
    user.EnumWindows.argtypes = [visit, wintypes.LPARAM]
    user.EnumWindows(look, 0)
    return found[0] if found else None


def bring_forward(window):
    user = ctypes.windll.user32
    user.IsIconic.argtypes = [wintypes.HWND]
    user.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    user.SetForegroundWindow.argtypes = [wintypes.HWND]
    if user.IsIconic(window):
        user.ShowWindowAsync(window, 9)
    user.SetForegroundWindow(window)


def release_instance(handle):
    if handle:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle(handle)


def instance(data_root, activate_existing=True):
    """The mutex of the one console for this settings folder; None when there is one already, which is shown then."""
    ours(data_root)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    token = instance_token(data_root)
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, False, mutex_name(data_root))
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError()
    if error == 183:
        release_instance(handle)
        if not activate_existing or signal_tray(token):
            return None
        if window := marked_window(token):
            bring_forward(window)
        return None
    return handle


def show_without_activation(root):
    user = ctypes.windll.user32
    hwnd = user.GetParent(root.winfo_id())
    get_style = getattr(user, "GetWindowLongPtrW", user.GetWindowLongW)
    set_style = getattr(user, "SetWindowLongPtrW", user.SetWindowLongW)
    get_style.argtypes, get_style.restype = (wintypes.HWND, ctypes.c_int), ctypes.c_ssize_t
    set_style.argtypes, set_style.restype = (
        wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t), ctypes.c_ssize_t
    ex_style = -20  # GWL_EXSTYLE
    style = get_style(hwnd, ex_style)
    set_style(hwnd, ex_style, style | 0x08000000)  # WS_EX_NOACTIVATE
    try:
        root.deiconify()
        root.update_idletasks()
    finally:
        set_style(hwnd, ex_style, style)


class Panel:
    """Unified Agent Console controller owning state, the watching of plugins, server, and WebView2."""

    def __init__(self, root, data_root=DATA_ROOT, autorefresh=True, *, start_webview=True, plugins=None, installer=None,
                 config=None, registry_file=None, background=False):
        self.root = root
        self.data_root = Path(data_root)
        self.config = config or panel_config.Config()
        self._lock = threading.RLock()
        self.cancel = threading.Event()
        self.settings = Settings(self.data_root)
        self._guide_lock = threading.Lock()
        self.plugins = plugins or Registry(dirs=self.settings.plugin_dirs(), disabled=self.settings.disabled_plugins())
        self.installer = installer or Installer(self.plugins, default_sources=APP_ROOT / "plugins/sources.json",
                                                user_sources=self.data_root / "plugin-sources.json")
        self.installer.on_change = self._install_finished
        self.plugins.hold, self.plugins.listing = self.installer.held, self.installer.listing
        self.plugins.scan()  # now without what was only half installed, and with the places of what is not here
        self.supervisor = Supervisor(
            self.plugins, held=self.installer.working_on, rescan=self._api_plugins_scan, on_change=self._supervised,
            on_recovery=self._ask_alerts, cancel=self.cancel, check=self.config.pluginCheckSeconds, retry=self.config.pluginRetrySeconds,
            retry_max=self.config.pluginRetryMaxSeconds, times=self.config.pluginRetryTimes,
            often=self.config.pluginOftenTimes, often_minutes=self.config.pluginOftenMinutes)
        self.plugins.tell = self.supervisor.tell
        self.autorefresh = autorefresh
        self.todo_last = {}
        self.todo_count = 0
        self.todo_at = None
        self.todo_busy = self.todo_again = False
        self.plugin_alerts = {}  # plugin -> (dots per page, to-do mark)
        self._alerts_wake = threading.Event()
        self._alerts_reset = threading.Event()
        self.hidden = background
        self.ask_alerts = set()  # plugins to ask at the next look, without waiting for their turn
        self.registry_file = Path(registry_file or REGISTRY_FILE)
        self.registry_stamp = self._registry_stamp()
        self.accounts = read_accounts(self.registry_file)
        self.theme = self.settings.theme()
        self.active_page = self._first_page()
        if self._guide_state(lambda _ident: None)["visible"]:
            self.active_page = panel_guide.PAGE
        self.accounts_looked = 0.0
        self.tray = None
        self._window_icons = ()
        self.window_handle = None
        self.front = True  # the window is in front until it is seen not to be; the page stops its animations when it is not
        self.poll_timer = None
        self.closed = False
        self.ui_inbox = queue.SimpleQueue()
        self.picking = threading.Lock()

        self.server = ConsoleServer({
            "get_state": self.snapshot,
            "plugins_scan": self._api_plugins_scan,
            "plugins_enable": self._api_plugins_enable,
            "plugins_list": lambda: {**self.plugins.describe(), "install": self.installer.overview(),
                                     "problems": [f"{item['title']}。{item['text']}" for item in self._file_problems()]},
            "plugins_start": lambda payload: self.supervisor.start_now(payload.get("id")),
            "settings_seen": self._api_settings_seen,
            "plugins_plan": lambda payload: self.installer.plan_file(payload["file"]) if payload.get("file")
            else self.installer.plan(payload.get("id"), payload.get("action")),
            "plugins_apply": lambda payload: self.installer.apply(
                payload.get("id"), payload.get("action"), payload.get("token"), payload.get("deleteData") is True,
                package=self.installer.picked(payload["file"]) if payload.get("file") else None),
            "plugins_pick": self._api_plugins_pick,
            "cli": self._api_cli,
            "plugins_recover": lambda _payload: self.installer.recover(),
            "plugins_source_add": self.installer.add_source,
            "plugins_source_remove": lambda payload: self.installer.remove_source(payload.get("id")),
            "on_ready": self._api_ready,
            "set_theme": self._api_set_theme,
            "set_page": self._api_set_page,
            "open_agent": self._api_open_agent,
            "get_agent_accounts": self._api_agent_accounts,
            "copy_text": self._api_copy_text,
            "get_pending": self._api_pending,
            "page_guide": self._guide,
            "get_guide": self._api_guide,
            "guide_action": self._api_guide_action,
            "plugin_posted": self._ask_alerts,
            "plugins_alerts": self._api_plugins_alerts,
        }, plugins=self.plugins)

        saved_pos = self.settings.value.get("position")
        pos = (tuple(saved_pos)
               if isinstance(saved_pos, list) and len(saved_pos) == 2 and all(type(v) is int for v in saved_pos)
               else None)
        dpi = ctypes.windll.user32.GetDpiForSystem() / 96 if os.name == "nt" else 1.0
        w, h, x, y, min_w, min_h = window_place(self.settings.window_size(), pos, work_area(pos), dpi)
        self.opened_size, self.size_timer = (w, h), None

        bg, _ = THEME_SURFACES[self.theme]
        root.title(TITLE)
        root.configure(bg=bg)
        root.resizable(True, True)
        root.minsize(min_w, min_h)
        icon_ico = APP_ROOT / "assets" / "panel.ico"
        if icon_ico.is_file():
            try:
                root.iconbitmap(default=str(icon_ico))
            except tk.TclError:
                pass
        root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

        self.webview = WebViewHost(
            root, self.data_root, self.server.entry_url, self.server.origin,
            theme=self.theme, auto_init=start_webview,
        )
        self.webview.pack(fill="both", expand=True)
        root.bind("<Configure>", self._on_configure, add="+")

        root.geometry(f"{w}x{h}+{x}+{y}")
        root.update_idletasks()
        native_style(root, self.theme)
        self._window_icons = apply_window_icons(root, icon_ico)
        mark_window(root, instance_token(self.data_root))
        self.window_handle = _top(root)
        self.front = not self.hidden and in_front(self.window_handle)
        if self.hidden:
            self.webview.suspend()
            self.supervisor.set_hidden(True)

        self.poll_timer = root.after(80, self.poll)
        if autorefresh:
            threading.Thread(target=self.supervisor.run, name="plugin-supervisor", daemon=True).start()
            threading.Thread(target=self._watch_alerts, name="plugin-alerts", daemon=True).start()
        if self.installer.pending():
            try:
                self.installer.recover()
            except InstallError:
                pass  # the plugin page says it is unfinished and offers to try again

    def _on_configure(self, event):
        if event.widget is self.root and not self.closed:
            self.webview.resize()
            # Kept as soon as the user lets go: a reinstall or a shutdown ends the program without asking it to close.
            if self.size_timer is not None:
                self.root.after_cancel(self.size_timer)
            self.size_timer = self.root.after(SIZE_SETTLE_MS, self._size_settled)

    def _size_settled(self):
        self.size_timer = None
        if not self.closed and not self.hidden:
            self.remember_geometry()

    # ==================== State & HTTP API Handlers ====================
    def snapshot(self):
        with self._lock:
            return {"version": VERSION, "theme": self.theme, "page": self.active_page if self.active_page in self._pages() else self._first_page(),
                    "todoCount": self.todo_count, "accounts": self.accounts, "front": self.front} | self._alert_dots()

    def _alert_dots(self):
        dots = {page: row for pages, _ in list(self.plugin_alerts.values()) for page, row in pages.items()}
        return {"pluginAlerts": dots} if dots else {}

    def broadcast_state(self):
        self.server.broadcast("state", self.snapshot())

    # ---------- the to-do page ----------
    def _api_pending(self):
        """Each plugin reports what waits for the user. One that fails keeps what it last said."""
        items, problems, notes, answered = self._shell_todo(), [], [], 0
        sources = self.plugins.todo_sources()
        self.plugins.check(sources)
        for plugin in sources:
            if plugin.remote and self.plugins.health(plugin.id)[0] != "ok":
                if self.supervisor.expects(plugin.id):
                    # It is being started again: what it said last still waits for the user, so nothing jumps to zero.
                    if kept := self.todo_last.get(plugin.id):
                        items += kept
                        notes.append(f"「{plugin.name}」接口正在重启，暂显示上次结果")
                else:
                    self.todo_last.pop(plugin.id, None)
                continue
            try:
                found = [{**item, "source": plugin.id} for item in self.plugins.todo(plugin.id, problems)]
                self.todo_last[plugin.id] = found
                answered += 1
            except ValueError as err:  # written for people
                problems.append(str(err))
                found = self.todo_last.get(plugin.id, [])
            except Exception:
                problems.append(f"无法读取「{plugin.name}」的待处理事项")
                found = self.todo_last.get(plugin.id, [])
            items += found
        message = "；".join(problems + notes)
        if problems and not answered and not items:
            return {"ok": False, "items": [], "message": message}
        self._set_todo(len(items))
        return {"ok": True, "items": items, "message": message}

    def _file_problems(self):
        """The console's own files the user wrote something wrong in."""
        items = []
        if broken := self.settings.broken():
            why, backup = broken
            text = "插件目录、停用列表、窗口位置等当前使用默认值。"
            items.append({"id": "console:settings", "kind": "settings", "source": "console",
                          "title": f"设置文件 {self.settings.path.name} 无效（{why}）" if why else f"设置文件 {self.settings.path.name} 无效",
                          "text": (f"原文件已改名保留于 {self.settings.path.with_name(backup)}。{text}"
                                   f"如需恢复：退出中控台，修复后改回原名 {self.settings.path.name}，再重新打开。") if backup else
                                  f"文件位于 {self.settings.path}，本次修改不会保存以防覆盖。{text}修复后重启中控台。"})
        if self.config.problem:
            items.append({"id": "console:config", "kind": "plugin", "label": "配置文件", "source": "console",
                          "title": f"配置文件 {panel_config.CONFIG_FILE} 无效（{self.config.problem}）",
                          "text": f"当前按默认配置运行。未改动 {self.data_root / panel_config.CONFIG_FILE}，修复后重启中控台。"})
        return items

    def _api_settings_seen(self, _payload):
        self.settings.broken_seen()
        self.update_todo()
        return {"ok": True}

    def _shell_todo(self):
        """What the console itself needs the user for."""
        return self._file_problems() + [
            {"id": f"console:down:{plugin.id}", "kind": "down", "source": "console", "plugin": plugin.id,
             "title": f"「{plugin.name}」接口未运行，已停止自动重试",
             "text": f"{why}。" if why else "", "log": str(log_path(plugin))}
            for plugin, why in self.supervisor.given_up()] + [
            {"id": f"console:often:{plugin.id}", "kind": "plugin", "source": "console", "label": "接口频繁重启",
             "title": f"「{plugin.name}」接口在 {self.supervisor.often_minutes} 分钟内重启 {count} 次",
             "text": f"中控台将继续自动重启。连续 {self.supervisor.often_minutes} 分钟无需重启后，提醒自动消失。"
                     f"启动记录：{log_path(plugin)}"}
            for plugin, count in self.supervisor.keeps_stopping()]

    def _supervised(self):
        """An interface was given up on, or is no longer: the bell, the tray and the dots follow."""
        if not self.closed:
            self.update_todo()

    # ---------- plugins ----------
    def _pages(self):
        guide = {panel_guide.PAGE} if self.settings.guide().get("state") == "open" else set()
        return frozenset(self.plugins.page_ids()) | {"todo", "plugins"} | guide

    def _first_page(self):
        return (self.plugins.page_ids() or ["plugins"])[0]

    def _api_plugins_scan(self):
        self.plugins.scan()
        self.supervisor.wake()
        self._alerts_wake.set()

    def _api_plugins_enable(self, payload):
        ident, enabled = payload.get("id"), payload.get("enabled")
        if not isinstance(enabled, bool) or not self.plugins.can_toggle(ident):
            raise ValueError("无法启停此插件")
        with self._lock:
            self.plugins.disabled = self.settings.set_plugin_enabled(ident, enabled)
        self._api_plugins_scan()
        self.todo_last.pop(ident, None)
        self.update_todo()
        self.broadcast_state()
        return {"ok": True}

    def _api_plugins_pick(self, _payload):
        """The page is not told where a chosen file is, so the window asks for it. Waits until the user has chosen."""
        if not self.picking.acquire(blocking=False):
            raise ValueError("文件选择窗口已打开")
        try:
            answer = queue.SimpleQueue()
            self.ui_inbox.put(("pick", answer))
            while not self.closed:
                with suppress(queue.Empty):
                    return {"ok": True, "file": answer.get(timeout=1)}
            return {"ok": True, "file": ""}
        finally:
            self.picking.release()

    def _pick(self, answer):
        chosen = ""
        try:
            chosen = filedialog.askopenfilename(parent=self.root, title="选择插件安装包", filetypes=[("插件安装包", "*.zip")]) or ""
        finally:
            answer.put(str(Path(chosen)) if chosen else "")

    def _api_cli(self, payload):
        """What console_cli.py hands over while this console is open (panel_location.ask_console)."""
        command = payload.get("command")
        if command == "hello":
            return {"ok": True, "version": VERSION, "pid": os.getpid(), "installDir": str(APP_ROOT), "dataDir": str(self.data_root.resolve())}
        if command == "changed":  # it began before this console was open
            self._install_finished()
            done = {"ok": True, "changed": True, "message": field(payload.get("message"), 300)}
        elif command in ("install", "remove"):
            text = lambda key: payload.get(key) if isinstance(payload.get(key), str) else ""
            done = self.installer.carry_out(command, package=text("package"), ident=text("id"), delete_data=payload.get("deleteData") is True)
        else:
            raise ValueError("不支持的命令")
        if done["changed"]:
            self.server.broadcast("plugins", {"message": done["message"]})
        return done

    def leave_word(self):
        """Tell the programs beside it where this console is and how to reach it while it is open."""
        with suppress(OSError):
            publish()
        with suppress(OSError):
            leave_link(self.data_root, self.server.port, self.server.cli_token)

    def _install_finished(self):
        if self.closed:
            return
        self._api_plugins_scan()
        self.todo_last.clear()
        self.update_todo()
        self.broadcast_state()

    # ---------- the「开始使用」page ----------
    def _signed_in(self, ident):
        """Whether the plugin of that step says somebody is signed in: True, False, or None for not known yet."""
        plugin = self.plugins.get(ident)
        if not plugin or "signIn" not in plugin.provides:
            return None
        try:
            status, value = self.plugins.call(ident, "GET", "/sign-in", timeout=5)
        except PluginError:
            return None
        answer = value.get("signedIn") if status == 200 and isinstance(value, dict) else None
        return answer if isinstance(answer, bool) else None

    def _guide_state(self, signed_in):
        return panel_guide.evaluate(self.settings, self.plugins, self.installer.managers(), signed_in)

    def _guide(self):
        """The guide, the managers it and the empty pages tell how to install, and which plugins that was read with."""
        with self._guide_lock:
            state = self._guide_state(self._signed_in)
        mark = ",".join(f"{p.id}:{p.state}" for p in self.plugins.active())
        managers = [{key: m[key] for key in ("id", "name", "homepage", "guide", "package")} for m in self.installer.managers()]
        return {"ok": True, **state, "managers": managers, "plugins": mark}

    def _api_guide(self):
        """While the guide is open the folders are read again, so a manager installed meanwhile is noticed."""
        if self.settings.guide().get("state") == "open":
            self._api_plugins_scan()
        return self._guide()

    def _api_guide_action(self, payload):
        action = payload.get("action")
        if action in ("close", "skip"):
            with self._guide_lock:
                if action == "close":
                    self.settings.set_guide(state="closed")
                else:
                    panel_guide.skip(self.settings, self.installer.managers(), payload.get("id"))
        elif action == "homepage":
            url = next((m["homepage"] for m in self.installer.managers() if m["id"] == payload.get("id")), "")
            if not url:
                raise ValueError("无下载页")
            os.startfile(url)
        else:
            raise ValueError("不支持的操作")
        return self._guide()

    # ---------- what plugins ask for without being looked at ----------
    def _api_plugins_alerts(self, payload):
        """A page knows its plugin's alerts have just changed: ask now instead of at the next turn."""
        plugin = self.plugins.get(payload.get("id"))
        if not plugin or plugin.state != "ok" or plugin.alerts is None:
            raise ValueError("该插件未提供提醒功能")
        self._ask_alerts(plugin.id)
        return {"ok": True}

    def _ask_alerts(self, ident):
        self.ask_alerts.add(ident)
        self._alerts_wake.set()

    def _watch_alerts(self):
        due = {}
        while not self.cancel.is_set():
            self._alerts_wake.clear()
            if self._alerts_reset.is_set():
                self._alerts_reset.clear()
                due.clear()
            delay = ALERT_SECONDS
            try:
                self._read_alerts(due)
                delay = max(0, min(due.values()) - time.monotonic()) if due else None
            except Exception:
                pass  # a plugin's answer must never stop the watching of the others
            self._alerts_wake.wait(delay)

    def _read_alerts(self, due):
        now = time.monotonic()
        asking = {p.id: p for p in self.plugins.active() if p.state == "ok" and p.alerts is not None}
        for ident in list(due):
            if ident not in asking:
                del due[ident]
        dots_changed = todo_changed = False
        for ident in list(self.plugin_alerts):
            if ident not in asking:
                pages, todo = self.plugin_alerts.pop(ident)
                dots_changed |= bool(pages)
                todo_changed |= todo is not None
        for ident, plugin in asking.items():
            if ident in self.ask_alerts:
                self.ask_alerts.discard(ident)
            elif now < due.get(ident, 0):
                continue
            seconds = plugin.alerts.get("seconds", ALERT_SECONDS)
            if self.hidden and not self.supervisor.recovering(ident):
                seconds = max(seconds, 20)
            due[ident] = now + seconds
            found = None
            if self.plugins.health(ident)[0] == "ok":
                try:
                    found = self.plugins.alerts(ident)
                except PluginError:
                    self.plugins.health(ident, fresh=True)  # it may have stopped between the two questions
            if found is None and self.plugins.health(ident)[0] != "ok" and self.supervisor.expects(ident):
                continue  # only being started again: the dots stay as they are
            old_pages, old_todo = self.plugin_alerts.get(ident, ({}, None))
            if found is None:
                self.plugin_alerts.pop(ident, None)
                dots_changed |= bool(old_pages)
                todo_changed |= old_todo is not None  # its entries are gone, so the bell has to be counted again
                continue
            self.plugin_alerts[ident] = (found["pages"], found["todo"])
            dots_changed |= found["pages"] != old_pages
            todo_changed |= found["todo"] != old_todo
        if todo_changed:
            self.update_todo()
        if dots_changed:
            self.broadcast_state()

    # ---------- what one plugin does for the whole console ----------
    def _api_agent_accounts(self):
        """Who「添加 Agent」can hand the request to."""
        plugin = self.plugins.provider("addAgent")
        if not plugin:
            return {"ok": False, "error": "没有插件提供「添加 Agent」", "accounts": []}
        try:
            return {"ok": True, "accounts": agent_accounts(*self.plugins.call(plugin.id, "GET", "/accounts"))}
        except ValueError as err:
            return {"ok": False, "error": f"「{plugin.name}」{err}", "accounts": []}

    def _api_open_agent(self, payload):
        plugin = self.plugins.provider("addAgent")
        if not plugin:
            raise ValueError("没有插件提供「添加 Agent」")
        # Whatever a question of its own (host.addAgent.ask) adds goes along unread.
        status, value = self.plugins.call(plugin.id, "POST", "/agents/open", payload,
                                          timeout=declared_seconds(plugin, "/agents/open") or OPEN_AGENT_SECONDS)
        if status == 200 and isinstance(value, dict) and value.get("ok") is True:
            return {"ok": True}
        raise ValueError(field(value.get("error") if isinstance(value, dict) else "", 300) or "打开窗口失败")

    def tray_items(self):
        """What the tray menu shows for the plugins in use: opening one of their pages, or asking their interface."""
        def action(plugin, item):
            if "page" in item:
                return lambda: self.show_page_from_tray(item["page"])
            return lambda: self._ask_plugin(plugin.id, item["path"], item["label"])
        return [(item["order"], item["label"], action(plugin, item)) for plugin, item in self.plugins.tray_items()]

    def _ask_plugin(self, ident, path, label):
        """Silent when it worked: the plugin's own page shows what is going on."""
        def worker():
            try:
                status, _ = self.plugins.call(ident, "POST", path, {}, timeout=120)
                if status == 200:
                    return
                message = f"{label}失败（HTTP {status}）"
            except PluginError as err:
                message = f"{label}失败：{err}"
            self.server.broadcast("toast", {"message": message})

        threading.Thread(target=worker, name="plugin-action", daemon=True).start()

    def _set_todo(self, count):
        with self._lock:
            changed, self.todo_count = count != self.todo_count, count
        if changed and not self.closed:
            self.ui_inbox.put(("todo", count))

    def update_todo(self):
        """Recount in the background; a request that arrives meanwhile runs once more afterwards."""
        with self._lock:
            self.todo_at = time.monotonic()
            if self.todo_busy:
                self.todo_again = True
                return
            self.todo_busy = True

        def worker():
            while True:
                try:
                    self._api_pending()
                except Exception:
                    pass  # keep the last count; the page itself shows what went wrong
                with self._lock:
                    if not self.todo_again or self.closed:
                        self.todo_busy = False
                        return
                    self.todo_again = False

        threading.Thread(target=worker, name="todo-count", daemon=True).start()

    def _api_ready(self, _payload):
        self.ui_inbox.put(("ready", None))
        return {"ok": True}

    def _api_set_theme(self, payload):
        theme = payload.get("theme")
        if theme not in THEMES:
            raise ValueError("不支持的主题模式")
        with self._lock:
            self.settings.set_theme(theme)
            self.theme = theme
            snap = self.snapshot()
        self.ui_inbox.put(("theme", theme))
        self.server.broadcast("state", snap)
        return {"ok": True, "theme": theme, "state": snap}

    def _api_set_page(self, payload):
        page = payload.get("page")
        if page not in self._pages():
            raise ValueError("无效的页面")
        with self._lock:
            self.active_page = page
        return {"ok": True, "page": page}

    def _api_copy_text(self, payload):
        text = payload.get("text")
        if not isinstance(text, str) or not text:
            raise ValueError("缺少要复制的内容")
        self.ui_inbox.put(("copy", text))
        return {"ok": True}

    # ==================== UI Loop ====================
    def apply_theme(self, theme):
        if theme not in THEMES:
            return
        with self._lock:
            self.theme = theme
        bg, _ = THEME_SURFACES[theme]
        self.root.configure(bg=bg)
        self.webview.apply_theme(theme)
        native_style(self.root, theme)

    def _registry_stamp(self):
        try:
            return self.registry_file.stat().st_mtime_ns
        except OSError:
            return None

    def _read_accounts(self):
        """The shared account registry is written by other tools: read it again when it has changed."""
        stamp = self._registry_stamp()
        if stamp == self.registry_stamp:
            return False
        accounts = read_accounts(self.registry_file)
        with self._lock:
            self.registry_stamp = stamp
            changed, self.accounts = accounts != self.accounts, accounts
        return changed

    def poll(self):
        self.poll_timer = None
        if self.closed:
            return
        changed = self._drain_inbox()
        if not self.hidden and self.window_handle and (front := in_front(self.window_handle)) != self.front:
            self.front = front
            self.server.broadcast("front", {"front": front})

        if time.monotonic() - self.accounts_looked >= (15 if self.hidden else 2):
            self.accounts_looked = time.monotonic()
            changed |= self._read_accounts()

        if self.autorefresh and (self.todo_at is None or time.monotonic() - self.todo_at > PENDING_SECONDS):
            self.update_todo()
        if changed:
            self.broadcast_state()
        if not self.closed:
            self.poll_timer = self.root.after(750 if self.hidden else 200, self.poll)

    def _drain_inbox(self):
        changed = False
        while True:
            try:
                kind, arg = self.ui_inbox.get_nowait()
            except queue.Empty:
                break
            if kind == "ready":
                self.webview.mark_ready()
            elif kind == "theme":
                self.apply_theme(arg)
            elif kind == "todo":
                changed = True
                self.server.broadcast("todo", {"count": arg})
                if self.tray:
                    self.tray.set_count(arg)
            elif kind == "pick":
                self.root.after(1, self._pick, arg)  # not from here: the window goes on being looked after meanwhile
            elif kind == "copy":
                try:
                    self.root.clipboard_clear()
                    self.root.clipboard_append(arg)
                except tk.TclError:
                    pass

        return changed

    def _tray_inbox(self):
        if not self.closed and not self.ui_inbox.empty() and self._drain_inbox():
            self.broadcast_state()

    # ==================== Window & Tray Lifecycle ====================
    def remember_geometry(self):
        try:
            if self.root.state() != "normal":
                return
            x, y = self.root.winfo_x(), self.root.winfo_y()
            w, h = self.root.winfo_width(), self.root.winfo_height()
            # The size it opened with is not the user's choice: a smaller screen may have cut it down.
            if w > 100 and h > 100 and (w, h) != self.opened_size:
                self.opened_size = None
                self.settings.set_geometry(x, y, w, h)
            else:
                self.settings.position(x, y)
        except (OSError, tk.TclError):
            pass

    def hide_to_tray(self):
        if not self.tray or not self.tray.active:
            self.close()
            return
        self.remember_geometry()
        self._hide()
        self.root.withdraw()

    def _hide(self):
        self.hidden = True
        self.front = False
        self.webview.suspend()
        self.supervisor.set_hidden(True)
        self.server.broadcast("front", {"front": False})

    def show_from_tray(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        native_style(self.root, self.theme)
        self._resume()

    def _resume(self):
        self.hidden = False
        self.webview.resume()
        self.supervisor.set_hidden(False)
        self._alerts_reset.set()
        self._alerts_wake.set()
        self.front = bool(self.window_handle and in_front(self.window_handle))
        self.accounts_looked = 0
        self.server.broadcast("resume", self.snapshot())
        if self.poll_timer is not None:
            self.root.after_cancel(self.poll_timer)
        self.poll_timer = self.root.after(0, self.poll)

    def show_page_from_tray(self, page):
        with self._lock:
            self.active_page = page
        self.server.broadcast("navigate", {"page": page})
        self.show_from_tray()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.supervisor.close()
        self._alerts_wake.set()
        with suppress(OSError):
            drop_link(self.data_root)
        if self.poll_timer is not None:
            try:
                self.root.after_cancel(self.poll_timer)
            except tk.TclError:
                pass
        self.poll_timer = None
        if self.size_timer is not None:
            with suppress(tk.TclError):
                self.root.after_cancel(self.size_timer)
            self.size_timer = None
        self.remember_geometry()
        if self.tray:
            self.tray.close()
        destroy_window_icons(self._window_icons)
        self._window_icons = ()
        with suppress(tk.TclError):
            mark_window(self.root, instance_token(self.data_root), False)
        self.webview.close()
        self.server.close()
        self.plugins.close()
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main():
    args = argparse.ArgumentParser(description=TITLE)
    args.add_argument("--version", action="version", version=VERSION)
    args.add_argument("--data-dir", type=Path, default=DATA_ROOT)
    launch = args.add_mutually_exclusive_group()
    launch.add_argument("--background", action="store_true", help="启动后直接驻留托盘")
    launch.add_argument("--no-activate", action="store_true", help="显示窗口而不切换前台")
    options = args.parse_args()
    if options.data_dir == DATA_ROOT and not panel_config.named_data_root():
        args.error("这份没有装过。从源码试跑要用 --data-dir 指明设置目录")  # not the usual one: it may be somebody's real settings
    config = panel_config.load(options.data_dir)
    program_env(options.data_dir)
    high_dpi()
    mutex = instance(options.data_dir, activate_existing=not (options.background or options.no_activate))
    if not mutex:
        return 0
    try:
        root = tk.Tk()
        if options.background or options.no_activate:
            root.withdraw()
        panel = Panel(root, options.data_dir, config=config, background=options.background)
        panel.leave_word()
        panel.tray = TrayIcon(root, instance_token(options.data_dir), APP_ROOT / "assets" / "panel.ico", TITLE,
                              panel.show_from_tray, panel.close,
                              on_todo=lambda: panel.show_page_from_tray("todo"), items=panel.tray_items)
        panel.tray.on_poll = panel._tray_inbox
        if options.background and not panel.tray.window:
            show_without_activation(root)
            panel._resume()
        if options.no_activate:
            show_without_activation(root)
        try:
            root.mainloop()
        finally:
            panel.close()
    finally:
        release_instance(mutex)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
