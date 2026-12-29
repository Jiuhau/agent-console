import isolation
"""Plugin manifests, states, safety rules and the web routes that serve them."""


import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
from pathlib import Path
import re
import socket
import tempfile
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import patch

from console_server import ConsoleServer
from panel_data import Settings
import panel_plugins
from panel_plugins import (ManifestError, PluginError, Registry, declared_seconds, inside,
                           loopback_address, parse_manifest, safe_icon)
from panel_install import Installer
from panel_supervise import Supervisor

ROOT = Path(__file__).resolve().parents[1]
_spec = spec_from_loader("agent_panel_plugins", SourceFileLoader("agent_panel_plugins", str(ROOT / "agent_panel.pyw")))
panel = module_from_spec(_spec)
_spec.loader.exec_module(panel)

ICON = '<svg width="16" height="16" viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="7"/></svg>'
SECRET = "plugin-secret-0123456789abcdef"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def manifest(ident="demo", **extra):
    return {"id": ident, "name": "示例", "version": "1.0.0", "apiVersion": 1,
            "pages": [{"id": ident, "title": "示例页", "icon": ICON, "order": 90}], **extra}


class FakePlugin(BaseHTTPRequestHandler):
    """A plugin's own interface: checks the token, then answers like a good or a careless plugin."""

    def log_message(self, *args):
        return

    def reply(self, status, value):
        body = value if isinstance(value, bytes) else json.dumps(value).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        if self.headers.get("Authorization") != "Bearer " + SECRET:
            return self.reply(401, {"error": "no"})
        if self.path == "/echo":
            return self.reply(200, {"you": "sent " + self.headers["Authorization"]})
        if self.path == "/junk":
            return self.reply(200, b"<html>not json</html>")
        if self.path == "/todo":
            return self.reply(200, self.server.todo)
        if self.path == "/alerts":
            return self.reply(200, self.server.alerts)
        if self.path == "/accounts":
            accounts = getattr(self.server, "accounts", None)
            return self.reply(404, {}) if accounts is None else self.reply(200, {"accounts": accounts})
        self.reply(200, {"ok": True})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.seen.append((self.path, json.loads(raw)))
        if self.path in getattr(self.server, "missing", ()):
            return self.reply(404, {})
        self.reply(200, {"ok": True})


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.plugins = self.home / "plugins"
        self.plugins.mkdir()

    def write(self, folder, data, files=()):
        root = self.plugins / folder
        root.mkdir(exist_ok=True)
        (root / "plugin.json").write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), encoding="utf-8")
        for name, text in files:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        return root

    def backend(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakePlugin)
        server.seen, server.todo = [], {"items": []}
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def remote(self, ident="demo", port=None, token=SECRET, **extra):
        data = manifest(ident, api={"url": f"http://127.0.0.1:{port or free_port()}", "tokenFile": "token"}, **extra)
        return self.write(ident, data, [("token", token)] if token else [])

    def registry(self, **kwargs):
        return Registry(dirs=[self.plugins], **kwargs)


class Format(Case):
    def test_wrong_manifests_are_reported_not_loaded(self):
        wrong = {
            "不是 JSON": "{",
            "缺少": {"id": "x", "name": "n", "apiVersion": 1},
            "不认识的字段": manifest("x", surprise=1),
            "标识不对": manifest("X!"),
            "图标": manifest("x", pages=[{"id": "x", "title": "t", "order": 1, "icon": '<svg onload="alert(1)"></svg>'}]),
            "保留": manifest("x", pages=[{"id": "todo", "title": "t", "order": 1, "icon": ICON}]),
            "不认识的字段 builtin": manifest("x", api={"builtin": "quota"}),
            "本机地址": manifest("x", api={"url": "http://192.168.1.5:80", "tokenFile": "token"}),
            "令牌文件位置": manifest("x", api={"url": "http://127.0.0.1:80"}),
            "接口路径": manifest("x", api={"url": "http://127.0.0.1:80", "tokenFile": "t"}, todo={"order": 1, "path": "/a/../b"}),
            "类型不对": manifest("x", manage={"start": {"command": "cmd /c del"}}),
        }
        for reason, data in wrong.items():
            with self.subTest(reason):
                plugin = parse_manifest(self.write("x", data))
                self.assertEqual(plugin.state, "invalid", plugin.error)
                if reason != "不是 JSON":
                    self.assertIn(reason, plugin.error)
        for icon in ('<svg ><script>1</script></svg>', '<svg ><a href="x"></a></svg>', '<img src=x>', '<svg ><!--x--></svg>'):
            self.assertFalse(safe_icon(icon), icon)

    def test_reserved_management_commands_are_accepted(self):
        commands = {name: {"command": ["x.exe", "--" + name]} for name in ("start", "stop", "install", "update", "uninstall")}
        plugin = parse_manifest(self.write("demo", manifest(manage={**commands, "health": {"path": "/health"}})))
        self.assertEqual(plugin.state, "ok", plugin.error)


