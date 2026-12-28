"""「开始使用」页：什么时候出现、各步怎么打勾、收起后不再出现；没装的管家怎么占位；安装来源清单里的字段。"""

import isolation  # noqa: F401  first of all

import json
import os
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

import panel_guide
from panel_data import Settings
from panel_install import Installer, InstallError
from panel_plugins import Registry
from test_plugins import ICON, Case, manifest, panel

ROOT = Path(__file__).resolve().parents[1]


def listed(ident, order, **extra):
    return {"id": ident, "setup": {"order": order, "text": "说明", **extra}, "traces": []}


ENTRIES = [listed("extra", 20, optional=True), listed("main", 10, signIn={"title": "登录", "text": "有哪个登哪个"})]


class World:
    """What is on the computer: which listed managers have their plugin here, and which only their program."""

    def __init__(self, case):
        self.case, self.disk = case, set()
        self.registry = case.registry()
        self.settings = Settings(case.home)
        self.login, self.asked = None, []

    def signed_in(self, ident):
        self.asked.append(ident)
        return self.login

    def look(self):
        self.registry.scan()
        return panel_guide.evaluate(self.settings, self.registry, ENTRIES, self.signed_in, traced=lambda e: e["id"] in self.disk)

    def states(self):
        return [step["state"] for step in self.look()["steps"]]


HIDDEN = {"visible": False, "steps": []}


class WhetherItShows(Case):
    def test_only_a_computer_with_neither_manager_gets_it(self):
        for found, disk in (("main", set()), ("extra", set()), (None, {"main"}), (None, {"extra"})):
            with self.subTest(found=found, disk=disk):
                (self.home / "settings.json").unlink(missing_ok=True)
                if found:
                    self.write(found, manifest(found))
                world = World(self)
                world.disk = set(disk)
                self.assertEqual(world.look(), HIDDEN)
                # Having had one, it never turns up, not even once both are gone.
                world.disk = set()
                if found:
                    (self.plugins / found / "plugin.json").unlink()
                self.assertEqual(world.look(), HIDDEN)
                self.assertEqual(Settings(self.home).guide(), {"state": "closed"})

    def test_nothing_listed_has_no_steps_to_show(self):
        settings = Settings(self.home)
        self.assertEqual(panel_guide.evaluate(settings, self.registry(), [], None), HIDDEN)

    def test_shown_once_it_stays_until_the_steps_are_done(self):
        world = World(self)
        self.assertEqual(world.look()["steps"], [
            {"kind": "install", "id": "main", "text": "说明", "optional": False, "state": "todo"},
            {"kind": "signIn", "id": "main", "title": "登录", "text": "有哪个登哪个", "after": 1, "state": "waiting"},
            {"kind": "install", "id": "extra", "text": "说明", "optional": True, "state": "todo"}])
        self.assertEqual(world.asked, [])  # logins mean nothing before step 1
        world.disk = {"main"}  # the manager is there, its console plugin is not
        self.assertEqual(world.states(), ["partial", "waiting", "todo"])
        self.write("main", "{")
        self.assertEqual(world.states()[0], "partial")  # nor one that cannot be read
        self.write("main", manifest("main"))
        for login, state in ((None, "unknown"), (False, "todo"), (True, "done")):
            world.login = login
            self.assertEqual(world.states(), ["done", state, "todo"])
        self.assertEqual(set(world.asked), {"main"})
        self.write("extra", manifest("extra"))
        self.assertEqual(world.look(), HIDDEN)
        (self.plugins / "main/plugin.json").unlink()
        self.assertFalse(world.look()["visible"])

    def test_skipping_an_optional_step_is_remembered_and_counts(self):
        world = World(self)
        world.look()
        with self.assertRaises(ValueError):
            panel_guide.skip(world.settings, ENTRIES, "main")
        panel_guide.skip(world.settings, ENTRIES, "extra")
        self.assertEqual(world.states()[2], "skipped")
        self.write("main", manifest("main"))
        world.login = True
        self.assertFalse(world.look()["visible"])
        self.assertEqual(Settings(self.home).guide(), {"state": "closed", "skipped": ["extra"]})

    def test_a_skip_from_before_still_counts(self):
        world = World(self)
        world.settings.set_guide(state="open", skipped=True)
        self.assertEqual(world.states()[2], "skipped")

    def test_traces_of_a_program_without_its_plugin(self):
        note, exe = self.home / "note.json", self.home / "x.exe"
        entry = {"traces": [{"file": str(note), "key": "install"}, {"file": "%GUIDE_TEST%\\x.exe"}]}
        with patch.dict(os.environ, {"GUIDE_TEST": str(self.home)}):
            self.assertFalse(panel_guide.traced(entry))
            note.write_text(json.dumps({"install": str(self.home / "gone")}), encoding="utf-8")
            self.assertFalse(panel_guide.traced(entry))
            (self.home / "gone").mkdir()
            self.assertTrue(panel_guide.traced(entry))
            note.write_text("{", encoding="utf-8")
            self.assertFalse(panel_guide.traced(entry))
            exe.write_bytes(b"")
            self.assertTrue(panel_guide.traced(entry))


