"""Where the console says it is, and what the doctor and the leftovers make of a computer."""
import isolation  # noqa: F401  first of all

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import panel_doctor
import panel_location
import panel_startup
from panel_data import VERSION, write_json


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.app, self.data = self.home / "app", self.home / "data"
        for folder in (self.app, self.data):
            folder.mkdir()
        change = patch.dict(os.environ, {"AGENT_CONSOLE_FIXED_ROOT": str(self.home / "local")})
        change.start()
        os.environ.pop("AGENT_CONSOLE_DATA_DIR", None)
        self.addCleanup(change.stop)
        write_json(self.app / "local.json", {"dataDir": str(self.data)})

    def note(self):
        return json.loads(panel_location.location_file().read_text(encoding="utf-8"))


class Location(Case):
    def test_it_is_at_its_fixed_place_wherever_the_settings_are(self):
        self.assertFalse(panel_location.publish(self.app))  # not an installed copy
        write_json(self.app / panel_location.INSTALLED, {})
        (self.app / "local.json").rename(self.app / "aside.json")
        with patch.dict(os.environ, {"AGENT_CONSOLE_DATA_DIR": str(self.home / "trying-out")}):
            self.assertFalse(panel_location.publish(self.app))
            self.assertFalse(panel_location.location_file().exists())
            (self.app / "aside.json").rename(self.app / "local.json")
            self.assertTrue(panel_location.publish(self.app))  # the settings folder it was installed with, not the one this run was told
        self.assertEqual(panel_location.location_file(), self.home / "local/AgentConsole/location.json")
        python = str(Path(sys.executable).with_name("python.exe"))
        self.assertEqual(self.note(), {"version": VERSION, "installDir": str(self.app), "dataDir": str(self.data),
                                       "pluginDir": str(self.data / "plugins"), "cli": [python, str(self.app / "console_cli.py")]})
        write_json(self.data / "settings.json", {"pluginDirs": ["more", "plugins"]})
        panel_location.publish(self.app)
        self.assertEqual(self.note()["pluginDir"], str(self.data / "more"))

    def test_a_link_left_by_a_console_that_is_gone_leads_nowhere(self):
        self.assertIsNone(panel_location.ask_console(self.data, {"command": "install"}))
        panel_location.leave_link(self.data, 9, "x")
        self.assertIsNone(panel_location.ask_console(self.data, {"command": "install"}))
        self.assertFalse(panel_location.console_open(self.data))