class States(Case):
    def test_not_installed_shows_no_page(self):
        registry = Registry(dirs=[self.home / "nothing-here"])
        self.assertEqual((registry.active(), registry.page_ids(), registry.page_data()["plugins"]), ([], [], []))

    def test_switched_off_loses_its_page_and_what_only_extends_it_goes_along(self):
        self.write("demo", manifest())
        self.write("extra", manifest("extra", pages=[], extends=["demo"]))
        registry = self.registry(disabled={"demo"})
        self.assertEqual((registry.page_ids(), registry.active()), ([], []))
        rows = {r["id"]: r for r in registry.describe()["plugins"]}
        self.assertEqual((rows["demo"]["stateText"], rows["demo"]["canToggle"]), ("已停用", True))
        self.assertEqual((rows["extra"]["stateText"], rows["extra"]["canToggle"]), ("已停用", False))

    def test_not_started_gives_reason_and_start(self):
        self.remote(manage={"start": {"command": ["python", "-V"]}})
        registry = self.registry()
        row = next(r for r in registry.page_data()["plugins"] if r["id"] == "demo")
        self.assertEqual((row["state"], row["canStart"]), ("stopped", True))
        self.assertIn("插件可能未启动（无法连接本机端口）", row["reason"])
        calls = []
        registry.start("demo", popen=lambda args, **options: calls.append((args, options)))
        args, options = calls[0]
        self.assertEqual(args[1:], ["-V"])
        self.assertNotIn("shell", options)
        with self.assertRaises(ValueError):
            registry.start("nobody", popen=lambda *a, **k: self.fail("nothing to start"))

    def test_running_plugin_is_ok_and_wrong_token_is_not(self):
        server = self.backend()
        root = self.remote(port=server.server_address[1])
        registry = self.registry()
        self.assertEqual(registry.health("demo", fresh=True), ("ok", ""))
        (root / "token").write_text("stale", encoding="utf-8")
        self.assertEqual(registry.health("demo", fresh=True)[0], "stopped")

    def test_incompatible_version_is_only_announced(self):
        self.write("demo", {**manifest(), "apiVersion": 99, "scripts": ["a.js"], "static": "ui", "future": True},
                   [("ui/a.js", "1")])
        registry = self.registry()
        row = next(r for r in registry.page_data()["plugins"] if r["id"] == "demo")
        self.assertEqual((row["state"], row["scripts"], [p["id"] for p in row["pages"]]), ("incompatible", [], ["demo"]))
        self.assertIn("99", row["reason"])
        self.assertIsNone(registry.static_file("demo", "a.js"))
        with self.assertRaises(PluginError):
            registry.call("demo", "GET", "/x")

    def test_one_broken_plugin_leaves_the_others(self):
        self.write("broken", "{")
        self.write("fine", manifest("fine"))
        self.write("same-page", manifest("same-page", pages=[{"id": "fine", "title": "抢占", "order": 1, "icon": ICON}]))
        self.write("twice", manifest("fine"))
        registry = self.registry()
        self.assertEqual(registry.page_ids(), ["fine"])
        rows = [(r["id"], r["state"], r["reason"]) for r in registry.describe()["plugins"]]
        self.assertIn(("fine", "ok", ""), rows)
        self.assertIn(("fine", "invalid", "标识 fine 和另一个插件重复"), rows)
        self.assertIn(("same-page", "invalid", "页面标识 fine 和插件 fine 重复"), rows)
        self.assertIn(("broken", "invalid"), [row[:2] for row in rows])

    def test_one_that_is_too_new_or_switched_off_is_not_in_the_way(self):
        self.write("zeta", manifest("zeta", pages=[{"id": "desk", "title": "t", "icon": ICON, "order": 1}]))
        self.write("alpha", {**manifest("alpha", pages=[{"id": "desk", "title": "t", "icon": ICON, "order": 1}]), "apiVersion": 2})
        self.write("beta", manifest("beta", pages=[{"id": "desk", "title": "t", "icon": ICON, "order": 1}]))
        registry = self.registry(disabled={"beta"})
        rows = {r["id"]: r for r in registry.describe()["plugins"]}
        self.assertEqual([rows[i]["state"] for i in ("zeta", "alpha", "beta")], ["ok", "incompatible", "disabled"])
        self.assertIn("现在由插件「示例」提供", rows["alpha"]["reason"])
        self.assertEqual([p["id"] for r in registry.page_data()["plugins"] for p in r["pages"]], ["desk"])


