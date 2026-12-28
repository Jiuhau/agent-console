"""Host the unified Agent Console web UI inside a Tk frame using WebView2."""

import ctypes as ct
from ctypes import wintypes as wt
from datetime import datetime
import os
import sysconfig
import time
import tkinter as tk
from uuid import UUID

from panel_data import APP_ROOT

LOADER_ARCH = {"win-amd64": "x64", "win-arm64": "arm64", "win32": "x86"}
PVOID = ct.c_void_p
HRESULT = ct.c_long
E_NOINTERFACE = -2147467262
E_FAIL = -2147467259
IUNKNOWN = UUID("00000000-0000-0000-c000-000000000046").bytes_le
ole32 = ct.WinDLL("ole32")
ole32.CoInitializeEx.argtypes = (PVOID, wt.DWORD)
ole32.CoInitializeEx.restype = HRESULT
ole32.CoUninitialize.argtypes = ()
ole32.CoUninitialize.restype = None
ole32.CoTaskMemFree.argtypes = (PVOID,)
ole32.CoTaskMemFree.restype = None

THEME_SURFACES = {
    "dark": ("#0b1120", "#cbd5e1"),
    "light": ("#f4f7fb", "#334155"),
}

# COREWEBVIEW2_PROCESS_FAILED_KIND, in the order of the SDK's enum.
PROCESS_KINDS = ("browser-exited", "renderer-exited", "renderer-unresponsive", "frame-renderer-exited",
                 "utility-exited", "sandbox-helper-exited", "gpu-exited", "ppapi-plugin-exited",
                 "ppapi-broker-exited", "unknown-exited")
# ICoreWebView2ProcessFailedEventArgs2: the kind (slot 3) it inherits, then why (4) and the exit code (5).
PROCESS_DETAILS = UUID("4dab9422-46fa-4c3e-a5d2-41d2071d3680").bytes_le
PROCESS_REASONS = ("unexpected", "unresponsive", "terminated", "crashed", "launch-failed", "out-of-memory",
                   "profile-deleted")

RECOVERY_LIMIT = 3       # automatic recoveries allowed within the window below; the next failure stops
RECOVERY_WINDOW = 120    # seconds
RECOVERY_DELAYS_MS = (500, 1500, 3000)
CREATE_TIMEOUT = 60      # seconds for WebView2 to hand over a browser
WATCH_MS = 1000           # how often a shown page is looked after
HIDDEN_WATCH_MS = 2500
WEBVIEW3 = UUID("a0d6df20-3b92-416d-aa0c-437a9c727857").bytes_le
SUSPEND_HANDLER = "00f206a7-9d17-4605-91f6-4e8e4de192e3"
RELOAD_TIMEOUT = 20      # seconds for a reloaded page to report in before the browser is rebuilt
LOG_NAME = "webview.log"
LOG_LIMIT = 64 * 1024    # one older file of the same size is kept beside it


def com_call(obj, slot, result, *args):
    """Call a method from the public WebView2 SDK interface vtable."""
    vtable = ct.cast(obj, ct.POINTER(ct.POINTER(PVOID))).contents
    arg_types, values = zip(*args) if args else ((), ())
    return ct.WINFUNCTYPE(result, PVOID, *arg_types)(vtable[slot])(obj, *values)


def checked(result):
    if result < 0:
        raise OSError(f"WebView2 HRESULT 0x{result & 0xffffffff:08X}")