class Doctor(Case):
    def test_missing_and_changed_files_are_named(self):
        (self.app / "a.py").write_text("a")
        (self.app / "b.py").write_text("b")
        digest = panel_doctor.file_digest(self.app / "a.py")
        look = lambda files: panel_doctor.program_files(self.app, {"version": "1", "files": files})
        self.assertEqual(look({"a.py": digest})["state"], "ok")
        row = look({"a.py": digest, "b.py": digest, "c.py": digest})
        self.assertEqual((row["state"], "缺了 1 个：c.py" in row["text"], "不一样 1 个：b.py" in row["text"], bool(row["fix"])), ("bad", True, True, True))
        self.assertEqual(panel_doctor.program_files(self.app, ["a.py"])["state"], "bad")  # the list as it was before

    def test_the_browser(self):
        def unreadable(_):
            raise OSError
        for version, state in (("159.0.1.2", "ok"), ("117.0.1.2", "bad"), ("", "bad")):
            row = panel_doctor.webview2_works(self.app, lambda _: version)
            self.assertEqual((row["state"], bool(row["fix"])), (state, state == "bad"))
        self.assertEqual(panel_doctor.webview2_works(self.app, unreadable)["state"], "bad")

    def test_shortcuts_that_lead_elsewhere_or_nowhere(self):
        record = {"startMenu": str(self.home), "startup": str(self.home / "startup")}
        script = f'-B "{self.app}\\agent_panel.pyw"'
        look = lambda *found: [row["state"] for row in panel_doctor.shortcuts(self.app, record, lambda paths: {p: f for p, f in zip(paths, found) if f})]
        self.assertEqual(look([sys.executable, script, ""], [sys.executable, script, ""]), ["ok", "ok"])
        self.assertEqual(look(None, None), ["bad", "note"])  # not starting by itself is a choice
        self.assertEqual(look(["C:\\no\\pythonw.exe", script, ""], [sys.executable, "other.pyw", ""]), ["bad", "note"])

    def plugins(self, is_open=False):
        return {row["id"]: row for row in panel_doctor.plugins(Path(panel_doctor.__file__).parent, self.data, is_open)}

    def test_plugins_against_what_was_written_down(self):
        folder = self.data / "plugins"
        manifest = {"name": "n", "version": "2", "apiVersion": 1}
        remote = {"api": {"url": "http://127.0.0.1:9", "tokenFile": "token"}}
        for ident, extra in (("whole", {}), ("other", {}), ("damaged", {}), ("hand", {}), ("broken", {"surprise": 1}), ("silent", remote)):
            write_json(folder / ident / "plugin.json", {"id": ident, **manifest, **extra})
        (folder / "silent/token").write_text("t")
        entry = lambda ident, version="2", **more: {"version": version, "sha256": "", "url": "", "files": {
            "plugin.json": panel_doctor.file_digest(folder / ident / "plugin.json"), **more}}
        write_json(folder / ".install/installed.json", {"plugins": {
            "whole": entry("whole"), "other": entry("other", "1"), "damaged": entry("damaged", **{"ui/x.js": "0"}), "gone": entry("whole"),
            "silent": entry("silent")}})
        before = sorted(str(p) for p in self.data.rglob("*"))
        with patch.object(panel_doctor, "listed", lambda _: []):
            closed, opened = self.plugins(), self.plugins(True)
        states = {ident: closed[f"plugin:{ident}"]["state"] for ident in ("whole", "other", "damaged", "hand", "broken", "gone", "silent")}
        self.assertEqual(states, {"whole": "ok", "other": "bad", "damaged": "bad", "hand": "ok", "broken": "bad", "gone": "bad", "silent": "note"})
        self.assertEqual(opened["plugin:silent"]["state"], "bad")
        self.assertIn("手工放进去的", closed["plugin:hand"]["text"])
        self.assertTrue(all(row["fix"] for row in opened.values() if row["state"] == "bad"))
        self.assertEqual(sorted(str(p) for p in self.data.rglob("*")), before)  # it only looks

    def test_a_note_that_is_out_of_date(self):
        look = lambda: panel_doctor.location(self.app)["state"]
        self.assertEqual(look(), "bad")
        write_json(self.app / panel_location.INSTALLED, {})
        (self.app / panel_location.CLI).write_text("")
        panel_location.publish(self.app)
        self.assertEqual(look(), "ok")
        with patch.dict(os.environ, {"AGENT_CONSOLE_DATA_DIR": str(self.home / "trying-out")}):
            self.assertEqual(look(), "ok")
        for change in ({"version": "0"}, {"installDir": str(self.home)}, {"cli": ["C:\\no\\python.exe", str(self.app / panel_location.CLI)]}):
            with self.subTest(change):
                panel_location.publish(self.app)
                write_json(panel_location.location_file(), {**self.note(), **change})
                self.assertEqual(look(), "bad")

    def test_what_still_starts_by_itself(self):
        entry = {"id": "m", "name": "某管家"}
        gone, there = f'"{self.home / "gone.exe"}"', f'"{sys.executable}"'
        look = lambda command, here=(): panel_doctor.leftovers({}, set(here), [(entry, "run", "Some", command)])[0]
        row = look(gone, ["m"])
        self.assertEqual((row["state"], "gone.exe" in row["text"], "reg delete" in row["fix"]), ("bad", True, True))
        self.assertEqual((look(there)["state"], look(there, ["m"])["state"]), ("note", "ok"))

    def test_the_files_a_command_line_names(self):
        for command, names in ((r'"C:\a b\x.exe" -s', ["x.exe"]), (r"C:\a b\x.exe -s", ["x.exe"]), (r'"C:\p\pythonw.exe" C:\t\s.py serve --state C:\c\d', ["pythonw.exe", "s.py"]),
                               ("explorer", [])):
            with self.subTest(command):
                self.assertEqual([path.name for path in panel_startup.files_in(command)], names)


if __name__ == "__main__":
    unittest.main()