class Todo(Case):
    def collector(self, registry):
        fake = SimpleNamespace(_lock=threading.RLock(), plugins=registry, todo_last={}, count=None)
        fake._set_todo = lambda count: setattr(fake, "count", count)
        fake.supervisor, fake._shell_todo = Supervisor(registry), lambda: []
        return fake, lambda: panel.Panel._api_pending(fake)

    def test_each_plugin_reports_and_one_failing_keeps_the_rest(self):
        server, other = self.backend(), self.backend()
        server.todo = {"items": [{"id": "1", "title": "先报的", "text": "看一下", "html": "<img>"}, "junk"]}
        other.todo = {"items": [{"id": "1", "title": "后报的"}]}
        self.remote("zeta", port=server.server_address[1], todo={"order": 10})
        self.remote("alpha", port=other.server_address[1], todo={"order": 30})
        fake, pending = self.collector(self.registry())

        first = pending()
        self.assertEqual([(i["source"], i["kind"]) for i in first["items"]], [("zeta", "plugin"), ("alpha", "plugin")])
        self.assertNotIn("html", first["items"][0])
        other.todo = {"items": "junk"}
        second = pending()
        self.assertEqual((second["ok"], len(second["items"]), fake.count), (True, 2, 2))
        self.assertIn("待处理响应格式无效", second["message"])

    def test_a_plugin_can_say_why_part_of_its_list_is_missing(self):
        server = self.backend()
        server.todo = {"items": [{"id": "1", "title": "账号没登录"}], "message": "调度程序没有及时回应"}
        self.remote(port=server.server_address[1], todo={"order": 30})
        fake, pending = self.collector(self.registry())
        answer = pending()
        self.assertEqual((answer["ok"], [i["title"] for i in answer["items"]], fake.count), (True, ["账号没登录"], 1))
        self.assertEqual(answer["message"], "调度程序没有及时回应")

    def test_stopped_plugin_is_not_asked(self):
        self.remote(todo={"order": 30})
        _, pending = self.collector(self.registry())
        self.assertEqual(pending(), {"ok": True, "items": [], "message": ""})


API = lambda port=80: {"url": f"http://127.0.0.1:{port}", "tokenFile": "token"}