class InTheConsole(Case):
    """The panel itself on a new computer: first screen, its web interface, and the login states it reads."""

    def setUp(self):
        super().setUp()
        self.root = tk.Tk()
        self.root.withdraw()
        self.views = []
        self.addCleanup(self.close)
        for change in (patch.dict(os.environ, {"USERPROFILE": str(self.home), "LOCALAPPDATA": str(self.home), "AGENT_CONSOLE_FIXED_ROOT": str(self.home)}),
                       patch.object(panel_guide, "run_entries", dict)):  # what this computer starts by itself is not the test's
            change.start()
            self.addCleanup(change.stop)

    def close(self):
        for view in self.views:
            view.close()
        try:
            self.root.destroy()  # a closed panel has already done this
        except tk.TclError:
            pass

    def console(self):
        view = panel.Panel(self.root, self.home, autorefresh=False, start_webview=False,
                           registry_file=self.home / "none.json")
        self.views.append(view)
        return view

    def test_new_computer_first_screen_then_closed_for_good(self):
        view = self.console()
        self.assertEqual(view.snapshot()["page"], "guide")
        data = view._api_guide()
        self.assertEqual([(s["kind"], s["id"], s["state"], s["text"]) for s in data["steps"]], [
            ("install", "herdwarden", "todo", "看各个 AI 账号还剩多少额度，给 AI 派活"),
            ("signIn", "herdwarden", "waiting", "Claude、Codex、Kimi、Antigravity、Pi，有哪个登哪个"),
            ("install", "emulators", "todo", "不用安卓模拟器就跳过")])
        self.assertEqual([(m["id"], m["name"], m["package"]) for m in data["managers"]],
                         [("herdwarden", "Herdwarden", True), ("emulators", "EmuWarden", True)])
        page = view.server.render_index((ROOT / "ui/index.html").read_text(encoding="utf-8"))
        self.assertIn('"guide": {"ok": true, "visible": true', page)
        self.assertEqual(view._api_set_page({"page": "guide"})["page"], "guide")

        self.assertTrue(view._api_guide_action({"action": "skip", "id": "emulators"})["visible"])
        self.assertFalse(view._api_guide_action({"action": "close"})["visible"])
        self.assertEqual(view.snapshot()["page"], "status")
        with self.assertRaises(ValueError):
            view._api_set_page({"page": "guide"})
        with self.assertRaises(ValueError):
            view._api_guide_action({"action": "homepage", "id": "herdwarden"})  # the list names none
        with self.assertRaises(ValueError):
            view._api_guide_action({"action": "other"})

    def test_a_plugin_installed_meanwhile_is_noticed_without_a_restart(self):
        view = self.console()
        before = view._api_guide()["plugins"]
        self.write("herdwarden", manifest("herdwarden"))
        after = view._api_guide()
        self.assertEqual([s["state"] for s in after["steps"]], ["done", "unknown", "todo"])
        self.assertNotEqual(after["plugins"], before)

    def test_installed_computer_never_sees_it(self):
        elsewhere = self.home / "another drive/EmuWarden.exe"
        elsewhere.parent.mkdir()
        elsewhere.write_bytes(b"")
        with patch.object(panel_guide, "run_entries", lambda: {"EmuWarden": f'"{elsewhere}"'}):
            view = self.console()
        self.assertFalse(view._api_guide()["visible"])
        self.assertNotEqual(view.snapshot()["page"], "guide")


