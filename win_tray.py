"""Native Windows notification-area icon, driven by Tk's message loop."""

import ctypes as ct
from ctypes import wintypes as wt
from queue import Empty, SimpleQueue
from uuid import NAMESPACE_URL, uuid5


TRAY_NOTIFY = 0x8000 + 61
TRAY_SHOW = 0x8000 + 62
WM_CLOSE, WM_NULL, WM_CONTEXTMENU = 0x0010, 0, 0x007B
WM_LBUTTONDBLCLK, WM_RBUTTONUP = 0x0203, 0x0205
NIN_SELECT, NIN_KEYSELECT = 0x0400, 0x0401
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_GUID, NIF_SHOWTIP = 1, 2, 4, 32, 128
ICON_ID = 1
MENU_OPEN, MENU_EXIT, MENU_TODO, MENU_ITEMS = 1, 2, 3, 100  # what plugins declare is numbered from MENU_ITEMS up
TODO_ORDER = 100  # an item with a smaller order goes above「待处理」, the others below it
SM_CXSMICON, SM_CYSMICON = 49, 50
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x0010, 0x0040

WNDPROC = ct.WINFUNCTYPE(ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class GUID(ct.Structure):
    _fields_ = [("bytes", ct.c_ubyte * 16)]


class NotifyData(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("window", wt.HWND), ("icon_id", wt.UINT),
        ("flags", wt.UINT), ("callback", wt.UINT), ("icon", wt.HICON),
        ("tip", wt.WCHAR * 128), ("state", wt.DWORD), ("state_mask", wt.DWORD),
        ("info", wt.WCHAR * 256), ("version", wt.UINT), ("info_title", wt.WCHAR * 64),
        ("info_flags", wt.DWORD), ("guid", GUID), ("balloon_icon", wt.HICON),
    ]


class IconIdentifier(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("window", wt.HWND), ("icon_id", wt.UINT), ("guid", GUID)]


class WindowClass(ct.Structure):
    _fields_ = [
        ("style", wt.UINT), ("proc", WNDPROC), ("class_extra", ct.c_int), ("window_extra", ct.c_int),
        ("module", wt.HINSTANCE), ("icon", wt.HICON), ("cursor", wt.HANDLE),
        ("brush", wt.HBRUSH), ("menu_name", wt.LPCWSTR), ("class_name", wt.LPCWSTR),
    ]


def _api(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


user = ct.WinDLL("user32", use_last_error=True)
shell = ct.WinDLL("shell32", use_last_error=True)
kernel = ct.WinDLL("kernel32", use_last_error=True)
_find = _api(user, "FindWindowW", wt.HWND, wt.LPCWSTR, wt.LPCWSTR)
_post = _api(user, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_reg_msg = _api(user, "RegisterWindowMessageW", wt.UINT, wt.LPCWSTR)
_default_proc = _api(user, "DefWindowProcW", ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_module = _api(kernel, "GetModuleHandleW", wt.HINSTANCE, wt.LPCWSTR)
_register = _api(user, "RegisterClassW", wt.WORD, ct.POINTER(WindowClass))
_unregister = _api(user, "UnregisterClassW", wt.BOOL, wt.LPCWSTR, wt.HINSTANCE)
_create = _api(user, "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
               ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, ct.c_void_p)
_destroy = _api(user, "DestroyWindow", wt.BOOL, wt.HWND)
_load_icon = _api(user, "LoadImageW", wt.HANDLE, wt.HINSTANCE, wt.LPCWSTR, wt.UINT,
                  ct.c_int, ct.c_int, wt.UINT)
_free_icon = _api(user, "DestroyIcon", wt.BOOL, wt.HICON)
_notify = _api(shell, "Shell_NotifyIconW", wt.BOOL, wt.DWORD, ct.POINTER(NotifyData))
_get_icon_rect = _api(shell, "Shell_NotifyIconGetRect", wt.LONG, ct.POINTER(IconIdentifier), ct.POINTER(wt.RECT))
_make_menu = _api(user, "CreatePopupMenu", wt.HMENU)
_append = _api(user, "AppendMenuW", wt.BOOL, wt.HMENU, wt.UINT, ct.c_size_t, wt.LPCWSTR)
_free_menu = _api(user, "DestroyMenu", wt.BOOL, wt.HMENU)
_menu_default = _api(user, "SetMenuDefaultItem", wt.BOOL, wt.HMENU, wt.UINT, wt.UINT)
_menu_track = _api(user, "TrackPopupMenu", wt.UINT, wt.HMENU, wt.UINT, ct.c_int, ct.c_int,
                  ct.c_int, wt.HWND, ct.POINTER(wt.RECT))
_foreground = _api(user, "SetForegroundWindow", wt.BOOL, wt.HWND)
_cursor = _api(user, "GetCursorPos", wt.BOOL, ct.POINTER(wt.POINT))
_metrics = _api(user, "GetSystemMetrics", ct.c_int, ct.c_int)


def tray_class(token):
    return f"AgentConsole.Tray.{token}"


def tray_window(token):
    return _find(tray_class(token), None)


def signal_tray(token, message=TRAY_SHOW):
    hwnd = tray_window(token)
    return bool(hwnd and _post(hwnd, message, 0, 0))


class TrayIcon:
    def __init__(self, root, token, icon_file, title, on_open, on_exit, *, on_todo=None, items=lambda: ()):
        self.root, self.title = root, title
        self.on_open, self.on_exit = on_open, on_exit
        self.on_todo = on_todo
        self.items = items  # -> (order, label, action) for each item the plugins in use declare, asked at every opening
        self.window = self.icon = None
        self.count, self.badge, self.icon_file = 0, None, icon_file
        self.active = self.version4 = self.closed = self.registered = False
        self.retry = self.poll = None
        self.events = SimpleQueue()
        self.on_poll = None
        self.class_name = tray_class(token)
        self.guid = GUID.from_buffer_copy(uuid5(NAMESPACE_URL, self.class_name).bytes_le)
        self.module = _module(None)
        self.taskbar_created = _reg_msg("TaskbarCreated")
        self.proc = WNDPROC(self._window_proc)
        self.icon = self._load(icon_file)
        if not self.icon:
            return
        cls = WindowClass()
        cls.proc, cls.module, cls.class_name = self.proc, self.module, self.class_name
        self.registered = bool(_register(ct.byref(cls)))
        if not self.registered:
            return
        self.window = _create(0, self.class_name, "", 0, 0, 0, 0, 0,
                              None, None, self.module, None)
        if self.window:
            self._register_icon(5)
            self.poll = self.root.after(125, self._poll_events)

    @staticmethod
    def _load(path):
        cx, cy = _metrics(SM_CXSMICON) or 16, _metrics(SM_CYSMICON) or 16
        return (_load_icon(None, str(path), IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
                or _load_icon(None, str(path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE))

    def set_count(self, count):
        """Show how many things wait for the user: a number on the icon, the tip and the menu."""
        if self.closed or count == self.count:
            return
        self.count = count
        old, self.badge = self.badge, None
        if count:
            self.badge = self._load(self.icon_file.parent / "tray" / f"{min(count, 10)}.ico") or None
        if self.active:
            _notify(NIM_MODIFY, ct.byref(self._data()))
        if old:
            _free_icon(old)

    def _data(self):
        item = NotifyData()
        item.size, item.window, item.icon_id = ct.sizeof(item), self.window, ICON_ID
        item.flags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_GUID | NIF_SHOWTIP
        item.callback, item.icon, item.tip = TRAY_NOTIFY, self.badge or self.icon, self.title
        if self.count:
            item.tip = f"{self.title} · {self.count} 件事要你处理"
        item.guid = self.guid
        return item

    def _register_icon(self, retries=3):
        if self.closed or not self.window:
            return
        if self.retry is not None:
            self.root.after_cancel(self.retry)
            self.retry = None
        item = self._data()
        self.active = bool(_notify(NIM_ADD, ct.byref(item)) or _notify(NIM_MODIFY, ct.byref(item)))
        self.version4 = False
        if self.active:
            item.version = 4
            self.version4 = bool(_notify(NIM_SETVERSION, ct.byref(item)))
        elif retries:
            def retry():
                self.retry = None
                self._register_icon(retries - 1)
            self.retry = self.root.after(1000, retry)

    def rect(self):
        """Return the Shell's current icon rectangle, if reported."""
        if not self.active:
            return None
        item = IconIdentifier()
        item.size, item.window, item.icon_id = ct.sizeof(item), self.window, ICON_ID
        item.guid = self.guid
        rect = wt.RECT()
        if _get_icon_rect(ct.byref(item), ct.byref(rect)) == 0:
            return rect.left, rect.top, rect.right, rect.bottom
        return None

    def _window_proc(self, hwnd, message, wparam, lparam):
        # Tk can be inside its own native message pump here. Do not call Tcl
        # from the Win32 callback. Tk's scheduled poll dispatches the events.
        if message == TRAY_SHOW or message == WM_CLOSE:
            if not self.closed:
                self.events.put((self.on_open if message == TRAY_SHOW else self.on_exit, ()))
            return 0
        if self.taskbar_created and message == self.taskbar_created:
            if not self.closed:
                self.active = False
                self.events.put((self._register_icon, ()))
            return 0
        if message == TRAY_NOTIFY:
            event = lparam & 0xFFFF if self.version4 else lparam
            if event in (WM_LBUTTONDBLCLK, NIN_SELECT, NIN_KEYSELECT):
                self.events.put((self.on_open, ()))
            elif event in (WM_CONTEXTMENU, WM_RBUTTONUP):
                x, y = ct.c_short(wparam & 0xFFFF).value, ct.c_short((wparam >> 16) & 0xFFFF).value
                position = (x, y) if self.version4 and (x, y) != (-1, -1) else None
                self.events.put((self._show_menu, (position,)))
            return 0
        return _default_proc(hwnd, message, wparam, lparam)

    def _poll_events(self):
        self.poll = None
        while not self.closed:
            try:
                action, args = self.events.get_nowait()
            except Empty:
                break
            action(*args)
        if not self.closed and self.on_poll:
            self.on_poll()
        if not self.closed:
            self.poll = self.root.after(125, self._poll_events)

    def _show_menu(self, position):
        if self.closed or not self.window:
            return
        menu = _make_menu()
        if not menu:
            return
        try:
            _append(menu, 0, MENU_OPEN, "打开中控台")
            rows = sorted(self.items(), key=lambda row: row[0])
            if self.on_todo:
                above = sum(1 for order, _, _ in rows if order < TODO_ORDER)
                rows.insert(above, (TODO_ORDER, f"待处理（{self.count}）" if self.count else "待处理", self.on_todo))
            actions = {MENU_OPEN: self.on_open, MENU_EXIT: self.on_exit}
            for index, (_, label, action) in enumerate(rows):
                code = MENU_TODO if action is self.on_todo else MENU_ITEMS + index
                actions[code] = action
                _append(menu, 0, code, label.replace("&", "&&"))
            _append(menu, 0x0800, 0, None)
            _append(menu, 0, MENU_EXIT, "退出")
            _menu_default(menu, MENU_OPEN, 0)
            if position is None:
                point = wt.POINT()
                _cursor(ct.byref(point))
                position = (point.x, point.y)
            _foreground(self.window)
            selection = _menu_track(menu, 0x0100 | 0x0080 | 0x0002, *position, 0, self.window, None)
            _post(self.window, WM_NULL, 0, 0)
        finally:
            _free_menu(menu)
        if action := actions.get(selection):
            self.root.after_idle(action)

    def close(self):
        if self.closed:
            return
        self.closed = True
        for timer in (self.retry, self.poll):
            if timer is not None:
                try:
                    self.root.after_cancel(timer)
                except Exception:
                    pass  # An already destroyed Tk still needs Shell cleanup.
        self.retry = self.poll = None
        if self.window:
            if self.active:
                item = self._data()
                _notify(NIM_DELETE, ct.byref(item))
            self.active = False
            _destroy(self.window)
            self.window = None
        if self.registered:
            _unregister(self.class_name, self.module)
            self.registered = False
        for icon in (self.icon, self.badge):
            if icon:
                _free_icon(icon)
        self.icon = self.badge = None