class Declared(Case):
    """What a plugin does beyond its own pages is what its manifest says; nothing is guessed from an id."""

    def page(self, ident, order, **extra):
        return {"id": ident, "title": ident, "icon": ICON, "order": order, **extra}

    def rows(self, registry):
        return {r["id"]: r for r in registry.page_data()["plugins"]}

    def console(self, registry):
        calls = []
        fake = SimpleNamespace(plugins=registry, calls=calls, show_page_from_tray=lambda page: calls.append(("show", page)),
                               server=SimpleNamespace(broadcast=lambda event, data: calls.append((event, data["message"]))))
        for name in ("_api_agent_accounts", "_api_open_agent", "tray_items", "_ask_plugin", "_signed_in"):
            setattr(fake, name, MethodType(getattr(panel.Panel, name), fake))
        return fake

    def wait(self, what):
        for _ in range(200):
            if what():
                return
            threading.Event().wait(0.02)
        self.fail("nothing happened")

    def test_names_alone_give_nothing(self):
        server = self.backend()
        for order, ident in enumerate(("quota", "workbench", "dispatch", "emulators", "billing", "ai-access", "herdwarden")):
            self.remote(ident, port=server.server_address[1], pages=[self.page(ident, order)])
        registry = self.registry()
        self.assertEqual([registry.provider(name) for name in panel_plugins.CAPABILITIES], [None] * 2)
        self.assertEqual((registry.tray_items(), registry.missing), ([], []))
        console = self.console(registry)
        self.assertEqual((console._api_agent_accounts()["ok"], console._signed_in("quota")), (False, None))
        with self.assertRaises(ValueError):
            console._api_open_agent({"account": "a", "text": "x"})
        self.assertEqual({key for row in registry.page_data()["plugins"] for key in row["provides"]}, set())

    def test_add_agent_goes_to_whoever_declares_it(self):
        server = self.backend()
        server.accounts = [{"id": "a1", "client": "codex", "vendor": "Codex", "canOpen": True, "html": "<img>",
                            "quota": [{"label": "本周", "left": 40}, "junk"]}, "junk", {"name": "no id"}]
        self.remote("anyone", port=server.server_address[1], provides={"addAgent": {"page": "anyone", "hint": "开个窗口"}})
        registry = self.registry()
        console = self.console(registry)
        self.assertEqual(self.rows(registry)["anyone"]["provides"], {"addAgent": {"page": "anyone", "hint": "开个窗口"}})
        accounts = console._api_agent_accounts()["accounts"]
        self.assertEqual([(a["id"], a["canOpen"], a["available"], a["quota"]) for a in accounts],
                         [("a1", True, True, [{"label": "本周", "left": 40}])])
        self.assertNotIn("html", accounts[0])
        self.assertEqual(console._api_open_agent({"account": "a1", "text": "加一个", "about": "a1"}), {"ok": True})
        self.assertEqual(server.seen[-1], ("/agents/open", {"account": "a1", "text": "加一个", "about": "a1"}))
        server.missing = ("/agents/open",)
        with self.assertRaisesRegex(ValueError, "打开窗口失败"):
            console._api_open_agent({"account": "a1", "text": "x"})
        server.accounts = None
        self.assertIn("无法解析账号列表", console._api_agent_accounts()["error"])

    def test_add_agent_says_why_when_the_plugin_is_not_running(self):
        self.remote("anyone", provides={"addAgent": {}})
        answer = self.console(self.registry())._api_agent_accounts()
        self.assertEqual((answer["ok"], answer["accounts"]), (False, []))
        self.assertIn("「示例」插件可能未启动（无法连接本机端口）", answer["error"])

    def test_the_first_in_navigation_order_does_it_and_the_other_is_told(self):
        for ident, order in (("alpha", 50), ("zeta", 10)):
            self.write(ident, {**manifest(ident, api=API(free_port()), pages=[self.page(ident, order, slot="cards")],
                                          provides={"addAgent": {}, "openTask": {"page": ident}, "signIn": {}}), "name": ident.title()})
        registry = self.registry()
        self.assertEqual([registry.provider(name).id for name in panel_plugins.CAPABILITIES], ["zeta"] * 2)
        rows = self.rows(registry)
        self.assertEqual((sorted(rows["zeta"]["provides"]), rows["zeta"]["pages"][0]["slot"]), (["addAgent", "openTask", "signIn"], "cards"))
        self.assertEqual((rows["alpha"]["provides"], "slot" in rows["alpha"]["pages"][0]), ({"signIn": {}}, False))
        registry.health = lambda ident, fresh=False: ("ok", "")
        told = {r["id"]: r["reason"] for r in registry.describe()["plugins"]}
        self.assertEqual(told["zeta"], "")
        self.assertIn("「添加 Agent」现在用的是插件「Zeta」的", told["alpha"])
        self.assertIn("扩展位 cards 现在用的是插件「Zeta」的", told["alpha"])
        self.assertNotIn("登录", told["alpha"])  # each answers for its own step, so nothing is taken from it
        console = self.console(registry)
        registry.call = lambda ident, method, path, **k: (200, {"signedIn": ident == "alpha"})
        self.assertEqual((console._signed_in("alpha"), console._signed_in("zeta")), (True, False))
        registry.disabled = {"zeta"}
        registry.scan()
        self.assertEqual(registry.provider("openTask").id, "alpha")

    def test_the_colour_of_a_dot_is_what_the_page_declares(self):
        self.write("one", manifest("one", pages=[self.page("one", 1, alertTone="danger"), self.page("two", 2)]))
        self.assertEqual([p.get("alertTone") for p in self.rows(self.registry())["one"]["pages"]], ["danger", None])
        self.write("one", manifest("one", pages=[self.page("one", 1, alertTone="red")]))
        self.assertEqual(self.registry().listed[0].state, "invalid")

    def test_what_extends_a_slot_is_used_only_while_some_page_has_it(self):
        self.write("extra", manifest("extra", pages=[], extends=["cards"]))
        self.assertEqual(self.registry().active(), [])
        self.write("anyone", manifest("anyone", pages=[self.page("anyone", 1, slot="cards")]))
        self.assertEqual([p.id for p in self.registry().active()], ["anyone", "extra"])

    def test_tray_items_open_a_page_or_ask_the_interface(self):
        server = self.backend()
        self.remote("one", port=server.server_address[1], tray=[{"label": "刷新", "order": 200, "path": "/again"}])
        self.write("two", manifest("two", tray=[{"label": "看板", "order": 10, "page": "two"}]))
        console = self.console(self.registry())
        rows = console.tray_items()
        self.assertEqual([(order, label) for order, label, _ in rows], [(10, "看板"), (200, "刷新")])
        for _, _, action in rows:
            action()
        self.wait(lambda: server.seen)
        self.assertEqual((console.calls, server.seen), ([("show", "two")], [("/again", {})]))  # no message when it worked
        server.missing = ("/again",)
        rows[1][2]()
        self.wait(lambda: len(console.calls) == 2)
        self.assertEqual(console.calls[1], ("toast", "刷新失败（HTTP 404）"))
        self.assertEqual(self.console(self.registry(disabled={"one", "two"})).tray_items(), [])

    def test_sign_in_is_answered_by_the_plugin(self):
        self.remote("anyone", provides={"signIn": {}})
        registry = self.registry()
        console = self.console(registry)
        self.assertIsNone(console._signed_in("anyone"))  # not running
        replies = iter([(200, {"signedIn": True}), (200, {"signedIn": False}), (200, {"signedIn": None}), (404, {}), (200, [])])
        registry.call = lambda ident, method, path, **k: next(replies) if path == "/sign-in" else self.fail(path)
        self.assertEqual([console._signed_in("anyone") for _ in range(5)], [True, False, None, None, None])

    def test_an_item_can_point_at_a_task(self):
        server = self.backend()
        server.todo = {"items": [{"id": "1", "title": "t", "task": "abc"}, {"id": "2", "title": "t", "task": 5}]}
        self.remote(port=server.server_address[1], todo={"order": 10})
        self.assertEqual([i.get("task") for i in self.registry().todo("demo")], ["abc", None])

    def test_wrong_declarations_are_reported(self):
        for reason, data in (("provides.addAgent 要和数据接口", {"provides": {"addAgent": {}}}),
                             ("provides.signIn 要和数据接口", {"provides": {"signIn": {}}}),
                             ("缺少 page", {"provides": {"openTask": {}}}),
                             ("provides.openTask 的 page", {"provides": {"openTask": {"page": "other"}}}),
                             ("provides.addAgent 的 page", {"provides": {"addAgent": {"page": "other"}}, "api": API()}),
                             ("不认识的字段 fly", {"provides": {"fly": {}}}),
                             ("只写一个", {"tray": [{"label": "x", "order": 1}]}),
                             ("只写一个", {"tray": [{"label": "x", "order": 1, "page": "x", "path": "/x"}]}),
                             ("「x」的 page", {"tray": [{"label": "x", "order": 1, "page": "other"}]}),
                             ("tray 的 path 要和数据接口", {"tray": [{"label": "x", "order": 1, "path": "/x"}]}),
                             ("tray 的接口路径", {"tray": [{"label": "x", "order": 1, "path": "x"}], "api": API()}),
                             ("名字重复", {"pages": [self.page("x", 1, slot="s"), self.page("y", 2, slot="s")]})):
            with self.subTest(reason):
                plugin = parse_manifest(self.write("x", manifest("x", **data)))
                self.assertEqual(plugin.state, "invalid")
                self.assertIn(reason, plugin.error)

    def test_user_data_paths_stay_inside_the_plugin(self):
        self.assertEqual(parse_manifest(self.write("demo", manifest(userData=["data/", "a/b.json"]))).user_data,
                         ["data", "a/b.json"])
        for bad in ("..", "../x", ".", "C:/x", "/x", "a//b", "a\\b"):
            with self.subTest(bad):
                self.assertEqual(parse_manifest(self.write("demo", manifest(userData=[bad]))).state, "invalid")


