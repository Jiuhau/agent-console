import isolation

import http.client
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import panel_plugins
import webview_host as wh
from console_server import ConsoleServer
from panel_supervise import Supervisor
from test_plugins import Case, FakePlugin, SECRET, panel


class Suspension(unittest.TestCase):
    def test_old_runtime_and_failed_calls(self):
        view = object.__new__(wh.WebView)
        view.browser = 1
        with patch.object(wh, "com_call", return_value=-1) as call:
            self.assertFalse(view.try_suspend(Mock()))
            self.assertFalse(view.resume())
            self.assertEqual([c.args[1] for c in call.call_args_list], [0, 0])
        with patch.object(wh, "com_call", side_effect=[0, -1, 0, 0, 0, 0]) as call:
            self.assertFalse(view.try_suspend(Mock()))
            self.assertTrue(view.resume())
            self.assertEqual([c.args[1] for c in call.call_args_list], [0, 68, 2, 0, 69, 2])

    def test_hidden_reveal_and_late_completion(self):
        host = object.__new__(wh.WebViewHost)
        host.view = view = Mock(controller=1, error=None)
        host.host = Mock()
        host.message = Mock()
        host.resize = Mock()
        host.after = Mock()
        host.after_cancel = Mock()
        host.timer = host.recovering = None
        host.suspended = host.revealed = False
        host._suspending = None
        host.hidden = True
        host._reveal()
        view.set_visible.assert_called_once_with(False)
        done = view.try_suspend.call_args.args[0]
        done(True)
        self.assertTrue(host.suspended)
        host.resume()
        host.after.assert_called_with(wh.WATCH_MS, host._poll_ready)
        self.assertEqual([c[0] for c in view.method_calls], ["set_visible", "try_suspend", "resume", "set_visible"])
        view.set_visible.assert_called_with(True)
        host.suspend()
        host.after.assert_called_with(wh.HIDDEN_WATCH_MS, host._poll_ready)
        done = view.try_suspend.call_args.args[0]
        host.resume()
        done(True)
        self.assertFalse(host.suspended)

    def test_hidden_poll_skips_front_and_slows_accounts(self):
        view = object.__new__(panel.Panel)
        view.root = Mock()
        view.closed = view.autorefresh = view.front = False
        view.hidden = True
        view.window_handle = 1
        view.accounts_looked = 100
        view._read_accounts = Mock(return_value=False)
        view._drain_inbox = Mock(return_value=False)
        with patch.object(panel, "in_front", return_value=False) as front, patch.object(
                panel.time, "monotonic", return_value=103):
            view.poll()
            front.assert_not_called()
            view._read_accounts.assert_not_called()
            view.root.after.assert_called_with(750, view.poll)
            view.hidden = False
            view.poll()
            front.assert_called_once()
            view._read_accounts.assert_called_once()
            view.root.after.assert_called_with(200, view.poll)


class PluginTraffic(Case):
    def test_token_cache_and_rotation(self):
        path = self.remote() / "token"
        plugin = self.registry().get("demo")
        read = panel_plugins.read_token
        with patch.object(type(path), "read_text", autospec=True, side_effect=type(path).read_text) as calls:
            self.assertEqual(read(plugin), SECRET)
            self.assertEqual(read(plugin), SECRET)
            self.assertEqual(calls.call_count, 1)
            stamp = path.stat().st_mtime_ns
            path.write_text(SECRET[::-1], encoding="utf8")
            os.utime(path, ns=(stamp + 10000000, stamp + 10000000))
            self.assertEqual(read(plugin), SECRET[::-1])
            path.unlink()
            with self.assertRaisesRegex(panel_plugins.PluginError, "读不到"):
                read(plugin)
            path.write_text(SECRET, encoding="utf8")
            self.assertEqual(read(plugin), SECRET)

    def test_keepalive_reconnect_and_raw_proxy(self):
        protocol = patch.object(FakePlugin, "protocol_version", "HTTP/1.1")
        protocol.start()
        self.addCleanup(protocol.stop)
        backend = self.backend()
        self.remote(port=backend.server_address[1])
        registry = self.registry()
        self.addCleanup(registry.close)
        console = ConsoleServer({}, plugins=registry)
        self.addCleanup(console.close)
        raw = b' { "items" : [1e2, true] }\n'
        backend.todo = raw
        for _ in range(2):
            self.assertEqual(registry.call_raw("demo", "GET", "/todo"), (200, raw))
        address = ("127.0.0.1", backend.server_address[1])
        conn = registry._connections.idle[address][0][1]
        self.assertIsNotNone(conn.sock)
        self.assertEqual(registry.call("demo", "GET", "/todo"), (200, {"items": [100, True]}))
        self.assertIs(registry._connections.idle[address][0][1], conn)
        conn.sock.shutdown(2)
        client = http.client.HTTPConnection("127.0.0.1", console.port, timeout=3)
        self.addCleanup(client.close)
        client.request("GET", "/api/plugins/demo/data/todo", headers={"X-Console-Token": console.token})
        self.assertEqual(client.getresponse().read(), raw)
        self.assertIsNot(registry._connections.idle[address][0][1], conn)

    def test_escaped_token_in_duplicate_field_and_key(self):
        backend = self.backend()
        self.remote(port=backend.server_address[1])
        registry = self.registry()
        escaped = b"\\u0070" + SECRET[1:].encode()
        for raw in (b'{"k":"' + escaped + b'","k":0}', b'{"' + escaped + b'":0}'):
            backend.todo = raw
            for call in (registry.call, registry.call_raw):
                with self.assertRaisesRegex(panel_plugins.PluginError, "已拦下"):
                    call("demo", "GET", "/todo")

    def test_background_intervals_and_wakeup(self):
        self.remote(alerts={})
        registry = self.registry()
        supervisor = Supervisor(registry)
        self.addCleanup(supervisor.close)
        watch = supervisor._watch("demo")
        watch.phase = "up"
        supervisor.set_hidden(True)
        self.assertEqual(supervisor.interval(watch), 20)
        watch.phase = "starting"
        self.assertEqual(supervisor.interval(watch), 1)
        watch.phase = "up"
        fake = SimpleNamespace(plugins=registry, supervisor=supervisor, hidden=True,
                               ask_alerts=set(), plugin_alerts={}, _alerts_wake=Mock())
        registry.health = Mock(return_value=("stopped", ""))
        due = {}
        with patch.object(time, "monotonic", return_value=100):
            panel.Panel._read_alerts(fake, due)
            self.assertEqual(due["demo"], 120)
            panel.Panel._ask_alerts(fake, "demo")
            fake._alerts_wake.set.assert_called_once()
            panel.Panel._read_alerts(fake, due)
            self.assertFalse(fake.ask_alerts)
        watch.look_at = 120
        supervisor.set_hidden(False)
        self.assertEqual(watch.look_at, 0)
        self.assertEqual(supervisor.interval(watch), 5)