class Callback:
    """Four-method COM callback, kept alive while native code owns a reference."""

    live = {}

    def __init__(self, iid, types, invoke):
        interface_id = UUID(iid).bytes_le
        self.refs = 1

        def query(_, guid, out):
            matches = ct.string_at(guid, 16) in (IUNKNOWN, interface_id)
            out[0] = self.address if matches else None
            if matches:
                self.refs += 1
            return 0 if matches else E_NOINTERFACE

        def add_ref(_):
            self.refs += 1
            return self.refs

        def release(_):
            return self.release()

        def call(_, *args):
            try:
                invoke(*args)
            except (OSError, ValueError):
                return E_FAIL
            return 0

        self.methods = (
            ct.WINFUNCTYPE(HRESULT, PVOID, PVOID, ct.POINTER(PVOID))(query),
            ct.WINFUNCTYPE(wt.ULONG, PVOID)(add_ref),
            ct.WINFUNCTYPE(wt.ULONG, PVOID)(release),
            ct.WINFUNCTYPE(HRESULT, PVOID, *types)(call),
        )
        self.vtable = (PVOID * 4)(*(ct.cast(method, PVOID).value for method in self.methods))
        self.interface = PVOID(ct.addressof(self.vtable))
        self.address = ct.addressof(self.interface)
        self.live[self.address] = self

    def release(self):
        self.refs -= 1
        if not self.refs:
            del self.live[self.address]
        return self.refs