class OlderManifests(Case):
    """Manifests written before `slot`, `provides` and `tray`: they load, and get nothing they did not ask for."""

    def test_the_ones_in_use_today_load_side_by_side(self):
        page = Declared.page
        start = {"command": ["python", "-V"]}
        self.remote("herdwarden", pages=[page(self, "status", 10), page(self, "map", 20, layout="fixed"), page(self, "dispatch", 30)],
                    replaces={"quota": "status", "workbench": "map", "dispatch": "dispatch"}, todo={"order": 10, "own": True},
                    alerts={"path": "/alerts", "seconds": 3}, manage={"start": start, "stop": start, "autostart": True})
        self.remote("ai-access", pages=[page(self, "access", 50, alert="有接入项变差")])
        self.write("emuwarden", manifest("emulators", pages=[page(self, "emulators", 40)], api=API(), static="ui", styles=["a.css"]),
                   [("ui/a.css", "#view-emulators { max-width: 1080px; }")])
        self.remote("billing", pages=[], extends=["quota"])
        self.remote("memory", pages=[], extends=["ai-access"])
        installer = Installer(Registry(dirs=[self.plugins]), default_sources=ROOT / "plugins/sources.json", user_sources=self.home / "none.json")
        registry = installer.registry
        registry.listing = installer.listing
        registry.scan()
        self.assertEqual([(p.id, p.state, p.error) for p in registry.listed if p.state != "ok"], [])
        self.assertEqual(registry.page_ids(), ["status", "map", "dispatch", "emulators", "access"])
        self.assertEqual(registry.missing, [])  # none of the listed managers is taken for missing
        self.assertEqual([registry.get(name).id for name in ("quota", "workbench", "dispatch", "emulators")], ["herdwarden"] * 3 + ["emulators"])
        self.assertEqual(([registry.provider(n) for n in panel_plugins.CAPABILITIES], registry.tray_items()), ([None] * 2, []))

    def test_replaces_must_name_a_page_of_its_own(self):
        self.write("demo", manifest(replaces={"quota": "nope"}))
        self.assertIn("replaces", self.registry().listed[0].error)

    def test_two_with_the_same_older_name_both_load(self):
        self.write("one", manifest("one", replaces={"quota": "one"}))
        self.write("two", manifest("two", replaces={"quota": "two"}))
        registry = self.registry()
        self.assertEqual(([p.state for p in registry.listed], registry.get("quota").id), (["ok", "ok"], "one"))


