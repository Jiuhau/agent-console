"""The desktop shell itself: settings, the shared accounts, the window, the tray and its web interface."""
import isolation  # first of all

import ctypes
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

import panel_location
from panel_data import Settings, read_accounts, write_json

ROOT = Path(__file__).resolve().parents[1]
_spec = spec_from_loader("agent_panel", SourceFileLoader("agent_panel", str(ROOT / "agent_panel.pyw")))
panel = module_from_spec(_spec)
_spec.loader.exec_module(panel)
ICON = '<svg width="16" height="16" viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="7"/></svg>'


def http_json(url, *, token=None, data=None):
    headers = {}
    if token is not None:
        headers["X-Console-Token"] = token
    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=body, headers=headers, method="POST" if data is not None else "GET")
    with urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


class OwnFiles(unittest.TestCase):
    def test_accounts_come_from_the_registry_and_are_told_apart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "registry.json"
            self.assertEqual(read_accounts(path), [])
            write_json(path, {"clients": [{"id": "claude", "label": "Claude"}], "accounts": [
                {"id": "b", "client": "claude", "command": "cc2", "label": "Claude 二号", "dispatch": "off"},
                {"id": "a", "client": "other", "label": "备用"}, {"id": "no-client"}, "junk"]})
            self.assertEqual(read_accounts(path), [
                {"id": "b", "client": "claude", "vendor": "Claude", "label": "Claude · cc2", "command": "cc2"},
                {"id": "a", "client": "other", "vendor": "other", "label": "other · 备用", "command": "备用"}])
            write_json(path, {"clients": [], "accounts": [{"id": i, "client": c} for i, c in
                       (("n", "new-one"), ("k", "kimi"), ("c2", "claude"), ("c1", "claude"), ("g", "agy"), ("m", "another"), ("x", "codex"))]})
            self.assertEqual([a["id"] for a in read_accounts(path)], ["x", "c2", "c1", "g", "k", "n", "m"])

    def test_settings_reopen_and_leave_what_is_not_theirs(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            write_json(data / "settings.json", {"order": ["b", "a"]})  # written by an older console, read by a plugin
            settings = Settings(data)
            self.assertEqual(settings.theme(), "dark")
            settings.set_theme("light")
            settings.set_geometry(-1100, 150, 1220, 780)
            reloaded = Settings(data)
            self.assertEqual(reloaded.theme(), "light")
            self.assertEqual(reloaded.value["position"], [-1100, 150])
            self.assertEqual(reloaded.window_size(), (1220, 780))
            self.assertEqual(reloaded.value["order"], ["b", "a"])

    def test_panel_ico_contains_all_high_dpi_png_frames(self):
        ico_path = Path(__file__).resolve().parents[1] / "assets" / "panel.ico"
        raw = ico_path.read_bytes()
        reserved, icon_type, count = struct.unpack_from("<HHH", raw, 0)
        self.assertEqual((reserved, icon_type), (0, 1))
        expected = [16, 20, 24, 32, 48, 64, 128, 256]
        self.assertEqual(count, len(expected))
        found = []
        for idx in range(count):
            w, h, _, _, _, _, size, offset = struct.unpack_from("<BBBBHHII", raw, 6 + idx * 16)
            dim = 256 if w == 0 else w
            self.assertEqual(dim, 256 if h == 0 else h)
            frame = raw[offset:offset + size]
            self.assertTrue(frame.startswith(b"\x89PNG\r\n\x1a\n"))
            png_w, png_h = struct.unpack_from(">II", frame, 16)
            self.assertEqual((png_w, png_h), (dim, dim))
            found.append(dim)
        self.assertEqual(found, expected)


class DesktopAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        panel.high_dpi()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.root = tk.Tk()
        self.root.withdraw()
        isolation.stay_behind(self.root)
        self.addCleanup(self.destroy)
        self.registry = self.state / "registry.json"
        write_json(self.registry, {"clients": [], "accounts": [{"id": "one", "client": "codex"}]})
        write_json(self.state / "settings.json", {"guide": {"state": "closed"}})
        self.views = []

    def make_panel(self, **kwargs):
        kwargs.setdefault("autorefresh", False)
        kwargs.setdefault("start_webview", False)
        kwargs.setdefault("registry_file", self.registry)
        view = panel.Panel(self.root, self.state, **kwargs)
        self.views.append(view)
        return view

    def plugin(self, ident, **extra):
        write_json(self.state / "plugins" / ident / "plugin.json", {"id": ident, "name": ident, "version": "1", "apiVersion": 1, **extra})

    def destroy(self):
        for view in self.views:
            view.close()
        self.views.clear()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def test_rename_title_and_dwm_theme_sync(self):
        self.assertEqual(panel.TITLE, "Agent 中控台")
        self.assertEqual(dict(panel.dwm_attributes("dark"))[20], 1)
        self.assertEqual(dict(panel.dwm_attributes("light"))[20], 0)
        view = self.make_panel()
        self.assertEqual(self.root.title(), "Agent 中控台")
        self.assertEqual(view.theme, "dark")

        status, body = http_json(view.server.origin + "api/theme", token=view.server.token, data={"theme": "light"})
        self.assertEqual(status, 200)
        self.assertEqual(body["theme"], "light")
        self.assertEqual(Settings(self.state).theme(), "light")
        with patch.object(panel, "native_style") as styled:
            view.poll()
            styled.assert_called_with(self.root, "light")
        self.assertEqual(self.root.cget("bg"), panel.THEME_SURFACES["light"][0])

    def test_the_page_is_told_when_the_window_is_no_longer_in_front(self):
        """It stops its animations then, so nothing is drawn for nobody. Its data goes on being refreshed."""
        with patch.object(panel, "in_front", return_value=True):
            view = self.make_panel()
            self.assertTrue(view.snapshot()["front"])
            with patch.object(view.server, "broadcast") as said:
                view.poll()
            self.assertEqual([call.args for call in said.call_args_list if call.args[0] == "front"], [])

        for front in (False, True):
            with self.subTest(front=front), patch.object(panel, "in_front", return_value=front):
                with patch.object(view.server, "broadcast") as said:
                    view.poll()
                self.assertIn(("front", {"front": front}), [call.args for call in said.call_args_list])
                self.assertEqual(view.snapshot()["front"], front)
                with patch.object(view.server, "broadcast") as again:  # only when it changes
                    view.poll()
                self.assertEqual([call.args for call in again.call_args_list if call.args[0] == "front"], [])

    def test_a_new_frame_does_not_take_the_focus(self):
        self.make_panel()
        self.root.update_idletasks()
        with patch.object(ctypes.windll.user32, "SetWindowPos") as placed:
            panel.native_style(self.root, "light")
        flags = placed.call_args.args[-1]
        self.assertTrue(flags & 0x20, "SWP_FRAMECHANGED")
        self.assertTrue(flags & 0x10, "SWP_NOACTIVATE: without it even a hidden window becomes the active one")

    def test_loopback_auth_and_local_assets(self):
        view = self.make_panel()
        with self.assertRaises(HTTPError) as ctx:
            http_json(view.server.origin + "api/state")
        self.assertEqual(ctx.exception.code, 403)
        with self.assertRaises(HTTPError) as ctx:
            urlopen(view.server.origin + "ui/../agent_panel.pyw", timeout=5)
        self.assertEqual(ctx.exception.code, 404)

        for brand in ("codex", "claude", "agy", "kimi", "pi"):
            with urlopen(f"{view.server.origin}assets/{brand}.png", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(resp.read(8).startswith(b"\x89PNG"))

        with urlopen(view.server.entry_url, timeout=5) as resp:
            html = resp.read().decode("utf-8")
            self.assertIn("Agent 中控台", html)

    def test_the_first_page_is_the_first_in_navigation_and_the_tray_shows_what_plugins_declare(self):
        import win_tray

        page = lambda ident, order: {"id": ident, "title": ident, "icon": ICON, "order": order}
        self.plugin("late", pages=[page("late", 90)], tray=[{"label": "晚的 & 页", "order": 300, "page": "late"}])
        self.plugin("early", pages=[page("second", 60), page("early", 5)],
                    tray=[{"label": "早的页", "order": 10, "page": "second"}, {"label": "刷新", "order": 200, "path": "/again"}],
                    api={"url": "http://127.0.0.1:9", "tokenFile": "token"})
        view = self.make_panel()
        self.assertEqual(view.active_page, "early")

        tray = win_tray.TrayIcon(self.root, panel.instance_token(self.state), panel.APP_ROOT / "assets" / "panel.ico", panel.TITLE,
                                 view.show_from_tray, view.close, on_todo=lambda: view.show_page_from_tray("todo"), items=view.tray_items)
        self.addCleanup(tray.close)
        view.tray = tray

        def choose(label):
            """Open the menu and pick this line; what the menu showed."""
            with (patch.object(view, "show_from_tray") as show, patch.object(win_tray, "_append") as append,
                  patch.object(win_tray, "_foreground"),
                  patch.object(win_tray, "_menu_track", side_effect=lambda *_: next(
                      (c.args[2] for c in append.call_args_list if c.args[3] == label), 0))):
                tray._show_menu((0, 0))
                self.root.update_idletasks()
            return [c.args[3] for c in append.call_args_list], show.call_count

        shown, opened = choose("早的页")
        self.assertEqual(shown, ["打开中控台", "早的页", "待处理", "刷新", "晚的 && 页", None, "退出"])
        self.assertEqual((opened, view.active_page), (1, "second"))
        choose("待处理")
        self.assertEqual(view.active_page, "todo")
        with patch.object(view, "_ask_plugin") as asked:
            choose("刷新")
        asked.assert_called_once_with("early", "/again", "刷新")

        # The number of things waiting shows on the icon, its tip and the menu, and goes away again.
        with patch.object(win_tray, "_notify", wraps=win_tray._notify) as notify:
            tray.set_count(12)
            self.assertEqual(tray._data().tip, f"{panel.TITLE} · 12 件事要你处理")
            self.assertEqual(tray._data().icon, tray.badge)
            self.assertTrue(tray.badge)
            self.assertEqual(notify.call_count, 1 if tray.active else 0)
        self.assertIn("待处理（12）", choose("")[0])
        tray.set_count(0)
        self.assertEqual((tray._data().tip, tray._data().icon), (panel.TITLE, tray.icon))

        view.plugins.disabled = {"early", "late"}
        view.plugins.scan()
        self.assertEqual(choose("")[0], ["打开中控台", "待处理", None, "退出"])

        # Switching pages must keep window size and position stable.
        before = self.root.geometry()
        for name in ("plugins", "todo"):
            http_json(view.server.origin + "api/page", token=view.server.token, data={"page": name})
            self.root.update_idletasks()
            self.assertEqual(self.root.geometry(), before)

    def test_the_size_the_user_leaves_is_kept_without_closing_and_comes_back(self):
        def settle(ready, seconds=4):
            until = time.monotonic() + seconds
            while not ready() and time.monotonic() < until:
                self.root.update()
                time.sleep(.01)
            return ready()
        saved = lambda: Settings(self.state).window_size()
        l, t, r, b = panel.work_area()
        wide, tall = r - l - 120, b - t - 100  # nearly the whole screen: more than a new console would take
        with patch.object(panel, "SIZE_SETTLE_MS", 120):
            view = self.make_panel()
            self.root.deiconify()
            opened = view.opened_size
            settle(lambda: "position" in Settings(self.state).value)
            self.assertIsNone(saved())  # the size it opened with is nobody's choice
            self.root.geometry(f"{wide}x{tall}+{l + 20}+{t + 10}")
            self.assertTrue(settle(lambda: saved() == (wide, tall)), saved())  # still open: a reinstall ends it right here
            self.root.geometry(f"{opened[0]}x{opened[1]}")
            self.assertTrue(settle(lambda: saved() == opened), saved())  # back to the first size is a choice too
            self.root.geometry(f"{wide}x{tall}+{l + 20}+{t + 10}")
            self.assertTrue(settle(lambda: saved() == (wide, tall)), saved())
        again = panel.window_place(saved(), Settings(self.state).value["position"], (l, t, r, b), ctypes.windll.user32.GetDpiForSystem() / 96)
        self.assertEqual(again[:4], (wide, tall, l + 20, t + 10))

    def test_where_the_window_opens(self):
        screen, small = (0, 0, 2560, 1400), (0, 0, 1280, 700)
        place = lambda *args, dpi=1.5: panel.window_place(*args, dpi)[:4]
        self.assertEqual(place(None, None, screen), (1770, 1140, 395, 130))  # 1180 x 760 at 150%
        self.assertEqual(place((2500, 1340), (20, 10), screen), (2500, 1340, 20, 10))
        self.assertEqual(place((1500, 1354), (-12, 0), screen), (1500, 1354, -12, 0))  # pushed against the left edge
        self.assertEqual(place((1770, 1140), (2000, 900), screen), (1770, 1140, 778, 214))  # brought back onto the screen
        self.assertEqual(place((2500, 1340), (20, 10), small)[:2], (1280, 654))

    def test_a_smaller_screen_does_not_change_the_size_that_was_saved(self):
        Settings(self.state).set_geometry(10, 10, 5000, 4000)
        view = self.make_panel()
        self.root.deiconify()
        self.root.update()
        view.remember_geometry()
        self.assertEqual(Settings(self.state).window_size(), (5000, 4000))

    def test_native_tray_close_hides_and_reopen_restores_the_same_window(self):
        from win_tray import TrayIcon, signal_tray, tray_window
        view = self.make_panel()
        token = panel.instance_token(self.state)
        tray = TrayIcon(self.root, token, panel.APP_ROOT / "assets" / "panel.ico", panel.TITLE,
                        view.show_from_tray, view.close)
        self.addCleanup(tray.close)
        view.tray = tray
        self.assertTrue(tray.active, "Windows notification area did not register the icon")
        self.assertEqual(tray_window(token), tray.window)
        self.root.deiconify()
        self.root.update()
        view.hide_to_tray()
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertFalse(view.cancel.is_set())
        self.assertTrue(signal_tray(token))
        until = time.monotonic() + 1
        while self.root.state() != "normal" and time.monotonic() < until:
            self.root.update()
            time.sleep(.01)
        self.assertEqual(self.root.state(), "normal")
        view.close()
        self.assertFalse(tray_window(token))

    def test_a_changed_account_registry_reaches_the_page_without_a_restart(self):
        view = self.make_panel()
        self.assertEqual([a["id"] for a in http_json(view.server.origin + "api/state", token=view.server.token)[1]["accounts"]], ["one"])
        sent = []
        view.server.broadcast = lambda event, data: sent.append((event, [a["id"] for a in data["accounts"]]))
        write_json(self.registry, {"clients": [], "accounts": [{"id": "one", "client": "codex"}, {"id": "two", "client": "codex"}]})
        end = time.monotonic() + 4
        while not sent and time.monotonic() < end:
            self.root.update()
            time.sleep(.01)
        self.assertEqual(sent, [("state", ["one", "two"])])

    def test_win32_icon_binding(self):
        self.assertEqual(len(self.make_panel()._window_icons), 2)

    def package(self, name="x.zip", **extra):
        path = self.state / name
        with zipfile.ZipFile(path, "w") as out:
            out.writestr("plugin.json", json.dumps({"id": "demo", "name": "示例", "version": "1", "apiVersion": 1, **extra}))
        return path

    def turning(self, view, call):
        """Do something that waits for the window, while the window goes on."""
        box = []
        thread = threading.Thread(target=lambda: box.append(call()), daemon=True)
        thread.start()
        deadline = time.monotonic() + 30
        while thread.is_alive() and time.monotonic() < deadline:
            view.root.update()
            time.sleep(0.02)
        return box[0]

    def test_the_command_line_is_carried_out_by_the_open_console_and_its_page_follows(self):
        path = self.package()
        view = self.make_panel()
        events = []
        view.server.broadcast = lambda event, payload: events.append((event, payload))
        mutex = panel.instance(self.state, activate_existing=False)
        env = {**os.environ, "AGENT_CONSOLE_DATA_DIR": str(self.state), "AGENT_CONSOLE_FIXED_ROOT": str(self.state / "local")}

        def cli(*args):
            done = subprocess.run([sys.executable, str(ROOT / "console_cli.py"), *args, "--json"], capture_output=True, env=env, timeout=30)
            return done.returncode, json.loads(done.stdout)

        try:
            with patch.dict(os.environ, env):
                view.leave_word()
            self.assertFalse((self.state / "local").exists())  # one run from its source does not say it is the installed one
            code, done = self.turning(view, lambda: cli("plugin", "install", str(path)))
            self.assertEqual((code, done["changed"], done["next"]), (0, True, []), done)
            self.assertEqual((view.plugins.get("demo").version, view.installer.last["seq"]), ("1", 1))  # done in here, not over there
            self.assertIn(("plugins", {"message": "「示例」已安装"}), events)
            self.assertTrue(cli("plugin", "list")[1]["running"])
            self.assertTrue(self.turning(view, lambda: cli("plugin", "remove", "demo"))[1]["changed"])
            self.assertIsNone(view.plugins.get("demo"))
            # A console that does not answer (an older one) does not stand in the way, and is mentioned.
            (self.state / panel_location.LINK).unlink()
            code, done = cli("plugin", "install", str(path))
            self.assertEqual((code, "旧版" in done["next"][0]), (0, True), done)
        finally:
            panel.release_instance(mutex)
        view.leave_word()
        view.close()
        self.assertFalse((self.state / panel_location.LINK).exists())

    def test_the_command_line_token_opens_nothing_else(self):
        view = self.make_panel()
        for path, token in (("api/plugins/apply", view.server.cli_token), ("api/cli", view.server.token), ("api/cli", "guess")):
            with self.subTest(path), self.assertRaises(HTTPError) as refused:
                http_json(view.server.origin + path, token=token, data={"command": "hello"})
            self.assertEqual(refused.exception.code, 403)
        self.assertEqual(http_json(view.server.origin + "api/cli", token=view.server.cli_token, data={"command": "hello"})[1]["version"], panel.VERSION)

    def test_a_package_is_chosen_in_a_window_of_the_console_then_confirmed(self):
        view = self.make_panel()
        path = self.package()
        post = lambda route, body: http_json(view.server.origin + "api/plugins/" + route, token=view.server.token, data=body)[1]
        with patch.object(panel.filedialog, "askopenfilename", return_value=path.as_posix()):
            chosen = self.turning(view, lambda: post("pick", {}))
        self.assertEqual(chosen, {"ok": True, "file": str(path)})
        plan = post("plan", {"file": chosen["file"]})
        post("apply", {"id": plan["id"], "action": plan["action"], "token": plan["token"], "file": plan["file"]})
        view.installer.thread.join(30)
        self.assertEqual(view.plugins.get("demo").version, "1")
        with patch.object(panel.filedialog, "askopenfilename", return_value=""):
            self.assertEqual(self.turning(view, lambda: post("pick", {}))["file"], "")

    def test_a_dozen_browsers_opening_at_once_all_get_in(self):
        from console_server import _ThreadedServer
        server = _ThreadedServer(("127.0.0.1", 0), None)  # nobody takes the connections yet: they have to wait, not be refused
        waiting = []
        try:
            for _ in range(60):
                waiting.append(socket.create_connection(server.server_address, timeout=5))
        finally:
            for connection in waiting:
                connection.close()
            server.server_close()

    def wait_for(self, there, seconds=3):
        until = time.monotonic() + seconds
        while not there():
            self.assertLess(time.monotonic(), until, self.root.state())
            self.root.update()
            time.sleep(.01)

    def test_opened_twice_shows_the_window_of_the_same_settings_folder_only(self):
        other = tk.Tk()  # looks just the same, and is another console
        self.addCleanup(other.destroy)
        other.title(panel.TITLE)
        other.withdraw()
        panel.mark_window(other, panel.instance_token(self.state / "other"))
        view = self.make_panel()
        self.assertEqual(self.root.title(), other.title())
        window, token = panel._top(self.root), panel.instance_token(self.state)
        self.assertNotEqual(window, panel._top(other))
        self.assertEqual((panel.marked_window(token), panel.marked_window(panel.instance_token(self.state / "third"))), (window, None))
        mutexes = [panel.instance(folder, activate_existing=False) for folder in (self.state, self.state / "third")]
        try:
            with patch.object(panel, "bring_forward") as shown:
                self.assertIsNone(panel.instance(self.state / "third"))
                shown.assert_not_called()
                self.assertIsNone(panel.instance(self.state, activate_existing=False))
                shown.assert_not_called()
                self.assertIsNone(panel.instance(self.state))
                shown.assert_called_once_with(window)
            # And for real: minimized it is there again, and the other one was left alone. Only that it takes the front
            # is not done, just asked for.
            user = ctypes.windll.user32
            user.ShowWindowAsync(window, 7)  # SW_SHOWMINNOACTIVE
            self.wait_for(lambda: self.root.state() == "iconic")
            show = user.ShowWindowAsync
            with patch.object(user, "ShowWindowAsync", side_effect=lambda hwnd, _: show(hwnd, 4)) as restored, \
                    patch.object(user, "SetForegroundWindow") as front:  # 4: SW_SHOWNOACTIVATE
                self.assertIsNone(panel.instance(self.state))
            restored.assert_called_once_with(window, 9)
            front.assert_called_once_with(window)
            self.wait_for(lambda: self.root.state() == "normal")
            self.assertEqual(other.state(), "withdrawn")
        finally:
            for mutex in mutexes:
                panel.release_instance(mutex)
        view.close()
        self.assertIsNone(panel.marked_window(token))

    def test_instance_mutex_releases_cleanly_for_immediate_relaunch(self):
        handle = panel.instance(self.state)
        self.assertTrue(handle)
        try:
            with patch.object(panel, "bring_forward") as shown:
                self.assertIsNone(panel.instance(self.state))
            shown.assert_not_called()  # there is no window for it, whatever else is open on this computer
        finally:
            panel.release_instance(handle)
        reacquired = panel.instance(self.state)
        self.assertTrue(reacquired)
        panel.release_instance(reacquired)


if __name__ == "__main__":
    unittest.main()
