"""The package and the two scripts in it, for real: packed, unpacked, installed, looked over and taken off again in a temporary
folder, with Windows PowerShell as a user would run them. Nothing here touches the console installed on this computer."""
import isolation  # noqa: F401  first of all

import _winapi
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
import unittest
import zipfile

from test_install import ROOT, Case, sha

sys.path.insert(0, str(ROOT / "scripts"))
import build_package  # noqa: E402

LINK = "Agent 中控台.lnk"


class Whole(Case):
    def setUp(self):
        super().setUp()
        self.unpacked, self.app, self.data = self.home / "unpacked", self.home / "app", self.home / "data"
        self.folder = self.data / "plugins"  # where the helpers for plugins look
        for name in ("start", "boot", "local"):
            (self.home / name).mkdir()
        files = build_package.contents(lambda name: (ROOT / name).read_bytes())
        self.zip, self.release = build_package.pack(self.home / "dist", files, "c" * 40, 1_790_000_000)
        with zipfile.ZipFile(self.zip) as package:
            package.extractall(self.unpacked)

    def shell(self, script, *args, path=None):
        env = {**os.environ, "PATH": path or os.environ["PATH"], "AGENT_CONSOLE_FIXED_ROOT": str(self.home / "local"), "AGENT_CONSOLE_DATA_DIR": str(self.home / "not-this-one")}
        done = subprocess.run([shutil.which("powershell"), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *map(str, args)],
                              capture_output=True, env=env, timeout=120, cwd=self.home, creationflags=subprocess.CREATE_NO_WINDOW)
        return done.returncode, (done.stdout + done.stderr).decode("mbcs", "replace")

    def install(self, *args, ok=True):
        code, said = self.shell(self.unpacked / "install.ps1", "-InstallDir", self.app, "-DataDir", self.data, "-StartMenuDir", self.home / "start",
                                "-StartupDir", self.home / "boot", "-Python", sys.executable, *args)
        if ok:
            self.assertEqual(code, 0, said)
        return code, said

    def uninstall(self, *args, **options):
        return self.shell(self.app / "uninstall.ps1", *args, **options)

    def cli(self, *args):
        env = {**{k: v for k, v in os.environ.items() if k != "AGENT_CONSOLE_DATA_DIR"}, "AGENT_CONSOLE_FIXED_ROOT": str(self.home / "local")}
        note = json.loads((self.home / "local/AgentConsole/location.json").read_text(encoding="utf-8"))
        done = subprocess.run([*note["cli"], *map(str, args), "--json"], capture_output=True, env=env, timeout=100)
        return done.returncode, json.loads(done.stdout)

    def test_the_package_names_what_is_in_it(self):
        with zipfile.ZipFile(self.zip) as package:
            names = set(package.namelist())
            self.assertEqual(json.loads(package.read("release.json")), self.release)
        self.assertEqual(names, {*self.release["files"], "release.json"})
        self.assertLessEqual({"install.ps1", "uninstall.ps1", "console_cli.py", "scripts/app-files.txt"}, names)
        self.assertNotIn("plugin.json", names)  # it is no plugin
        again = build_package.pack(self.home / "dist", build_package.contents(lambda name: (ROOT / name).read_bytes()), "c" * 40, 1_790_000_000)
        self.assertEqual(sha(again[0]), sha(self.zip))
        with self.assertRaisesRegex(SystemExit, "VERSION"):
            build_package.pack(self.home / "dist", {"a": b"other"}, "d" * 40, 1_790_000_000)

    def test_what_there_is_to_read_leads_to_nothing_that_is_missing(self):
        with zipfile.ZipFile(self.zip) as package:
            names, lost = set(package.namelist()), []
            pages = [name for name in names if name.endswith(".md")]
            for page in pages:
                text = re.sub(r"```.*?```|`[^`\n]*`", "", package.read(page).decode("utf-8"), flags=re.S)
                for target in re.findall(r"\]\(<?([^)>\s]+)|(?:src|href)=\"([^\"]+)", text):
                    target = "".join(target).partition("#")[0]
                    if target and not re.match(r"[a-z]+:", target) and posixpath.normpath(posixpath.join(posixpath.dirname(page), target)) not in names:
                        lost.append(f"{page} → {target}")
        self.assertEqual((lost, {"README.md", "docs/plugin-contract.md"} <= set(pages)), ([], True))

    def test_a_damaged_package_and_an_unfit_python_are_refused_in_plain_words(self):
        for name, prints, words in (("none.exe", None, "没有找到能用的 Python"), ("old.cmd", "3.11\n@echo tk", "太旧（3.11"), ("bare.cmd", "3.13", "没有带 Tkinter")):
            with self.subTest(words):
                if prints:
                    (self.home / name).write_text("@echo " + prints)
                code, said = self.shell(self.unpacked / "install.ps1", "-InstallDir", self.app, "-StartMenuDir", self.home / "start",
                                        "-StartupDir", self.home / "boot", "-Python", self.home / name)
                self.assertEqual((code, words in said, "winget install Python.Python.3.13" in said, "At line" in said), (1, True, True, False), said)
        (self.unpacked / "ui/app.js").write_text("cut short")
        code, said = self.install(ok=False)
        self.assertEqual((code, "安装包不完整" in said and "ui/app.js" in said, self.app.exists()), (1, True, False), said)

    def test_installed_looked_over_upgraded_and_taken_off_with_its_plugins(self):
        self.install()
        code, report = self.cli("doctor")
        self.assertEqual((code, report["installed"], report["commit"]), (0, True, "c" * 40), report["message"])
        self.assertTrue((self.home / "start" / LINK).is_file() and (self.home / "boot" / LINK).is_file())

        # An upgrade: what the version before had more of goes, and so does what older ones left behind.
        listed = json.loads((self.app / "installed-files.json").read_text(encoding="utf-8"))
        listed["files"]["ui/old-page.js"] = "0"
        (self.app / "installed-files.json").write_text(json.dumps(listed), encoding="utf-8")
        for name in ("ui/old-page.js", "dsh_auth.mjs", "dsh_auth_plugin/plugin.mjs", "assets/dsh.png", "__pycache__/x.pyc", "mine.txt"):
            (self.app / name).parent.mkdir(exist_ok=True)
            (self.app / name).write_text("x")
        self.install("-NoAutostart")
        self.assertEqual([name for name in ("ui/old-page.js", "dsh_auth.mjs", "dsh_auth_plugin", "assets/dsh.png", "__pycache__") if (self.app / name).exists()], [])
        (self.app / "ui/app.js").write_text("spoiled")
        code, report = self.cli("doctor")
        self.assertEqual((code, [c["id"] for c in report["checks"] if c["state"] == "bad"]), (1, ["files"]), report["message"])

        code, done = self.cli("plugin", "install", self.package())
        self.assertEqual((code, self.version_running()), (0, "1.0.0"), done)
        (self.folder / "demo/data/settings.txt").write_text("mine")
        code, said = self.uninstall()
        self.assertEqual((code, "只是预演" in said, "示例管家" in said, self.version_running()), (0, True, True, "1.0.0"), said)
        self.assertTrue((self.app / "agent_panel.pyw").is_file())

        code, said = self.uninstall("-Apply")
        self.assertEqual(code, 0, said)
        self.assertIsNone(self.version_running())
        self.assertEqual((self.data / "trace.txt").read_text().split()[-1], "uninstall:1.0.0:1")
        self.assertEqual((self.folder / ".install/kept/demo/data/settings.txt").read_text(), "mine")
        self.assertEqual([p.name for p in self.app.iterdir()], ["mine.txt"])
        self.assertIn("示例管家」执行卸载命令", said)
        self.assertIn("卸好了", said)
        self.assertEqual([*self.home.rglob("*.lnk"), *(self.home / "local").glob("AgentConsole*")], [])

    def test_an_upgrade_leaves_the_start_at_login_as_the_user_has_it(self):
        there = (self.home / "boot" / LINK).is_file
        for args, wanted, words in ((("-NoAutostart",), False, ""), ((), False, "-Autostart"), (("-Autostart",), True, ""), ((), True, "")):
            with self.subTest(args=args, wanted=wanted):
                said = self.install(*args)[1]
                self.assertEqual((there(), words in said), (wanted, True), said)

    def test_removing_the_data_never_reaches_through_a_link(self):
        self.install()
        outside = self.home / "on another drive"
        (outside / "deep").mkdir(parents=True)
        (outside / "deep/precious.txt").write_text("keep me")
        for link in (self.data / "linked", self.folder / "by-hand/data"):
            link.parent.mkdir(parents=True, exist_ok=True)
            _winapi.CreateJunction(str(outside), str(link))
        (self.folder / "by-hand/plugin.json").write_text(json.dumps({"id": "by-hand", "name": "手工的", "version": "1", "apiVersion": 1}), encoding="utf-8")
        self.assertEqual(self.cli("plugin", "install", self.package())[0], 0)
        said = self.uninstall("-RemoveData")[1]
        self.assertIn("只删联接", said)
        self.assertIn("手工的", said)
        code, said = self.uninstall("-RemoveData", "-Apply")
        self.assertEqual(code, 0, said)
        self.assertEqual((self.data.exists(), self.app.exists(), self.version_running()), (False, False, None), said)
        self.assertEqual((outside / "deep/precious.txt").read_text(), "keep me")

    def test_a_stop_command_that_never_ends_does_not_stop_the_removal(self):
        self.install()
        # It runs in the folder that is to go, and so does what it started: both have to be ended.
        folder = self.folder / "by-hand"
        folder.mkdir(parents=True)
        (folder / "sleep.py").write_text("import subprocess, sys, time\nif len(sys.argv) < 2: subprocess.Popen([sys.executable, __file__, 'child'])\ntime.sleep(90)")
        (folder / "plugin.json").write_text(json.dumps({"id": "by-hand", "name": "手工的", "version": "1", "apiVersion": 1,
                                                        "manage": {"stop": {"command": [sys.executable, "-B", "sleep.py"]}}}), encoding="utf-8")
        code, said = self.uninstall("-RemoveData", "-Apply")
        self.assertEqual((code, self.data.exists(), self.app.exists()), (0, False, False), said)
        self.assertEqual(("最多等待 20 秒" in said, "停止命令超时" in said, "卸好了" in said, "Traceback" in said), (True, True, True, False), said)

    def test_the_note_goes_when_the_folder_is_reached_through_a_link(self):
        real = self.home / "elsewhere"
        real.mkdir()
        _winapi.CreateJunction(str(real), str(self.home / "way"))
        self.app = self.home / "way/app"
        self.install()
        note = self.home / "local/AgentConsole/location.json"
        self.assertEqual(json.loads(note.read_text(encoding="utf-8"))["installDir"], str(real / "app"))
        code, said = self.uninstall("-Apply")
        self.assertEqual((code, (real / "app").exists(), note.exists()), (0, False, False), said)

    def test_a_settings_folder_in_use_is_not_called_done(self):
        self.install()
        with (self.data / "held.txt").open("w"):
            code, said = self.uninstall("-RemoveData", "-Apply")
        self.assertEqual((code, self.data.exists(), self.app.exists()), (1, True, False), said)
        self.assertEqual(("held.txt" in said, "未能完全删除" in said, "手动删" in said, "卸好了" in said), (True, True, True, False), said)

    def test_the_note_goes_without_python_too_but_not_one_of_another_copy(self):
        note = self.home / "local/AgentConsole/location.json"
        for other in (False, True):
            with self.subTest(other=other):
                self.install()
                record = json.loads((self.app / "installed-files.json").read_text(encoding="utf-8-sig"))
                (self.app / "installed-files.json").write_text(json.dumps({**record, "python": str(self.home / "gone.exe")}), encoding="utf-8")
                if other:
                    note.write_text(json.dumps({"installDir": str(self.home / "another")}), encoding="utf-8")
                code, said = self.uninstall("-Apply", "-SkipPlugins", path=f"{os.environ['SystemRoot']}\\System32")
                self.assertEqual((code, self.app.exists(), note.exists(), note.parent.exists()), (0, False, other, other), said)

    def test_a_settings_folder_that_held_other_things_before_is_not_deleted(self):
        self.data.mkdir()
        (self.data / "letters.txt").write_text("x")
        self.install()
        code, said = self.uninstall("-RemoveData", "-Apply")
        self.assertEqual((code, "不自动删" in said, (self.data / "letters.txt").exists(), self.app.exists()), (0, True, True, False), said)
        self.assertEqual(("没删，原因在上面" in said, "卸好了" in said), (True, False), said)

    def test_a_plugin_that_does_not_go_keeps_the_console_here(self):
        self.install()
        path = self.package(service=False, files={"no.py": "raise SystemExit(5)"}, manifest={"manage": {"uninstall": {"command": [sys.executable, "no.py"]}}})
        self.assertEqual(self.cli("plugin", "install", path)[0], 0)
        code, said = self.uninstall("-Apply")
        self.assertEqual((code, "退出码 5" in said, "-SkipPlugins" in said), (1, True, True), said)
        self.assertEqual(self.cli("plugin", "list")[1]["plugins"][0]["id"], "demo")
        code, said = self.uninstall("-Apply", "-SkipPlugins")
        self.assertEqual((code, self.app.exists(), (self.folder / "demo/plugin.json").is_file()), (0, False, True), said)


if __name__ == "__main__":
    unittest.main()