class SlowDotsAndBoot(Case):
    """The three things a plugin could not ask for before; without the fields everything is as it was."""

    def test_declared_slow_paths_get_longer(self):
        self.write("demo", manifest(api={"url": "http://127.0.0.1:1", "tokenFile": "token", "timeouts": [{"path": "/slow", "seconds": 90}]}))
        plugin = self.registry().get("demo")
        self.assertEqual([declared_seconds(plugin, p) for p in ("/slow", "/slow?x=1", "/other")], [90, 90, None])
        server = self.backend()
        root = self.remote("late", port=server.server_address[1])
        waited = []
        original = panel_plugins.request
        panel_plugins.request = lambda plugin, method, path, body, timeout, **kwargs: waited.append(timeout) or (200, {})
        self.addCleanup(setattr, panel_plugins, "request", original)
        registry = self.registry()
        registry.call("demo", "GET", "/slow")
        registry.call("demo", "GET", "/quick")
        registry.call("demo", "GET", "/slow", timeout=5)
        self.assertEqual(waited, [90, 15, 5])
        self.assertTrue(root.is_dir())

    def test_wrong_new_fields_are_reported(self):
        api = {"url": "http://127.0.0.1:80", "tokenFile": "t"}
        for reason, data in (("接口路径", manifest("x", api={**api, "timeouts": [{"path": "a", "seconds": 1}]})),
                             ("超出范围", manifest("x", api={**api, "timeouts": [{"path": "/a", "seconds": 601}]})),
                             ("autostart", manifest("x", manage={"autostart": True})),
                             ("alerts", manifest("x", alerts={"seconds": 5})),
                             ("类型不对", manifest("x", api=api, todo={"order": 1, "own": "yes"})),
                             ("replaces", manifest("x", replaces={"quota": "missing"}))):
            with self.subTest(reason):
                plugin = parse_manifest(self.write("x", data))
                self.assertEqual(plugin.state, "invalid")
                self.assertIn(reason, plugin.error)

    def test_to_do_cards_of_its_own_keep_their_fields(self):
        server = self.backend()
        server.todo = {"items": [{"id": "1", "kind": "note", "title": "t", "note": 7, "text": "x"}, {"id": "2", "title": "u", "note": 8}]}
        self.remote(port=server.server_address[1], todo={"order": 10, "own": True})
        first, second = self.registry().todo("demo")
        self.assertEqual((first["id"], first["kind"], first["note"], first["own"]), ("demo:1", "note", 7, True))
        self.assertEqual((second["kind"], second.get("note")), ("plugin", None))
        self.remote(port=server.server_address[1], todo={"order": 10})
        self.assertEqual(self.registry().todo("demo")[0]["kind"], "plugin")

    def test_alerts_light_dots_and_recount_to_do(self):
        server = self.backend()
        server.alerts = {"pages": {"demo": {"alert": True, "badge": 3}, "status": {"alert": True}}, "todo": 1}
        self.remote(port=server.server_address[1], alerts={})
        registry = self.registry()
        calls = []
        fake = SimpleNamespace(plugins=registry, plugin_alerts={}, supervisor=Supervisor(registry), update_todo=lambda: calls.append("todo"), ask_alerts=set(),
                               broadcast_state=lambda: calls.append("state"))
        fake.hidden = False
        fake._alerts_wake = threading.Event()
        fake._ask_alerts = MethodType(panel.Panel._ask_alerts, fake)
        read = lambda due: panel.Panel._read_alerts(fake, due)
        read({})
        self.assertEqual(panel.Panel._alert_dots(fake), {"pluginAlerts": {"demo": {"alert": True, "badge": 3}}})
        self.assertEqual(calls, ["todo", "state"])
        read({})
        self.assertEqual(calls, ["todo", "state"])  # nothing changed
        due = {}
        read(due)
        asked = len(server.seen)
        read(due)
        self.assertEqual(len(server.seen), asked)  # not its turn yet
        fake.ask_alerts.add("demo")  # its page has just sent it something
        read(due)
        self.assertEqual((len(server.seen) > asked, fake.ask_alerts), (True, set()))
        asked = len(server.seen)
        panel.Panel._api_plugins_alerts(fake, {"id": "demo"})  # or says by itself that something changed
        read(due)
        self.assertEqual((len(server.seen) > asked, fake.ask_alerts), (True, set()))
        with self.assertRaises(ValueError):
            panel.Panel._api_plugins_alerts(fake, {"id": "nobody"})
        server.alerts = {"pages": {}, "todo": 2}
        read({})
        self.assertEqual((calls[2:], panel.Panel._alert_dots(fake)), (["todo", "state"], {}))
        server.alerts = {"pages": {"demo": {"alert": True}}, "todo": 2}
        read({})
        server.shutdown()
        server.server_close()
        registry.forget_health("demo")
        calls.clear()
        read({})
        self.assertEqual((calls, fake.plugin_alerts), (["todo", "state"], {}))  # neither a dot nor its to-dos outlive it

    def test_boot_starts_only_what_asked_for_it_and_is_down(self):
        command = {"command": ["python", "-V"]}
        server = self.backend()
        self.remote("down", manage={"start": command, "autostart": True})
        self.remote("up", port=server.server_address[1], manage={"start": command, "autostart": True})
        self.remote("manual", manage={"start": command})
        registry = self.registry()
        started = []
        registry.start = lambda ident, how: started.append(ident)
        supervisor = Supervisor(registry, wall=lambda: 1e12)  # the manifests are not brand new
        for plugin in registry.active():
            supervisor.step(plugin)
        self.assertEqual(started, ["down"])


