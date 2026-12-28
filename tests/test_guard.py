"""The tests stay out of the real places, and what they start does too."""
import isolation

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import winreg

import panel_config
import panel_guard
import panel_launch
import panel_location
import panel_plugins
import panel_startup
from panel_data import write_json

ROOT = isolation.ROOT
HIDDEN = {"creationflags": subprocess.CREATE_NO_WINDOW}


class Guard(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.real = self.home / "real"  # stands in for the real ones: were the guard broken, this test must do no harm
        self.real.mkdir()
        (self.real / "kept.json").write_text("{}")
        change = patch.dict(os.environ, {panel_guard.PROTECTED: os.environ[panel_guard.PROTECTED] + "|" + str(self.real)})
        change.start()
        self.addCleanup(change.stop)

    def untouched(self):
        self.assertEqual([(p.name, p.read_text()) for p in self.real.iterdir()], [("kept.json", "{}")])

    def test_the_real_places_are_the_ones_out_of_bounds(self):
        places = os.environ[panel_guard.PROTECTED].split("|")
        local, home = isolation.LOCAL, isolation.HOME
        for place in (local / "AgentConsole/location.json", local / "Programs/AgentConsole/x", home / ".agents/agents-registry.json",
                      isolation.MENU / "Agent 中控台.lnk", home / ".claude/.credentials.json", home / ".codex/auth.json", *map(Path, places)):
            with self.subTest(place), self.assertRaises(panel_guard.ProtectedPlace):
                panel_guard.check(place)
        self.assertFalse(panel_location.location_file().is_relative_to(local / "AgentConsole"))
        self.assertFalse(panel_config.data_root(self.home).is_relative_to(local / "AgentConsole"))

    def test_what_is_to_be_protected_is_found_or_nothing_runs(self):
        link, app = self.home / "Agent 中控台.lnk", self.home / "app"
        self.assertEqual(isolation.installed_folders([self.home]), [])  # not installed on this computer
        link.write_text("no shortcut")
        with self.assertRaises((RuntimeError, OSError, ValueError)):
            isolation.installed_folders([self.home])
        link.unlink()
        script = "$l=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK);$l.TargetPath=$env:EXE;$l.WorkingDirectory=$env:APP;$l.Save()"
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, timeout=60, **HIDDEN,
                       env={**os.environ, "LINK": str(link), "EXE": sys.executable, "APP": str(app)})
        self.assertEqual(isolation.installed_folders([self.home]), [app])  # taken off, its shortcut forgotten
        app.mkdir()
        with self.assertRaises(OSError):
            isolation.installed_folders([self.home])  # which settings folder it uses is not known
        write_json(app / "local.json", {"dataDir": str(self.home / "data")})
        self.assertEqual(isolation.installed_folders([self.home]), [app, self.home / "data"])
        registry = self.home / "registry.json"
        write_json(registry, {"accounts": [{"home": str(self.home / "one")}, {"home": "~/two"}, {}]})
        self.assertEqual(isolation.account_folders(registry)[-2:], [self.home / "one", isolation.HOME / "two"])
        registry.write_text("{")
        with self.assertRaises(ValueError):
            isolation.account_folders(registry)

    def test_a_program_that_knows_nothing_of_the_guard_is_told_of_no_real_place(self):
        done = subprocess.run([sys.executable, "-B", "-c", "import json, os; print(json.dumps([dict(os.environ), os.path.expanduser('~')]))"],
                              capture_output=True, timeout=60, **HIDDEN)
        given, home = json.loads(done.stdout)
        self.assertEqual(Path(home), isolation.STAND_IN)
        for name in ("USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA"):
            self.assertTrue(Path(given[name]).is_relative_to(isolation.STAND_IN), name)
        self.assertEqual([name for name in given if name.startswith(("AGENT", "CLAUDE", "CODEX", "HERDR", "KIMI", "GEMINI", "AGY"))
                          and name not in (panel_guard.FIXED_ROOT, panel_guard.PROTECTED)], [])

    def test_the_page_tests_only_read(self):
        """Node is not watched either, so they must have nothing to watch."""
        for file in (ROOT / "tests").glob("*.mjs"):
            text = file.read_text(encoding="utf-8")
            brought = {line for line in text.splitlines() if re.match(r"\s*import\b|.*\b(require|import)\(", line)}
            self.assertLessEqual(brought, {f"import {what} from 'node:{name}';" for what, name in (
                ("{ test }", "test"), ("assert", "assert/strict"), ("{ readFileSync }", "fs"),
                ("{ existsSync, readFileSync }", "fs"), ("{ runInNewContext }", "vm"))}, file.name)

    def test_every_way_to_change_something_there_is_stopped(self):
        import _winapi
        kept, mine = self.real / "kept.json", self.home / "mine"
        mine.write_text("x")
        _winapi.CreateJunction(str(self.real), str(self.home / "detour"))
        for name, act in {
            "write": lambda: kept.write_text("x"), "append": lambda: open(kept, "a"), "in place": lambda: open(kept, "r+b"), "json": lambda: write_json(kept, 1),
            "replace": lambda: os.replace(mine, kept), "move away": lambda: os.rename(kept, mine), "delete": kept.unlink, "folder": lambda: (self.real / "x").mkdir(),
            "tree": lambda: shutil.rmtree(self.real), "log": lambda: panel_launch.open_log(self.real / "x.log"),
            "through a link": lambda: (self.home / "detour/kept.json").write_text("x"), "other spelling": lambda: Path(str(kept).upper()).write_text("x"),
        }.items():
            with self.subTest(name), self.assertRaises(panel_guard.ProtectedPlace):
                act()
        self.untouched()
        self.assertEqual(kept.read_text(), "{}")  # looking is fine
        (self.home / "really").write_text("next door is fine too")

    def test_programs_started_by_a_test_are_stopped_as_well(self):
        run = lambda *args, **env: subprocess.run(args, capture_output=True, env={**os.environ, **env}, timeout=60, cwd=self.home, **HIDDEN)
        done = run(sys.executable, "-B", "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); import console_cli; open({str(self.real / 'x')!r}, 'w')")
        self.assertIn(b"ProtectedPlace", done.stderr)
        # The scripts, given the wrong folder in each of the places they write to, or told of no other place at all.
        given = {"-InstallDir": self.home / "app", "-DataDir": self.home / "data", "-StartMenuDir": self.home / "menu", "-StartupDir": self.home / "boot"}
        for name in given:
            with self.subTest(name):
                args = [str(part) for pair in {**given, name: self.real / "deep"}.items() for part in pair]
                done = run("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1"), "-Python", sys.executable, *args)
                self.assertEqual((done.returncode, (self.home / "app").exists()), (1, False))
        done = run("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1"), AGENT_CONSOLE_FIXED_ROOT=str(self.real))
        self.assertIn("已拦下", done.stdout.decode("mbcs", "replace"))
        self.untouched()

    def test_nothing_that_runs_outside_the_trial_is_acted_on(self):
        """The one here is in a protected place, the other merely not in a temporary folder."""
        plugin = lambda folder: SimpleNamespace(folder=folder, id="x", manage={"stop": {"command": ["x"]}}, api={"url": "http://127.0.0.1:9"})
        with patch.object(panel_location, "read_json", side_effect=AssertionError), patch.object(panel_plugins, "read_token", side_effect=AssertionError):
            for folder in (self.real, ROOT / "tests"):
                for name, act in {"hand over": lambda: panel_location.ask_console(folder, {"command": "remove"}), "look for": lambda: panel_location.console_open(folder),
                                  "run": lambda: panel_launch.launch(plugin(folder), ["x"], "stop", popen=self.fail),
                                  "speak to": lambda: panel_plugins.request(plugin(folder), "POST", "/x")}.items():
                    with self.subTest(name, folder=folder), self.assertRaises(panel_guard.ProtectedPlace):
                        act()
        panel_guard.ours(self.home)
        with patch.dict(os.environ):  # for a user there is no such limit
            del os.environ[panel_guard.FIXED_ROOT], os.environ[panel_guard.PROTECTED]
            panel_guard.ours(ROOT)
        for args in (["console_cli.py", "plugin", "remove", "x"], ["console_cli.py", "plugin", "list"], ["console_cli.py", "doctor"],
                     ["panel_uninstall.py", "plugins"], ["agent_panel.pyw", "--no-activate"]):
            with self.subTest(args):
                done = subprocess.run([sys.executable, "-B", str(ROOT / args[0]), *args[1:]], capture_output=True, timeout=60, **HIDDEN,
                                      env={**os.environ, "AGENT_CONSOLE_DATA_DIR": str(self.real)})
                self.assertEqual((done.returncode, b"ProtectedPlace" in done.stderr), (1, True), done.stderr)
        self.untouched()

    def test_what_starts_with_windows_is_looked_for_under_names_of_the_trial(self):
        self.assertNotIn(panel_startup.RUN_KEY.casefold(), panel_startup.run_key().casefold())
        self.assertEqual(panel_startup.run_entries(), {})
        parent = panel_startup.run_key().rpartition("\\")[0]
        self.addCleanup(lambda: (winreg.DeleteKey(winreg.HKEY_CURRENT_USER, panel_startup.run_key()), winreg.DeleteKey(winreg.HKEY_CURRENT_USER, parent)))
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, panel_startup.run_key()) as key:
            winreg.SetValueEx(key, "Some", 0, winreg.REG_SZ, "x.exe")
        asked = []
        entry = {"startup": [{"run": "Some"}, {"task": "Other"}]}
        with patch.object(panel_startup.subprocess, "run", side_effect=lambda args, **_: asked.append(args) or SimpleNamespace(returncode=1)):
            self.assertEqual(panel_startup.listed([entry]), [(entry, "run", "Some", "x.exe")])
        self.assertEqual([args[3] for args in asked], [panel_startup.task_name("Other")])
        self.assertIn("AgentConsoleTrial-", asked[0][3])
        for kind, name in (("run", "Some"), ("task", "Other")):
            self.assertIn("AgentConsoleTrial-", panel_startup.how_to_remove(kind, name))
        with patch.dict(os.environ):
            del os.environ[panel_guard.FIXED_ROOT]
            self.assertEqual((panel_startup.run_key(), panel_startup.task_name("Other")), (panel_startup.RUN_KEY, "Other"))

    def test_without_a_named_place_nothing_is_written(self):
        """What is found by guessing is only for looking."""
        self.assertIsNone(panel_config.named_data_root(self.home))
        env = {key: value for key, value in os.environ.items() if key != "AGENT_CONSOLE_DATA_DIR"}
        for args in (["console_cli.py", "plugin", "install", "x.zip"], ["console_cli.py", "plugin", "remove", "x"], ["agent_panel.pyw", "--background"],
                     ["panel_uninstall.py", "data"], ["panel_location.py", "publish"]):
            with self.subTest(args):
                done = subprocess.run([sys.executable, "-B", str(ROOT / args[0]), *args[1:]], capture_output=True, env=env, timeout=60, **HIDDEN)
                self.assertNotEqual(done.returncode, 0)
        self.assertEqual(list(Path(os.environ[panel_guard.FIXED_ROOT]).rglob("*")), [])
        write_json(self.home / panel_location.INSTALLED, {})
        write_json(self.home / "local.json", {"dataDir": str(self.home / "data")})
        with patch.dict(os.environ):
            del os.environ[panel_guard.FIXED_ROOT]
            os.environ.pop("LOCALAPPDATA", None)
            self.assertFalse(panel_location.publish(self.home))

    def test_every_test_file_begins_with_the_isolation(self):
        for file in (ROOT / "tests").glob("test_*.py"):
            first = next(line for line in file.read_text(encoding="utf-8").splitlines() if line.startswith(("import ", "from ")))
            self.assertTrue(first.startswith("import isolation"), file.name)


if __name__ == "__main__":
    unittest.main()