class WebView:
    """Own the WebView2 COM controller on Tk's UI thread."""

    def __init__(self, hwnd, url, allowed_origin, cache):
        self.hwnd = hwnd
        self.url = url
        self.allowed_origin = allowed_origin
        self.controller = self.browser = None
        self.error = None
        self.failures = []  # (kind, detail) reported by WebView2 and not yet dealt with
        self.closed = self.com_initialized = False
        self.loader = None

        try:
            arch = LOADER_ARCH.get(sysconfig.get_platform())
            if not arch:
                raise OSError("Unsupported Python architecture")
            dll = APP_ROOT / "assets" / "webview2" / arch / "WebView2Loader.dll"
            self.loader = ct.WinDLL(str(dll))
            checked(ole32.CoInitializeEx(None, 2))  # COINIT_APARTMENTTHREADED
            self.com_initialized = True
            create = self.loader.CreateCoreWebView2EnvironmentWithOptions
            create.argtypes = (wt.LPCWSTR, wt.LPCWSTR, PVOID, PVOID)
            create.restype = HRESULT
            callback = Callback("4e8a3389-c9d8-4bd2-b6b5-124fee6cc14d",
                                (HRESULT, PVOID), self.environment_created)
            try:
                checked(create(None, str(cache.resolve()), None, callback.address))
            finally:
                callback.release()
        except OSError as error:
            self.error = error

    def environment_created(self, result, environment):
        if self.closed:
            return
        callback = Callback("6c4819f3-c9b7-4260-8127-c9f5bde7f68c",
                            (HRESULT, PVOID), self.controller_created)
        try:
            checked(result)
            checked(com_call(environment, 3, HRESULT, (wt.HWND, self.hwnd), (PVOID, callback.address)))
        except OSError as error:
            self.error = error
        finally:
            callback.release()

    def controller_created(self, result, controller):
        if self.closed:
            if controller:
                com_call(controller, 24, HRESULT)  # Close
            return
        try:
            checked(result)
            com_call(controller, 1, wt.ULONG)  # AddRef borrowed callback argument
            self.controller = controller
            self.set_visible(False)
            browser = PVOID()
            checked(com_call(controller, 25, HRESULT, (ct.POINTER(PVOID), ct.byref(browser))))
            self.browser = browser
            self.configure_browser()
            self.navigate()
        except OSError as error:
            self.error = error

    def configure_browser(self):
        settings = PVOID()
        checked(com_call(self.browser, 3, HRESULT, (ct.POINTER(PVOID), ct.byref(settings))))
        try:
            # Web messages, status bar, DevTools, default context menus, host objects.
            for slot in (6, 10, 12, 14, 16):
                checked(com_call(settings, slot, HRESULT, (wt.BOOL, False)))
        finally:
            com_call(settings, 2, wt.ULONG)  # Release
        self.add_handler(7, "9adbe429-f36d-432b-9ddc-f8881fbd76e3", self.navigation_starting)
        self.add_handler(44, "d4c185fe-c81c-4989-97af-2d3fa7ab5651", self.new_window_requested)
        self.add_handler(25, "79e0aea4-990b-42d9-aa1d-0fcc2e5bc7f1", self.process_failed)

    def add_handler(self, slot, iid, handler):
        callback = Callback(iid, (PVOID, PVOID), handler)
        token = ct.c_int64()
        try:
            checked(com_call(self.browser, slot, HRESULT, (PVOID, callback.address),
                             (ct.POINTER(ct.c_int64), ct.byref(token))))
        finally:
            callback.release()

    def navigation_starting(self, _, args):
        uri = PVOID()
        checked(com_call(args, 3, HRESULT, (ct.POINTER(PVOID), ct.byref(uri))))
        try:
            target = ct.wstring_at(uri)
            if not target.startswith(self.allowed_origin):
                checked(com_call(args, 8, HRESULT, (wt.BOOL, True)))  # put_Cancel
        finally:
            ole32.CoTaskMemFree(uri)

    def new_window_requested(self, _, args):
        checked(com_call(args, 6, HRESULT, (wt.BOOL, True)))  # put_Handled

    def process_failed(self, _, args):
        """Only note it: this runs inside WebView2's call, where nothing may be torn down or call into Tk."""
        if self.closed:
            return
        kind = ct.c_int()
        checked(com_call(args, 3, HRESULT, (ct.POINTER(ct.c_int), ct.byref(kind))))
        name = PROCESS_KINDS[kind.value] if 0 <= kind.value < len(PROCESS_KINDS) else f"kind-{kind.value}"
        self.failures.append((name, self.failure_detail(args)))

    def failure_detail(self, args):
        details = PVOID()
        if com_call(args, 0, HRESULT, (ct.c_char_p, PROCESS_DETAILS),
                    (ct.POINTER(PVOID), ct.byref(details))) < 0:  # QueryInterface: an older runtime
            return ""
        try:
            reason, code = ct.c_int(-1), ct.c_int()
            com_call(details, 4, HRESULT, (ct.POINTER(ct.c_int), ct.byref(reason)))
            com_call(details, 5, HRESULT, (ct.POINTER(ct.c_int), ct.byref(code)))
        finally:
            com_call(details, 2, wt.ULONG)  # Release
        why = PROCESS_REASONS[reason.value] if 0 <= reason.value < len(PROCESS_REASONS) else reason.value
        return f"reason={why} code=0x{code.value & 0xffffffff:08X}"

    def navigate(self):
        checked(com_call(self.browser, 5, HRESULT, (wt.LPCWSTR, self.url)))

    def _suspension_call(self, slot, *args):
        # WebView2.h: ICoreWebView2_3 adds TrySuspend (68), Resume (69).
        if not self.browser:
            return False
        interface = PVOID()
        try:
            checked(com_call(self.browser, 0, HRESULT, (ct.c_char_p, WEBVIEW3),
                             (ct.POINTER(PVOID), ct.byref(interface))))
            try:
                checked(com_call(interface, slot, HRESULT, *args))
                return True
            finally:
                com_call(interface, 2, wt.ULONG)
        except (OSError, ValueError, ct.ArgumentError):
            return False

    def try_suspend(self, completed=lambda success: None):
        callback = Callback(SUSPEND_HANDLER, (HRESULT, wt.BOOL),
                            lambda error, result: completed(error >= 0 and bool(result)))
        try:
            return self._suspension_call(68, (PVOID, callback.address))
        finally:
            callback.release()

    def resume(self):
        return self._suspension_call(69)

    def set_visible(self, visible):
        if self.controller:
            checked(com_call(self.controller, 4, HRESULT, (wt.BOOL, visible)))

    def resize(self, width, height):
        if self.controller:
            com_call(self.controller, 6, HRESULT, (wt.RECT, wt.RECT(0, 0, max(1, width), max(1, height))))
            com_call(self.controller, 23, HRESULT)  # NotifyParentWindowPositionChanged

    def close(self):
        self.closed = True
        if self.controller:
            com_call(self.controller, 24, HRESULT)  # Close unsubscribes event handlers.
        if self.browser:
            com_call(self.browser, 2, wt.ULONG)
            self.browser = None
        if self.controller:
            com_call(self.controller, 2, wt.ULONG)
            self.controller = None
        if self.com_initialized:
            self.com_initialized = False
            ole32.CoUninitialize()