class Safety(Case):
    def test_only_this_computer(self):
        self.assertEqual(loopback_address("http://localhost:8080"), ("127.0.0.1", 8080))
        for url in ("http://example.com:80", "http://192.168.1.1:80", "http://0.0.0.0:80", "http://127.0.0.1.evil.test:80",
                    "http://user@127.0.0.1:80", "http://127.0.0.1:80@evil.test", "https://127.0.0.1:443", "http://127.0.0.1",
                    "http://[::2]:80", "http://127.0.0.1:80/path", "http://2130706433:80", "file:///c:/x", "//127.0.0.1:80"):
            with self.subTest(url), self.assertRaises(ManifestError):
                loopback_address(url)

    def test_static_files_stay_in_their_own_folder(self):
        root = self.write("demo", manifest(static="ui", scripts=["a.js"]), [("ui/a.js", "1"), ("token", SECRET), ("ui/notes.txt", "x")])
        registry = self.registry()
        self.assertEqual(registry.static_file("demo", "a.js").read_text(), "1")
        for path in ("../token", "../plugin.json", "..\\token", "/etc/passwd", "C:/Windows/win.ini", "notes.txt",
                     "a.js:stream", "x/../../token", "", "."):
            with self.subTest(path):
                self.assertIsNone(registry.static_file("demo", path))
        self.assertIsNone(inside(root, "../../outside"))
        for data in (manifest(static="..", scripts=["demo/token"]), manifest(static="ui", scripts=["../token"])):
            self.assertEqual(parse_manifest(self.write("demo", data)).state, "invalid")

    def test_web_routes_never_give_out_a_token_or_an_outside_file(self):
        server = self.backend()
        port = server.server_address[1]
        self.remote(port=port, static="ui", scripts=["a.js"], styles=["a.css"])
        (self.plugins / "demo" / "ui").mkdir()
        (self.plugins / "demo" / "ui" / "a.js").write_text("'use strict';", encoding="utf-8")
        (self.plugins / "demo" / "ui" / "a.css").write_text("\ufeff.card { color: red; }", encoding="utf-8")
        posted = []
        console = ConsoleServer({"get_state": lambda: {"version": "x"}, "plugin_posted": posted.append}, plugins=self.registry())
        self.addCleanup(console.close)
        bodies = []

        def fetch(path, method="GET", token=console.token, body=None):
            connection = http.client.HTTPConnection("127.0.0.1", console.port, timeout=10)
            connection.request(method, path, body, {"X-Console-Token": token} if token else {})
            response = connection.getresponse()
            data = response.read()
            connection.close()
            bodies.append(data + str(response.headers).encode())
            return response.status, data, response.headers

        status, page, headers = fetch("/?token=" + console.token, token=None)
        self.assertEqual(status, 200)
        self.assertIn(b"/plugins/demo/a.js", page)
        self.assertNotIn(str(port).encode(), page)  # nor where the plugin listens
        self.assertNotIn(b"tokenFile", page)
        self.assertIn("connect-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(fetch("/plugins/demo/a.js", token=None)[:2], (200, b"'use strict';"))
        # Its style only reaches what is marked as its own, and stops where another plugin's part begins.
        mine = '[data-plugin="demo"]'
        self.assertEqual(fetch("/plugins/demo/a.css", token=None)[1].decode(),
                         f'@scope ({mine}) to ([data-plugin]:not({mine})) {{\n.card:where(:scope, *) {{ color: red; }}\n}}\n')
        self.assertIn(b'id="view-demo" data-view="demo" data-plugin="demo"', page)
        self.assertIn('<h1 class="page-title" id="pageTitle">示例页</h1>'.encode(), page)
        for path in ("/plugins/demo/../token", "/plugins/demo/%2e%2e/token", "/plugins/demo/token", "/plugins/demo/../plugin.json",
                     "/plugins/../console_server.py", "/plugins/demo/../../secret.json", "/plugins/nobody/a.js"):
            with self.subTest(path):
                self.assertEqual(fetch(path)[0], 404)
        self.assertEqual(fetch("/api/plugins")[0], 200)
        self.assertEqual(fetch("/api/state")[0], 200)
        self.assertEqual(fetch("/api/plugins/demo/data/things")[0], 200)
        self.assertEqual(server.seen[-1], ("/things", "Bearer " + SECRET))  # added by the console, not the page
        self.assertEqual(fetch("/api/plugins/demo/data/act", "POST", body=b'{"a":1}')[0], 200)
        self.assertEqual((server.seen[-1], posted), (("/act", {"a": 1}), ["demo"]))
        for path, expected in (("/api/plugins/demo/data/echo", 502), ("/api/plugins/demo/data/junk", 502),
                               ("/api/plugins/quota/data/x", 502), ("/api/plugins/demo/data/a/../b", 502),
                               ("/api/plugins/demo/data/x?token=" + console.token, 400)):
            with self.subTest(path):
                self.assertEqual(fetch(path)[0], expected)
        for wrong in (None, "guess", SECRET):
            for path, method in (("/api/plugins", "GET"), ("/api/plugins/demo/data/things", "GET"),
                                 ("/api/plugins/demo/data/act", "POST"), ("/api/plugins/enable", "POST"),
                                 ("/api/plugins/start", "POST"), ("/api/state", "GET")):
                self.assertEqual(fetch(path, method, token=wrong, body=b"{}" if method == "POST" else None)[0], 403)
        self.assertFalse([b for b in bodies if SECRET.encode() in b])

    def test_one_failing_source_does_not_take_the_console_down(self):
        console = ConsoleServer({"get_pending": lambda: 1 / 0}, plugins=self.registry())
        self.addCleanup(console.close)

        def status(path):
            connection = http.client.HTTPConnection("127.0.0.1", console.port, timeout=10)
            connection.request("GET", path, headers={"X-Console-Token": console.token})
            response = connection.getresponse()
            response.read()
            connection.close()
            return response.status

        self.assertEqual((status("/api/nothing"), status("/api/pending"), status("/api/plugins")), (404, 500, 200))


class Installing(Case):
    def test_settings_choose_the_folders_and_remember_switches(self):
        settings = Settings(self.home)
        self.assertEqual(settings.plugin_dirs(), [self.home / "plugins"])
        settings.value["pluginDirs"] = ["extra", str(self.plugins), 5, " "]
        self.assertEqual(settings.plugin_dirs(), [self.home / "extra", self.plugins])
        self.assertEqual(settings.set_plugin_enabled("memory", False), {"memory"})
        self.assertEqual(Settings(self.home).disabled_plugins(), {"memory"})
        self.assertEqual(settings.set_plugin_enabled("memory", True), set())

    def test_installer_copies_every_page_and_plugin_file(self):
        listed = [line for line in (ROOT / "scripts/app-files.txt").read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
        needed = [p for folder in ("ui", "plugins") for p in (ROOT / folder).rglob("*") if p.is_file()]
        needed += list(ROOT.glob("*.py"))
        missing = [p.relative_to(ROOT).as_posix() for p in needed if p.relative_to(ROOT).as_posix() not in listed]
        self.assertEqual(missing, [])
        self.assertEqual([name for name in listed if not (ROOT / name).is_file()], [])
        self.assertEqual(len(listed), len(set(listed)))


if __name__ == "__main__":
    unittest.main()