class Placeholders(Case):
    """Pages of listed managers that are not on this computer."""

    TITLES = {"status": ("额度", "装上后，这里会显示各个 AI 账号还剩多少额度。"), "map": ("工作台", "装上后，这里会显示在开的 AI 窗口和后台任务，哪件事在等你。"),
              "dispatch": ("派活", "装上后，这里会显示一个活派给哪个账号、哪个模型。"), "emulators": ("模拟器", "装上后，这里会显示本机的安卓模拟器开没开、谁在用。")}

    def look(self, **kwargs):
        registry = self.registry(**kwargs)
        installer = Installer(registry, default_sources=ROOT / "plugins/sources.json", user_sources=self.home / "none.json")
        registry.listing = installer.listing
        registry.scan()
        rows = [r for r in registry.page_data()["plugins"] if r["state"] == "missing"]
        return registry, installer, {r["name"]: [(p["id"], p["title"], p["missing"]) for p in r["pages"]] for r in rows}

    def expected(self, *pages):
        return [(p, *self.TITLES[p]) for p in pages]

    def test_with_none_installed_every_listed_page_says_what_it_will_show(self):
        registry, installer, rows = self.look()
        self.assertEqual(rows, {"Herdwarden": self.expected("status", "map", "dispatch"), "EmuWarden": self.expected("emulators")})
        self.assertEqual(registry.page_ids(), ["status", "map", "dispatch", "emulators"])
        self.assertEqual([(r["id"], r["fills"], r["pages"]) for r in installer.overview()["available"]],
                         [("herdwarden", ["status", "map", "dispatch"], ["额度", "工作台", "派活"]), ("emulators", ["emulators"], ["模拟器"])])

    def test_with_one_installed_only_the_others_are_left(self):
        page = lambda ident, order: {"id": ident, "title": ident, "icon": ICON, "order": order}
        self.write("herdwarden", manifest("herdwarden", pages=[page("status", 10), page("map", 20), page("dispatch", 30)]))
        registry, installer, rows = self.look()
        left = {"EmuWarden": self.expected("emulators")}
        self.assertEqual(rows, left)
        self.assertEqual(registry.page_ids(), ["status", "map", "dispatch", "emulators"])
        self.assertEqual([r["id"] for r in installer.overview()["available"]], ["emulators"])
        # Switched off or broken it is still installed: nobody is told to install it again.
        self.assertEqual(self.look(disabled={"herdwarden"})[2], left)

    def test_a_page_somebody_else_brings_needs_no_place(self):
        self.write("mine", manifest("mine", pages=[{"id": "map", "title": "我的", "icon": ICON, "order": 20}]))
        self.assertEqual(self.look()[2]["Herdwarden"], self.expected("status", "dispatch"))


PAGE = {"id": "p", "title": "页", "icon": ICON, "order": 1, "missing": "装上后显示它"}