class WebViewHost(tk.Frame):
    """Full-window WebView2 container with theme-matched backdrop and readiness reveal.

    A browser or page process that dies is brought back here; after too many in a short time the
    message and a retry button take its place.
    """

    def __init__(self, parent, state_dir, url, allowed_origin, *, theme="dark", auto_init=True):
        bg, fg = THEME_SURFACES.get(theme, THEME_SURFACES["dark"])
        super().__init__(parent, bg=bg)
        self.url = url
        self.allowed_origin = allowed_origin
        self.cache = state_dir / "webview2"
        self.log_path = state_dir / LOG_NAME
        self.view = None
        self.timer = None
        self.hidden = self.suspended = False
        self._suspending = None
        self.revealed = False
        self.ready_signaled = False
        self.recovering = None  # what is being done about a failure, until the page reports in again
        self.failed_at = []
        self._polls = 0
        self._deadline = 0.0
        self.host = tk.Frame(self, bg=bg)
        self.host.bind("<Configure>", self.resize)
        self.message = tk.Label(self, bg=bg, fg=fg, justify="center",
                                text="正在加载 Agent 中控台…", font=("Microsoft YaHei UI", 11))
        self.message.place(relx=.5, rely=.46, anchor="center")
        self.retry_button = tk.Button(self, text="重试", command=self.retry, font=("Microsoft YaHei UI", 11),
                                      bg=bg, fg=fg, activebackground=bg, activeforeground=fg,
                                      relief="solid", borderwidth=1, padx=24, pady=4, cursor="hand2")
        self.bind("<Destroy>", self.close)
        if auto_init:
            self.timer = self.after(20, self.start)

    def apply_theme(self, theme):
        bg, fg = THEME_SURFACES.get(theme, THEME_SURFACES["dark"])
        self.configure(bg=bg)
        self.host.configure(bg=bg)
        self.message.configure(bg=bg, fg=fg)
        self.retry_button.configure(bg=bg, fg=fg, activebackground=bg, activeforeground=fg)

    def start(self):
        self._cancel_timer()
        if self.view is None:
            self.ready_signaled = False
            self._polls = 0
            self._deadline = time.monotonic() + CREATE_TIMEOUT
            self.host.place(relwidth=1, relheight=1)
            self.update_idletasks()
            self.view = WebView(self.host.winfo_id(), self.url, self.allowed_origin, self.cache)
            self.message.lift()
        self._poll_ready()

    def mark_ready(self):
        self.ready_signaled = True
        view = self.view
        if view and view.browser and not view.error and not view.failures:
            if self.recovering:
                self._log(f"recovered {self.recovering}")
                self.recovering = None
            self._reveal()
            self._schedule_watch()

    def _schedule_watch(self):
        self._cancel_timer()
        delay = HIDDEN_WATCH_MS if self.hidden else WATCH_MS
        self.timer = self.after(delay if self.revealed and not self.recovering else 80, self._poll_ready)

    def suspend(self):
        self.hidden = True
        if self.revealed and not self.recovering:
            self._schedule_watch()
        view = self.view
        if not view or not view.controller or self.suspended or self._suspending:
            return
        try:
            view.set_visible(False)
            attempt = self._suspending = object()

            def completed(success):
                # A late completion must not override a later show or rebuild.
                if self._suspending is attempt:
                    self._suspending = None
                    self.suspended = success

            if not view.try_suspend(completed):
                self._suspending = None
        except OSError:
            self._suspending = None

    def resume(self):
        self.hidden = self.suspended = False
        self._suspending = None
        if self.view:
            self.view.resume()
            if self.revealed:
                self._reveal()
                self._schedule_watch()
            else:
                self.resize()

    def _reveal(self):
        if not self.view or self.view.error:
            return
        if self.hidden:
            self.suspend()
        else:
            try:
                self.view.set_visible(True)
            except OSError:
                return  # the browser just went away; its report is on the way
        self.revealed = True
        self.message.place_forget()
        self.host.place(relwidth=1, relheight=1)
        self.resize()

    def _poll_ready(self):
        """Reveal the page once it can be shown, then keep watching it for as long as it lives."""
        self.timer = None
        view = self.view
        if not view:
            return
        if view.failures:
            self._process_failed(view)
        elif view.error:
            self._recover("rebuild", f"start-failed {view.error}")
        elif self.recovering == "reload" and time.monotonic() > self._deadline:
            self._recover("rebuild", "reload-timeout")  # a hung page does not take a reload
        elif not self.revealed:
            self._polls += 1
            if view.browser and (self.ready_signaled or self._polls >= 25):
                self._reveal()
            elif view.browser:
                self.resize()
            elif time.monotonic() > self._deadline:
                self._recover("rebuild", "start-timeout")
        if self.view and self.timer is None:
            self._schedule_watch()

    def _process_failed(self, view):
        failures, view.failures = view.failures, []
        for kind, detail in failures:
            self._log(f"{kind} {detail}".rstrip())
        kinds = {kind for kind, _ in failures}
        if "browser-exited" in kinds:
            self._recover("rebuild")
        elif "renderer-exited" in kinds:
            self._recover("reload")
        elif "renderer-unresponsive" in kinds:
            # Reported again while the reload has not come through: the page is past reloading.
            self._recover("rebuild" if self.recovering == "reload" else "reload")
        # The browser replaces its other helper processes by itself.

    def _recover(self, action, failure=None):
        if failure:
            self._log(failure)
        now = time.monotonic()
        self.failed_at = [at for at in self.failed_at if now - at < RECOVERY_WINDOW]
        if len(self.failed_at) >= RECOVERY_LIMIT:
            self._give_up(failure)
            return
        self.failed_at.append(now)
        self.recovering = action
        self.ready_signaled = False
        if action == "reload":
            self._deadline = now + RELOAD_TIMEOUT
            if self.hidden:
                self._suspending = None
                self.suspended = False
                self.view.resume()
            try:
                self.view.navigate()
                return
            except OSError:
                self.recovering = "rebuild"
        self._teardown("界面出了问题，正在恢复…")
        self.timer = self.after(RECOVERY_DELAYS_MS[len(self.failed_at) - 1], self.start)

    def _give_up(self, failure):
        self._log("gave-up")
        self.recovering = None
        if failure and failure.startswith("start-"):
            text = "暂时无法启动 Agent 中控台界面。\n请检查本机 Edge WebView2 Runtime 是否可用，然后点「重试」。"
        else:
            text = ("中控台界面连续出错，已停止自动恢复。\n点「重试」再开一次；"
                    "还不行就在托盘图标上右键退出，再重新打开。")
        self._teardown(f"{text}\n记录在 {self.log_path}")
        self.retry_button.place(relx=.5, rely=.46, y=64, anchor="center")

    def retry(self):
        self._log("retry")
        self.failed_at = []
        self.recovering = "rebuild"
        self.retry_button.place_forget()
        self.message.configure(text="正在加载 Agent 中控台…")
        self.start()

    def _teardown(self, text):
        self._suspending = None
        self.suspended = False
        view, self.view = self.view, None
        self.revealed = False
        self.host.place_forget()
        self.message.configure(text=text, wraplength=max(360, self.winfo_width() - 80))
        self.message.place(relx=.5, rely=.46, anchor="center")
        if view:
            view.close()

    def _log(self, text):
        try:
            if self.log_path.exists() and self.log_path.stat().st_size >= LOG_LIMIT:
                os.replace(self.log_path, self.log_path.with_name(LOG_NAME + ".1"))
            with open(self.log_path, "a", encoding="utf-8") as log:
                log.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text[:300]}\n")
        except OSError:
            pass  # a log that cannot be written must not stop the recovery

    def resize(self, _=None):
        if self.view:
            self.view.resize(self.host.winfo_width(), self.host.winfo_height())

    def _cancel_timer(self):
        if self.timer is not None:
            try:
                self.after_cancel(self.timer)
            except tk.TclError:
                pass
            self.timer = None

    def close(self, event=None):
        if event is not None and event.widget is not self:
            return
        self._cancel_timer()
        self._suspending = None
        self.suspended = False
        if self.view:
            self.view.close()
            self.view = None