class TheShippedList(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)

    def installer(self, *items, default=ROOT / "plugins/sources.json"):
        if items:
            default = self.home / "sources.json"
            default.write_text(json.dumps({"items": list(items)}, ensure_ascii=False), encoding="utf-8")
        registry = Registry(dirs=[self.home / "plugins"])
        return Installer(registry, default_sources=default, user_sources=self.home / "plugin-sources.json")

    def test_it_tells_how_to_install_every_manager_from_its_package(self):
        installer = self.installer()
        self.assertEqual(installer.sources()[1], [])
        managers = installer.managers()
        self.assertEqual([m["id"] for m in managers], ["herdwarden", "emulators"])
        self.assertEqual(managers[0]["traces"], [
            {"file": r"%LOCALAPPDATA%\Herdwarden\location.json", "key": "install"}])
        self.assertEqual(managers[1]["traces"], [
            {"file": r"%LOCALAPPDATA%\EmuWarden\location.json", "key": "installDir"},
            {"file": r"%LOCALAPPDATA%\Programs\EmuWarden\EmuWarden.exe"},
            {"run": "EmuWarden"}])
        for m in managers:
            self.assertTrue(m["guide"]["needs"] and m["guide"]["steps"], m["id"])
            self.assertEqual(m["homepage"], "")
            self.assertIn("从文件安装", m["guide"]["steps"][0]["text"])
            self.assertTrue(any(not t.get("file", "").startswith("%LOCALAPPDATA%\\Programs") for t in m["traces"]), m["id"])  # also when it is elsewhere
        items = json.loads((ROOT / "plugins/sources.json").read_text(encoding="utf-8"))["items"]
        self.assertEqual(items[1]["startup"], [{"run": "EmuWarden"}])
        for item in items:
            version = item["version"]
            project = item["name"].lower()
            self.assertTrue(version)
            self.assertEqual(item["url"], f"https://github.com/Jiuhau/{project}/releases/download/v{version}/{project}-{version}.zip")
            self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")
        # Neither a source folder nor the place a program goes by default is written down as the way to go.
        text = json.dumps([m["guide"] for m in managers], ensure_ascii=False)
        for word in ("源码", "Programs", "publish.ps1", "install.mjs"):
            self.assertNotIn(word, text)

    def lists(self, shipped, mine):
        """A computer whose shipped list holds `shipped` and whose own list holds `mine`."""
        home = Path(tempfile.mkdtemp(dir=self.home))
        (home / "sources.json").write_text(json.dumps({"items": shipped}, ensure_ascii=False), encoding="utf-8")
        (home / "plugin-sources.json").write_text(json.dumps({"items": mine}, ensure_ascii=False), encoding="utf-8")
        registry = Registry(dirs=[home / "plugins"])
        installer = Installer(registry, default_sources=home / "sources.json", user_sources=home / "plugin-sources.json")
        registry.listing = installer.listing
        registry.scan()
        steps = panel_guide.evaluate(Settings(home), registry, installer.managers(), lambda _ident: None)
        return [registry.page_data()["plugins"], installer.managers(), installer.overview()["available"], steps]

    def test_an_entry_only_this_computer_lists_looks_just_like_one_that_ships(self):
        """A manager that is not to be published is written down in the settings folder instead, and nothing changes:
        its page, where that page sits, what the plugin page says about it and its step are all as they were."""
        entry = {"id": "m", "name": "管家", "version": "", "url": "", "sha256": "", "description": "一句话",
                 "pages": [PAGE], "setup": {"order": 30, "text": "要用才装", "optional": True},
                 "traces": [{"file": "~/x"}], "startup": [{"run": "m"}],
                 "guide": {"needs": ["甲"], "steps": [{"text": "点「从文件安装」"}]}}
        other = {"id": "n", "name": "别的管家", "version": "", "url": "", "sha256": "", "description": "两句话",
                 "pages": [{**PAGE, "id": "q", "order": 2}], "setup": {"order": 10, "text": "先装这个"}, "traces": []}
        self.assertEqual(self.lists([other], [entry]), self.lists([other, entry], []))
        self.assertIn("m", json.dumps(self.lists([other], [entry]), ensure_ascii=False))  # it is really there

    def test_the_new_fields_are_checked(self):
        good = {"id": "m", "name": "管家", "description": "", "pages": [PAGE], "homepage": "https://example.com/m",
                "setup": {"order": 1, "text": "一句话"}, "traces": [{"file": "~/x"}], "guide": {"needs": ["甲"], "steps": [{"text": "一"}]}}
        item = Installer._source(good, self.home)
        self.assertEqual((item["homepage"], item["guide"]["steps"]), ("https://example.com/m", [{"text": "一", "commands": []}]))
        for change in ({"pages": "p"}, {"pages": [1]}, {"pages": [{**PAGE, "id": "todo"}]}, {"pages": [{**PAGE, "icon": "<img>"}]},
                       {"pages": [{**PAGE, "missing": ""}]}, {"pages": [PAGE, PAGE]}, {"pages": []},
                       {"setup": {"order": 1}}, {"setup": {"order": "1", "text": "x"}}, {"setup": {"order": 1, "text": "x", "signIn": {"title": "x"}}},
                       {"traces": ["x"]}, {"traces": [{"file": "x", "more": 1}]}, {"homepage": "http://example.com"}, {"homepage": "C:\\x"},
                       {"homepage": 1}, {"guide": []}, {"guide": {"steps": []}}, {"guide": {"steps": [{"text": ""}]}},
                       {"guide": {"steps": [{"text": "一", "commands": "x"}]}}, {"guide": {"steps": [{"text": "一"}], "more": 1}},
                       {"guide": {"needs": [""], "steps": [{"text": "一"}]}}):
            with self.subTest(change), self.assertRaises(InstallError):
                Installer._source({**good, **change}, self.home)

    def test_a_blank_address_means_not_published_and_one_filled_in_must_be_whole(self):
        listed = {"id": "m", "name": "管家", "description": "", "pages": [PAGE], "version": "", "url": "", "sha256": ""}
        self.assertTrue(Installer._source(listed, self.home)["planned"])
        with self.assertRaises(InstallError):
            Installer._source({**listed, "url": "https://example.com/m.zip"}, self.home)
        for change in ({"startup": [{"run": "x", "task": "y"}]}, {"startup": [{"run": 1}]}, {"startup": "x"}, {"traces": [{"run": ""}]},
                       {"traces": [{"run": "x", "file": "y"}]}):
            with self.subTest(change), self.assertRaises(InstallError):
                Installer._source({**listed, **change}, self.home)

    def test_a_published_package_keeps_the_pages_and_an_added_address_keeps_the_instructions(self):
        package = {"version": "1.0.0", "url": "https://example.com/m.zip", "sha256": "a" * 64}
        listed = {"id": "m", "name": "管家", "description": "", "pages": [PAGE], "guide": {"steps": [{"text": "一"}]}}
        installer = self.installer({**listed, **package})
        self.assertEqual([m["package"] for m in installer.managers()], [True])
        installer = self.installer(listed)
        self.assertEqual([m["package"] for m in installer.managers()], [False])
        installer.add_source({"id": "m", "name": "管家", **package})
        self.assertEqual([(m["package"], m["guide"]["steps"][0]["text"]) for m in installer.managers()], [(True, "一")])
        self.assertEqual(installer.listing(), [{"id": "m", "name": "管家", "pages": [PAGE]}])


if __name__ == "__main__":
    unittest.main()
