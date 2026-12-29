"""Installing, updating and removing plugins: real zip packages, a real little service, a made-up download address."""

import isolation  # noqa: F401  first of all

from contextlib import contextmanager
import ctypes
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import DEFAULT, patch
import zipfile

from console_server import ConsoleServer
import own_process
import panel_doctor
import panel_install
import panel_location
from panel_install import InstallError, Installer, fetch, location, unpack
from panel_plugins import Registry, parse_manifest

ROOT = Path(__file__).resolve().parents[1]
ICON = '<svg width="16" height="16" viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="7"/></svg>'

# The plugin's own long-running program. It holds its folder open (like a real one) until it is stopped.
SERVICE = '''
import json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
meta = json.load(open("plugin.json", encoding="utf-8"))
os.makedirs("run", exist_ok=True)
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        ok = self.headers.get("Authorization") == "Bearer service-token" and not os.path.exists("broken")
        body = json.dumps({"version": meta["version"]}).encode()
        self.send_response(200 if ok else 500)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
server = ThreadingHTTPServer(("127.0.0.1", int(meta["api"]["url"].rsplit(":", 1)[1])), Handler)
open("run/token", "w").write("service-token")
open("run/pid", "w").write(str(os.getpid()))
server.serve_forever()
'''
STOP = f'''
import os, sys
sys.path.append({str(ROOT / "tests")!r})
from own_process import end
if end("run/pid"):
    os.remove("run/pid")
'''
# install / update / uninstall: leaves a trace outside the folder, and fails when the package says so
SETUP = '''
import os, sys
action = os.environ["AGENT_CONSOLE_ACTION"]
with open(os.path.join(os.environ["AGENT_CONSOLE_PLUGIN_DIR"], "..", "..", "trace.txt"), "a") as out:
    out.write(action + ":" + open("release.txt").read() + ":" + os.environ["AGENT_CONSOLE_KEEP_DATA"] + "\\n")
if action == "install":
    os.makedirs("data", exist_ok=True)
    if not os.path.exists("data/settings.txt"):
        open("data/settings.txt", "w").write("fresh")
if os.path.exists("slow-" + action):
    import time
    time.sleep(3)
    open("written-late.txt", "w").write("x")
    time.sleep(60)
if action == "uninstall" and os.path.exists("exports"):
    open("data-export.txt", "w").write("exported")
if os.path.exists("fail-" + action):
    if action == "uninstall":
        os.remove("data/settings.txt")
    sys.exit(3)
'''


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.folder = self.home / "plugins"
        self.packages = self.home / "packages"
        self.packages.mkdir()
        self.port = free_port()
        self.installers = []
        self.addCleanup(self.stop_service)
        self.default = self.home / "sources.json"
        self.user = self.home / "plugin-sources.json"
        self.items = []

    def stop_service(self):
        # What the console started it still holds: it may not have written its pid file yet.
        for installer in self.installers:
            for process in installer._started.values():
                installer._kill(process)
        for pid_file in self.folder.rglob("pid"):
            own_process.end(pid_file)
        time.sleep(0.2)

    def installer(self, **kwargs):
        registry = Registry(dirs=[self.folder])
        installer = Installer(registry, default_sources=self.default, user_sources=self.user, proxies={},
                              health_seconds=30, command_seconds=120, **kwargs)
        registry.hold = installer.held
        installer.on_change = registry.scan
        registry.scan()
        self.installers.append(installer)
        return installer

    def package(self, version="1.0.0", ident="demo", files=None, service=True, manifest=None, wrap=""):
        """A zip in the packages folder and its entry in the default list."""
        data = {"id": ident, "name": "示例管家", "version": version, "apiVersion": 1,
                "pages": [{"id": ident, "title": "示例页", "icon": ICON, "order": 90}]}
        content = {}
        if service:
            run = lambda *a: {"command": [sys.executable, "-B", *a]}
            data.update(api={"url": f"http://127.0.0.1:{self.port}", "tokenFile": "run/token"}, userData=["data"],
                        manage={"start": run("service.py"), "stop": run("stop.py"), "install": run("setup.py"),
                                "uninstall": run("setup.py"), "health": {"path": "/health"}})
            content = {"service.py": SERVICE, "stop.py": STOP, "setup.py": SETUP, "release.txt": version}
        data.update(manifest or {})
        content["plugin.json"] = json.dumps(data, ensure_ascii=False)
        content.update(files or {})
        path = self.packages / f"{ident}-{version}.zip"
        with zipfile.ZipFile(path, "w") as out:
            for name, text in content.items():
                out.writestr(wrap + name, text)
        self.list({"id": ident, "name": "示例管家", "version": version, "url": f"packages/{path.name}", "sha256": sha(path),
                   "description": "测试用"})
        return path

    def list(self, item):
        self.items = [i for i in self.items if i["id"] != item["id"]] + [item]
        self.default.write_text(json.dumps({"items": self.items}, ensure_ascii=False), encoding="utf-8")

    def do(self, installer, action, ident="demo", **kwargs):
        plan = installer.plan(ident, action)
        return installer.apply(ident, action, plan["token"], wait=True, **kwargs)

    def trace(self):
        path = self.home / "trace.txt"
        return path.read_text().split() if path.exists() else []

    def version_running(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request("GET", "/health", headers={"Authorization": "Bearer service-token"})
            return json.loads(connection.getresponse().read())["version"]
        except OSError:
            return None
        finally:
            connection.close()

    def tree(self):
        """Everything that is in the plugin folder apart from the installer's own logs and lock."""
        return sorted(p.relative_to(self.folder).as_posix() for p in self.folder.rglob("*")
                      if p.relative_to(self.folder).parts[:2] not in ((".install", "logs"), (".install", "lock"))
                      and p.name != ".install")

    def assert_nothing_installed(self, installer):
        self.assertFalse((self.folder / "demo").exists())
        self.assertFalse((self.folder / ".install/journal.json").exists())
        self.assertFalse((self.folder / ".install/staging").exists())
        self.assertIsNone(installer.registry.get("demo"))
        self.assertEqual(installer.overview()["managed"], {})


class Lifecycle(Case):
    def test_plan_says_what_changes_and_downloads_nothing(self):
        path = self.package()
        path.unlink()  # planning must not need the package
        installer = self.installer()
        plan = installer.plan("demo", "install")
        text = " ".join(plan["lines"])
        self.assertIn(str(self.folder / "demo"), text)
        self.assertIn("demo-1.0.0.zip", text)
        self.assertFalse((self.folder / "demo").exists())
        self.assertEqual([a["id"] for a in installer.overview()["available"]], ["demo"])

    def test_install_update_uninstall_keeps_the_users_data(self):
        self.package(wrap="demo-1.0.0/", files={"old-only.txt": "1"})
        installer = self.installer()
        result = self.do(installer, "install")
        self.assertTrue(result["ok"], result["message"])
        target = self.folder / "demo"
        self.assertEqual((self.version_running(), installer.registry.get("demo").version), ("1.0.0", "1.0.0"))
        self.assertEqual(self.trace(), ["install:1.0.0:1"])
        (target / "data/settings.txt").write_text("mine")
        (target / "notes.txt").write_text("written while running")

        self.package("2.0.0")
        row = installer.overview()["managed"]["demo"]
        self.assertEqual((row["version"], row["updateTo"]), ("1.0.0", "2.0.0"))
        self.assertIn("data/（1 个文件）", installer.plan("demo", "update")["keeps"])
        result = self.do(installer, "update")
        self.assertTrue(result["ok"], result["message"])
        self.assertEqual(self.version_running(), "2.0.0")
        self.assertEqual(((target / "data/settings.txt").read_text(), (target / "notes.txt").read_text()), ("mine", "written while running"))
        self.assertFalse((target / "old-only.txt").exists())
        previous = self.folder / ".install/previous/demo"
        self.assertEqual((previous / "release.txt").read_text(), "1.0.0")
        self.assertEqual((previous / "data/settings.txt").read_text(), "mine")

        plan = installer.plan("demo", "uninstall")
        self.assertTrue(plan["canDeleteData"])
        self.assertIn("data/（1 个文件）", plan["keeps"])
        self.assertIn("notes.txt", plan["keeps"])
        result = self.do(installer, "uninstall")
        self.assertTrue(result["ok"], result["message"])
        self.assertIsNone(self.version_running())
        self.assertFalse(target.exists())
        self.assertFalse(previous.exists())
        kept = self.folder / ".install/kept/demo"
        self.assertEqual((kept / "data/settings.txt").read_text(), "mine")
        self.assertFalse((kept / "service.py").exists())
        self.assertEqual(self.trace()[-1], "uninstall:2.0.0:1")

        preview = " ".join(installer.plan("demo", "install")["lines"])
        self.assertIn("将恢复上次卸载保留的数据", preview)
        self.assertIn(str(kept), preview)
        self.assertNotRegex(preview, r"[{}]")
        self.assertTrue(self.do(installer, "install")["ok"])
        self.assertEqual((target / "data/settings.txt").read_text(), "mine")
        self.assertFalse(kept.exists())
        result = self.do(installer, "uninstall", delete_data=True)
        self.assertTrue(result["ok"], result["message"])
        self.assertEqual(self.trace()[-1], "uninstall:2.0.0:0")
        self.assertFalse(target.exists())
        self.assertFalse(kept.exists())

    def test_files_behind_a_link_are_never_copied_or_deleted(self):
        import _winapi
        self.package(service=False)
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        outside = self.home / "my-documents"
        outside.mkdir()
        (outside / "precious.txt").write_text("keep me")
        _winapi.CreateJunction(str(outside), str(self.folder / "demo/linked"))
        self.assertTrue(self.do(installer, "uninstall", delete_data=True)["ok"])
        self.assertEqual((outside / "precious.txt").read_text(), "keep me")

    def test_a_folder_the_user_pointed_elsewhere_survives_an_update(self):
        import _winapi
        self.package(service=False, manifest={"userData": ["data"]}, files={"data/default.txt": "shipped"})
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        outside = self.home / "on-another-drive"
        outside.mkdir()
        (outside / "mine.txt").write_text("mine")
        data = self.folder / "demo/data"
        shutil.rmtree(data)
        _winapi.CreateJunction(str(outside), str(data))
        self.package("2.0.0", service=False, manifest={"userData": ["data"]}, files={"data/default.txt": "shipped"})
        result = self.do(installer, "update")
        self.assertTrue(result["ok"], result["message"])
        self.assertTrue(os.path.isjunction(data))
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["mine.txt"])
        self.assertTrue(self.do(installer, "uninstall")["ok"])
        self.assertTrue(self.do(installer, "install")["ok"])
        self.assertEqual((data / "mine.txt").read_text(), "mine")

    def test_a_listed_manager_fills_its_page_and_leaves_the_place_again(self):
        page = {"id": "desk", "title": "看板", "icon": ICON, "order": 40}
        self.package(service=False, manifest={"pages": [page]})
        item = json.loads(self.default.read_text(encoding="utf-8"))["items"][0]
        self.list({**item, "pages": [{**page, "missing": "装上后显示看板"}]})
        installer = self.installer()
        installer.registry.listing = installer.listing
        state = lambda: [(r["id"], r["state"]) for r in installer.registry.scan().page_data()["plugins"]]
        self.assertEqual(state(), [("demo", "missing")])
        self.assertTrue(self.do(installer, "install")["ok"])
        self.assertEqual(state(), [("demo", "ok")])
        self.assertTrue(self.do(installer, "uninstall")["ok"])
        self.assertEqual(state(), [("demo", "missing")])

    def test_a_plugin_installed_by_itself_is_left_alone(self):
        self.package(service=False)
        (self.folder / "demo").mkdir(parents=True)
        (self.folder / "demo/plugin.json").write_text(json.dumps({"id": "demo", "name": "自己装的", "version": "0.1", "apiVersion": 1}))
        installer = self.installer()
        for action in ("install", "update", "uninstall"):
            with self.subTest(action), self.assertRaises(InstallError):
                installer.plan("demo", action)
        self.assertEqual(installer.overview()["managed"]["demo"], {"version": "0.1", "updateTo": "", "canUninstall": False})

    def test_its_own_uninstall_command_is_offered_for_one_installed_by_itself(self):
        target = self.folder / "demo"
        target.mkdir(parents=True)
        (target / "release.txt").write_text("own")
        (target / "setup.py").write_text(SETUP)
        (target / "plugin.json").write_text(json.dumps({"id": "demo", "name": "n", "version": "0.1", "apiVersion": 1,
                                                        "manage": {"uninstall": {"command": [sys.executable, "-B", "setup.py"]}}}))
        installer = self.installer()
        self.assertIn("手动安装", " ".join(installer.plan("demo", "uninstall")["lines"]))
        self.assertTrue(self.do(installer, "uninstall")["ok"])
        self.assertEqual(self.trace(), ["uninstall:own:1"])
        self.assertTrue((target / "plugin.json").exists())


class Failures(Case):
    def test_wrong_checksum_stops_before_unpacking(self):
        self.package()
        self.list({**self.items[0], "sha256": "0" * 64})
        installer = self.installer()
        result = self.do(installer, "install")
        self.assertFalse(result["ok"])
        self.assertIn("SHA-256 校验不匹配", result["message"])
        self.assert_nothing_installed(installer)
        self.assertEqual(self.trace(), [])

    def test_wrong_package_contents_are_refused(self):
        cases = {"缺少停止命令": {"manage": {"start": {"command": ["x"]}}},
                 "不一致": {"id": "other"},
                 "说明文件无效": {"surprise": 1}}
        for words, change in cases.items():
            with self.subTest(words):
                self.package(manifest=change)
                installer = self.installer()
                result = self.do(installer, "install")
                self.assertFalse(result["ok"])
                self.assertIn(words, result["message"])
                self.assert_nothing_installed(installer)

    def test_health_check_failure_takes_everything_away_again(self):
        self.package(files={"broken": ""})
        installer = self.installer()
        installer.health_seconds = 2
        result = self.do(installer, "install")
        self.assertFalse(result["ok"])
        self.assertIn("健康检查失败", result["message"])
        self.assert_nothing_installed(installer)
        self.assertIsNone(self.version_running())
        self.assertEqual(self.trace(), ["install:1.0.0:1", "uninstall:1.0.0:1"])

    def test_failing_install_command_is_undone(self):
        self.package(files={"fail-install": ""})
        installer = self.installer()
        result = self.do(installer, "install")
        self.assertIn("退出码 3", result["message"])
        self.assert_nothing_installed(installer)

    def test_unhealthy_new_version_goes_back_to_the_old_one(self):
        self.package()
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        target = self.folder / "demo"
        (target / "data/settings.txt").write_text("mine")
        before = {k: v for k, v in panel_install.snapshot(target).items() if not k.startswith("run/")}
        self.package("2.0.0", files={"broken": ""})
        installer.health_seconds = 2
        result = self.do(installer, "update")
        self.assertFalse(result["ok"])
        self.assertIn("已恢复原状", result["message"])
        self.assertEqual({k: v for k, v in panel_install.snapshot(target).items() if not k.startswith("run/")}, before)
        self.assertEqual(self.version_running(), "1.0.0")
        self.assertEqual(installer.overview()["managed"]["demo"]["version"], "1.0.0")
        self.assertFalse((self.folder / ".install/backup/demo").exists())
        # the new version's command ran, so the old one's is run again to take that back
        self.assertEqual(self.trace()[-2:], ["install:2.0.0:1", "install:1.0.0:1"])

    def test_failing_uninstall_command_changes_nothing(self):
        self.package(files={"fail-uninstall": ""})
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        result = self.do(installer, "uninstall", delete_data=True)
        self.assertFalse(result["ok"])
        self.assertEqual((self.folder / "demo/data/settings.txt").read_text(), "fresh")  # the command had deleted it
        self.assertEqual(self.version_running(), "1.0.0")
        self.assertEqual(installer.overview()["managed"]["demo"]["version"], "1.0.0")

    def test_read_only_files_do_not_wedge_the_way_back(self):
        self.package(files={"fail-uninstall": ""})
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        locked = self.folder / "demo/data/objects.bin"
        locked.write_text("x")
        os.chmod(locked, stat.S_IREAD)
        result = self.do(installer, "uninstall")
        self.assertIn("已恢复原状", result["message"])
        self.assertEqual((locked.read_text(), installer.overview()["unfinished"]), ("x", ""))

    def test_what_the_uninstall_command_writes_is_kept_too(self):
        self.package(files={"exports": ""})
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        self.assertTrue(self.do(installer, "uninstall")["ok"])
        self.assertEqual((self.folder / ".install/kept/demo/data-export.txt").read_text(), "exported")

    def test_a_folder_that_cannot_be_moved_leaves_the_plugin_installed(self):
        self.package(service=False)
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        holder = subprocess.Popen([sys.executable, "-c", "import time; print('here', flush=True); time.sleep(60)"], cwd=self.folder / "demo",
                                  stdout=subprocess.PIPE)
        holder.stdout.readline()  # before that Windows may not have opened the folder for it yet
        try:
            result = self.do(installer, "uninstall")
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()
        self.assertFalse(result["ok"])
        self.assertIn("被占用", result["message"])
        self.assertTrue((self.folder / "demo/plugin.json").exists())
        self.assertEqual((installer.overview()["unfinished"], installer.registry.get("demo").version), ("", "1.0.0"))
        self.assertTrue(self.do(installer, "uninstall")["ok"])

    def test_trouble_while_tidying_up_is_not_reported_as_undone(self):
        self.package(service=False)
        installer = self.installer()
        record, failed = installer._record, []

        def once(ident, value):
            if not failed:
                failed.append(1)
                raise OSError("busy")
            record(ident, value)

        installer._record = once
        result = self.do(installer, "install")
        self.assertEqual((result["ok"], "装" in result["message"], "恢复原状" in result["message"]), (True, True, False))
        self.assertEqual(installer.overview()["managed"]["demo"]["version"], "1.0.0")

    def test_batch_files_are_not_run(self):
        self.package(manifest={"manage": {"install": {"command": ["go.cmd"]}}}, files={"go.cmd": "echo hi"})
        installer = self.installer()
        result = self.do(installer, "install")
        self.assertFalse(result["ok"])
        self.assertIn("不支持直接运行批处理文件", result["message"])
        self.assert_nothing_installed(installer)

    def test_only_one_action_at_a_time(self):
        self.package()
        self.package(ident="second", service=False)
        installer = self.installer()
        started, release = threading.Event(), threading.Event()
        original = installer._package

        def slow(journal, item):
            started.set()
            release.wait(60)
            return original(journal, item)

        installer._package = slow
        token, other = installer.plan("demo", "install")["token"], installer.plan("second", "install")["token"]
        self.assertEqual(installer.apply("demo", "install", token), {"ok": True})
        self.assertTrue(started.wait(60))
        try:
            clicks = []

            def click(who, ident, value):
                try:
                    who.apply(ident, "install", value)
                    clicks.append("started")
                except InstallError as err:
                    clicks.append(str(err))

            another_console = self.installer()
            threads = [threading.Thread(target=click, args=a) for a in
                       ((installer, "demo", token), (installer, "second", other), (another_console, "second", other))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
            self.assertEqual(len(clicks), 3)
            self.assertTrue(all("已有安装任务正在执行" in c for c in clicks), clicks)
            self.assertEqual(installer.overview()["busy"]["id"], "demo")
            with self.assertRaises(InstallError):
                installer.plan("second", "install")
        finally:
            release.set()
            installer.thread.join(120)
        self.assertTrue(installer.last["ok"], installer.last["message"])
        self.assertIsNone(installer.busy)

    def test_a_changed_list_needs_a_new_confirmation(self):
        self.package()
        installer = self.installer()
        token = installer.plan("demo", "install")["token"]
        self.package("1.0.1")
        with self.assertRaisesRegex(InstallError, "重新确认"):
            installer.apply("demo", "install", token, wait=True)
        self.assertIsNone(installer.busy)
        self.assertTrue(self.do(installer, "install")["ok"])


class FromAFile(Case):
    """A package the user has, that no list knows."""

    def loose(self, *args, **kwargs):
        path = self.package(*args, **kwargs)
        self.items = []
        self.default.write_text('{"items": []}', encoding="utf-8")
        return str(path)

    def choose(self, installer, path):
        plan = installer.plan_file(path)
        return plan, installer.apply(plan["id"], plan["action"], plan["token"], wait=True, package=installer.picked(plan["file"]))

    def test_installed_replaced_by_newer_and_by_older_without_a_list_or_a_checksum(self):
        first = self.loose(service=False, wrap="demo-1.0.0/")
        installer = self.installer()
        plan, done = self.choose(installer, first)
        self.assertEqual((plan["action"], plan["title"], done["ok"]), ("install", "安装「示例管家」", True), done["message"])
        self.assertIn(first, plan["lines"][0])
        with self.assertRaisesRegex(InstallError, "已安装"):
            installer.plan_file(first)
        self.assertEqual(self.choose(installer, self.loose("1.10.0", service=False))[0]["action"], "update")
        plan, done = self.choose(installer, first)
        self.assertIn("1.10.0 → 1.0.0（低于当前版本）", plan["lines"][0])
        self.assertEqual((done["ok"], installer.overview()["managed"]["demo"]["version"]), (True, "1.0.0"))

    def test_the_same_version_with_other_contents_is_refused_and_damage_is_put_right(self):
        path = self.loose(service=False, files={"ui.txt": "as shipped"})
        installer = self.installer()
        self.choose(installer, path)
        file = self.folder / "demo/ui.txt"
        file.unlink()
        plan, done = self.choose(installer, path)
        self.assertIn("修复缺失或被修改的文件", plan["lines"][0])
        self.assertEqual((done["ok"], file.read_text()), (True, "as shipped"))
        with self.assertRaisesRegex(InstallError, "更换版本号"):
            installer.plan_file(self.loose(service=False, files={"ui.txt": "another build"}))

    def test_a_spoiled_program_file_becomes_the_one_in_the_package_again(self):
        """Installed again, upgraded, or removed and installed: never the spoiled one, and never one missing from the records."""
        build = lambda version, **more: self.loose(version, service=False, manifest={"userData": ["data"]},
                                                   files={"ui/page.js": "shipped " + version, "data/x.txt": "shipped", **more})
        first, second = build("1.0.0"), build("2.0.0", **{"ui/new.js": "shipped"})
        page, kept = self.folder / "demo/ui/page.js", self.folder / ".install/kept/demo"
        installer = self.installer()
        self.choose(installer, first)

        def spoil():
            page.write_text("spoiled")
            (self.folder / "demo/data/x.txt").write_text("mine")
            (self.folder / "demo/notes.txt").write_text("mine too")

        def whole(version):
            record = installer._records()["demo"]
            self.assertEqual((page.read_text(), record["version"], "ui/page.js" in record["files"]), ("shipped " + version, version, True))
            self.assertEqual([(self.folder / "demo" / name).read_text() for name in ("data/x.txt", "notes.txt")], ["mine", "mine too"])
            row, = [row for row in panel_doctor.plugins(ROOT, self.home, False) if row["id"] == "plugin:demo"]
            self.assertEqual(row["state"], "ok", row)

        for package, version in ((first, "1.0.0"), (second, "2.0.0"), (second, "2.0.0")):
            with self.subTest(version):
                spoil()
                squatting = version == "2.0.0" and not (self.folder / "demo/ui/new.js").exists()
                if squatting:
                    (self.folder / "demo/ui/new.js").write_text("somebody's, where the new version brings its own")
                plan, done = self.choose(installer, package)
                self.assertEqual((plan["action"], done["ok"]), ("update", True), done["message"])
                self.assertEqual([name for name in plan["keeps"] if name.startswith("ui/")], ["ui/（1 个文件）"] if squatting else [])
                whole(version)
        self.assertEqual((self.folder / "demo/ui/new.js").read_text(), "shipped")

        spoil()
        self.assertTrue(self.do(installer, "uninstall")["ok"])
        self.assertEqual((kept / "ui/page.js").read_text(), "spoiled")  # it may have been changed on purpose
        self.assertTrue(self.choose(installer, second)[1]["ok"])
        whole("2.0.0")
        self.assertEqual([p.relative_to(kept).as_posix() for p in kept.rglob("*") if p.is_file()], ["ui/page.js"])  # not used, not lost
        self.assertTrue(self.do(installer, "uninstall", delete_data=True)["ok"])
        self.assertFalse(kept.exists())

    def test_a_package_changed_after_the_confirmation_is_asked_about_again(self):
        path = self.loose(service=False)
        installer = self.installer()
        plan = installer.plan_file(path)
        self.loose(service=False, files={"more.txt": "x"})
        with self.assertRaisesRegex(InstallError, "重新确认"):
            installer.apply("demo", "install", plan["token"], wait=True, package=installer.picked(path))

    def test_what_is_no_package_is_said_plainly(self):
        installer = self.installer()
        plain = self.home / "plain.zip"
        with zipfile.ZipFile(plain, "w") as out:
            out.writestr("readme.txt", "x")
        text = self.home / "text.zip"
        text.write_text("x")
        odd = self.home / "odd.zip"
        with zipfile.ZipFile(odd, "w") as out:
            out.writestr("plugin.json", '{"id": "../x", "name": "n", "version": "1"}')
        for path, words in ((plain, "不是有效的插件安装包"), (text, "无法打开安装包"), (odd, "格式有误"), (self.home / "none.zip", "无法读取安装包"), ("x.zip", "完整路径"),
                            ("\\\\server\\share\\x.zip", "完整路径")):
            with self.subTest(words), self.assertRaisesRegex(InstallError, words):
                installer.plan_file(str(path))

    def by_hand(self, folder, **manage):
        target = self.folder / folder
        target.mkdir(parents=True)
        (target / "plugin.json").write_text(json.dumps({"id": "demo", "name": "手工的", "version": "0.1", "apiVersion": 1, "manage": manage}), encoding="utf-8")
        return target

    def test_one_put_there_by_hand_stays_and_the_way_to_replace_it_is_told(self):
        path = self.loose(service=False)
        wipe = "import os; os.remove('plugin.json'); print('还留着：D 盘的数据'.encode().decode())"
        for folder in ("demo", "another-name"):
            with self.subTest(folder):
                target = self.by_hand(folder, uninstall={"command": [sys.executable, "-B", "-c", wipe]})
                installer = self.installer()
                with self.assertRaises(InstallError) as refused:
                    installer.plan_file(path)
                for words in ("「手工的」（demo）", str(target), "不会覆盖", "plugin remove demo", "重新选择"):
                    self.assertIn(words, str(refused.exception))
                self.assertTrue(installer.overview()["managed"]["demo"]["canUninstall"])
                done = self.do(installer, "uninstall")
                self.assertEqual((done["ok"], done["next"], target.exists()), (True, ["还留着：D 盘的数据"], False), done["message"])
                self.assertEqual(self.choose(installer, path)[1]["ok"], True)
                self.do(installer, "uninstall", delete_data=True)

    def test_one_by_hand_that_takes_no_command_is_to_be_moved_away(self):
        self.by_hand("demo")
        with self.assertRaisesRegex(InstallError, "未提供卸载命令.*移走目录"):
            self.installer().plan_file(self.loose(service=False))

    def test_one_by_hand_that_cannot_be_stopped_is_left_to_its_own_command(self):
        """Its interface is the program itself, which goes on running without the page."""
        path = self.loose()
        installer = self.installer()
        self.choose(installer, path)
        (self.folder / ".install/installed.json").unlink()
        file = self.folder / "demo/plugin.json"
        data = json.loads(file.read_text(encoding="utf-8"))
        del data["manage"]["stop"]
        file.write_text(json.dumps(data), encoding="utf-8")
        installer = self.installer()
        done = self.do(installer, "uninstall")
        self.assertTrue(done["ok"], done["message"])
        self.assertIn("请先移走该目录", done["message"])
        self.assertEqual((self.trace()[-1], self.version_running()), ("uninstall:1.0.0:1", "1.0.0"))

    def test_what_its_commands_say_to_the_user_comes_back(self):
        say = {"command": [sys.executable, "-B", "say.py"]}
        path = self.loose(service=False, manifest={"manage": {"install": say}},
                          files={"say.py": "print('装了 3 个文件'); print('下一步：运行安装向导')"})  # in the encoding Windows gives it
        installer = self.installer()
        self.assertEqual(self.choose(installer, path)[1]["next"], ["下一步：运行安装向导"])
        self.assertEqual(installer.overview()["last"]["next"], ["下一步：运行安装向导"])

    def test_a_token_that_is_another_one_after_every_start_is_no_damage(self):
        """Its install command may have made one, so there is one in the records."""
        first = {"command": [sys.executable, "-B", "-c", "import os; os.makedirs('run'); open('run/token', 'w').write('the first one')"]}
        run = lambda name: {"command": [sys.executable, "-B", name]}
        path = self.loose(manifest={"manage": {"install": first, "start": run("service.py"), "stop": run("stop.py"), "health": {"path": "/health"}}})
        installer = self.installer()
        self.assertTrue(self.choose(installer, path)[1]["ok"])
        record = installer._records()["demo"]
        self.assertIn("run/token", record["files"])
        self.assertEqual(installer.damaged("demo", record), [])
        with self.assertRaises(panel_install.AlreadyThere):
            installer.plan_file(path)
        (self.folder / "demo/release.txt").write_text("changed")
        self.assertEqual(installer.damaged("demo", record), ["release.txt"])

    def test_why_a_command_failed_comes_back_without_the_token_and_without_the_rest_of_the_log(self):
        """In whatever encoding it was printed, the end of it, and only when it did not work."""
        why = """
import os, sys
os.makedirs("run", exist_ok=True)
open("run/token", "w").write("service-token")
for number in range(30):
    print("第", number, "步")
sys.stdout.flush()
sys.stderr.buffer.write("缺 配置.json，用的是 service-token\\n\\n".encode("utf-8"))
sys.stderr.flush()
print("  " + "长" * 400)
print("下一步：补上再装")
sys.exit(0 if os.path.exists("fine") else 1)
"""
        say = {"command": [sys.executable, "-B", "why.py"]}
        manifest = {"manage": {"start": {"command": ["x"]}, "stop": {"command": [sys.executable, "-c", "print('停了')"]}, "install": say, "uninstall": say}}
        installer = self.installer()
        path = self.loose(manifest=manifest, files={"why.py": why})
        done = self.choose(installer, path)[1]
        self.assertEqual((done["ok"], done["next"], "退出码 1" in done["message"]), (False, [], True), done)
        self.assertEqual(done["output"][-3:], ["缺 配置.json，用的是 ***", "  " + "长" * 298, "下一步：补上再装"])
        self.assertEqual((len(done["output"]), done["output"][0]), (panel_install.OUTPUT_LINES, "第 13 步"))
        self.assertEqual(installer.overview()["last"]["output"], done["output"])
        self.assertNotIn("service-token", json.dumps(done))

        path = self.loose("1.0.1", service=False, manifest={"manage": {"install": say}}, files={"why.py": why, "fine": ""})
        done = self.choose(installer, path)[1]
        self.assertEqual((done["ok"], done["output"], done["next"]), (True, [], ["下一步：补上再装"]), done)

    def test_a_program_that_ends_at_once_says_why_as_well(self):
        path = self.loose(files={"service.py": "raise SystemExit('端口 1 被占着')"})
        done = self.choose(self.installer(), path)[1]
        self.assertEqual((done["ok"], "启动后立即退出" in done["message"], done["output"]), (False, True, ["端口 1 被占着"]), done)


class CommandLine(Case):
    """console_cli.py with no console open."""

    def run_cli(self, *args):
        env = {**os.environ, "AGENT_CONSOLE_DATA_DIR": str(self.home), "AGENT_CONSOLE_FIXED_ROOT": str(self.home / "local")}
        done = subprocess.run([sys.executable, str(ROOT / "console_cli.py"), *map(str, args), "--json"], capture_output=True, env=env, timeout=100,
                              cwd=self.packages)
        return done.returncode, json.loads(done.stdout.decode("ascii"))

    def test_install_upgrade_list_and_remove(self):
        first, second = self.package(), self.package("2.0.0")
        code, done = self.run_cli("plugin", "install", first.name)
        self.assertEqual((code, done["ok"], done["changed"], done["id"], done["version"], done["previous"]), (0, True, True, "demo", "1.0.0", ""), done)
        self.assertEqual(self.version_running(), "1.0.0")
        self.assertEqual([self.run_cli("plugin", "install", first)[1][key] for key in ("ok", "changed")], [True, False])
        code, done = self.run_cli("plugin", "install", second)
        self.assertEqual((code, done["version"], done["previous"]), (0, "2.0.0", "1.0.0"), done)
        code, listed = self.run_cli("plugin", "list")
        row = listed["plugins"][0]
        self.assertEqual((code, listed["running"], row["id"], row["version"], row["state"], row["managed"], row["folder"]),
                         (0, False, "demo", "2.0.0", "ok", True, str(self.folder / "demo")))
        (self.folder / "demo/data/settings.txt").write_text("mine")
        code, done = self.run_cli("plugin", "remove", "demo")
        self.assertEqual((code, done["changed"], (self.folder / ".install/kept/demo/data/settings.txt").read_text()), (0, True, "mine"), done)
        self.assertEqual([self.run_cli("plugin", "remove", "demo")[1][key] for key in ("ok", "changed")], [True, False])

    def test_the_data_goes_only_when_asked_for_and_a_vanished_folder_is_struck_off(self):
        path = self.package(service=False, files={"data/x.txt": "x"}, manifest={"userData": ["data"]})
        self.run_cli("plugin", "install", path)
        self.assertEqual(self.run_cli("plugin", "remove", "demo")[0], 0)
        self.assertEqual((self.folder / ".install/kept/demo/data/x.txt").read_text(), "x")
        self.run_cli("plugin", "install", path)
        self.assertEqual(self.run_cli("plugin", "remove", "demo", "--remove-data")[0], 0)
        self.assertFalse((self.folder / ".install/kept/demo").exists())
        self.run_cli("plugin", "install", path)
        shutil.rmtree(self.folder / "demo")
        code, done = self.run_cli("plugin", "remove", "demo")
        self.assertEqual((code, done["changed"], self.installer()._records()), (0, True, {}))

    def test_failure_is_exit_code_1_and_what_broke_off_before_is_put_right_first(self):
        broken = self.package("9.0.0", service=False, files={"fail": ""}, manifest={"manage": {"install": {"command": [sys.executable, "-c", "print('缺东西'); raise SystemExit(3)"]}}})
        code, done = self.run_cli("plugin", "install", broken)
        self.assertEqual((code, done["ok"], done["changed"], done["output"]), (1, False, False, ["缺东西"]))
        self.assertIn("退出码 3", done["message"])
        (self.folder / ".install/journal.json").write_text(json.dumps({"action": "install", "id": "demo", "name": "旧的", "phase": "download"}), encoding="utf-8")
        code, done = self.run_cli("plugin", "install", self.package(service=False))
        self.assertEqual((code, done["ok"]), (0, True), done)

    def test_a_console_for_another_settings_folder_is_asked_for_nothing(self):
        path, asked = self.package(service=False), []
        self.assertEqual(self.run_cli("plugin", "install", path)[0], 0)
        there = str(self.home / "somebody else's")

        class Console(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["command"])
                body = json.dumps({"ok": True, "changed": True, "message": "done", "next": [], "version": "x", "pid": os.getpid(), "dataDir": there}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Console)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        panel_location.leave_link(self.home, server.server_port, "token")  # copied along with a settings folder, say
        for args in (("remove", "demo"), ("install", path)):
            code, done = self.run_cli("plugin", *args)
            self.assertEqual((code, done["changed"], there in done["message"]), (1, False, True), done)
        self.assertEqual(asked, ["hello", "hello"])
        self.assertTrue((self.folder / "demo/plugin.json").is_file())

    def test_only_commands_of_plugins_of_this_settings_folder_are_run(self):
        self.package()
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        elsewhere = self.home / "another console/plugins/demo"
        shutil.copytree(self.folder / "demo", elsewhere)
        with self.assertRaisesRegex(InstallError, "不在当前设置的插件目录内"):
            installer._run(parse_manifest(elsewhere), "stop", "停止", check=False)
        self.assertEqual(self.version_running(), "1.0.0")

    def test_a_record_that_cannot_be_written_locks_nobody_out(self):
        self.run_cli("plugin", "install", self.package(service=False))
        shutil.rmtree(self.folder / "demo")
        installer = self.installer()
        with patch.object(installer, "_record", side_effect=PermissionError(13, "Permission denied", "installed.json")):
            done = installer.carry_out("remove", ident="demo")
        self.assertEqual((done["ok"], done["changed"], "installed.json" in done["message"]), (False, False, True), done)
        self.assertTrue(installer.carry_out("remove", ident="demo")["ok"])

    def test_records_in_use_or_spoiled_are_not_taken_for_nothing_installed(self):
        path = self.package(service=False)
        self.assertEqual(self.run_cli("plugin", "install", path)[0], 0)
        file, installer = self.folder / ".install/installed.json", self.installer()
        whole = file.read_bytes()

        def refused(word):
            for args in (("plugin", "remove", "demo"), ("plugin", "install", path), ("plugin", "list")):
                code, done = self.run_cli(*args)
                self.assertEqual((code, word in done["message"]), (1, True), done)
            row, = [row for row in self.run_cli("doctor")[1]["checks"] if row["id"] == "plugins"] or [None]
            self.assertTrue(row is None or word in row["text"])  # a copy that is not installed looks at nothing but what it needs
            env = {**os.environ, "AGENT_CONSOLE_DATA_DIR": str(self.home)}
            done = subprocess.run([sys.executable, str(ROOT / "panel_uninstall.py"), "plugins"], capture_output=True, env=env, timeout=60)
            self.assertEqual((done.returncode, word in done.stdout.decode("mbcs", "replace"), done.stderr), (1, True, b""), done)
            self.assertIn(word, " ".join(installer.overview()["problems"]))
            row, = panel_doctor.plugins(ROOT, self.home, False)
            self.assertEqual((row["state"], word in row["text"]), ("bad", True))
            self.assertTrue((self.folder / "demo/plugin.json").is_file())
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        kernel.CreateFileW.restype, kernel.CloseHandle.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        handle = kernel.CreateFileW(str(file), 0x80000000, 0, None, 3, 0, None)  # nobody else may open it
        try:
            refused("无法读取")
        finally:
            kernel.CloseHandle(handle)
        file.write_bytes(bytes(len(whole)))
        refused("已损坏")
        file.write_bytes(whole)
        self.assertEqual(self.run_cli("plugin", "remove", "demo")[0], 0)

    def test_who_watches_is_told_what_is_waited_for(self):
        slow = {"command": [sys.executable, "-B", "-c", "import time; time.sleep(1.5)"]}
        self.package(service=False, manifest={"manage": {"uninstall": slow}})
        installer = self.installer(say_seconds=0.3)
        self.assertTrue(self.do(installer, "install")["ok"])
        said = []
        installer.tell = said.append
        self.assertTrue(self.do(installer, "uninstall")["ok"])
        self.assertIn("「示例管家」执行卸载命令", said)
        self.assertGreaterEqual(said.count("正在等待「示例管家」卸载命令完成（最多剩余 2 分钟）"), 2, said)
        installer.command_seconds = 1
        self.assertTrue(self.do(installer, "install")["ok"])
        done = self.do(installer, "uninstall")
        self.assertEqual((done["ok"], "超时" in done["message"], "「示例管家」操作失败，正在恢复原状" in said), (False, True, True), done)

    def test_it_waits_for_nobody_while_another_action_is_under_way(self):
        path = self.package(service=False)
        installer = self.installer()
        installer._acquire()
        try:
            code, done = self.run_cli("plugin", "install", path)
        finally:
            installer._release()
        self.assertEqual((code, "已有安装任务正在执行" in done["message"]), (1, True), done)


# Runs one action in its own process and dies at the named point, like a console that was closed.
CRASH = '''
import os, sys, threading
sys.path.insert(0, sys.argv[1])
import panel_install
from panel_install import Installer
from panel_plugins import Registry
home, point, action = sys.argv[2], sys.argv[3], sys.argv[4]
registry = Registry(dirs=[os.path.join(home, "plugins")])
installer = Installer(registry, default_sources=os.path.join(home, "sources.json"),
                      user_sources=os.path.join(home, "plugin-sources.json"), proxies={}, health_seconds=30)
registry.hold = installer.held
die = lambda: os._exit(9)
if point == "download":
    panel_install.fetch = lambda kind, where, target, *a, **k: (target.write_bytes(b"half"), die())
elif point == "after-health":
    check = installer._health
    installer._health = lambda ident: (check(ident), die())
elif point == "old-moved-away":
    move = panel_install.move
    panel_install.move = lambda source, target: (move(source, target), "backup" in str(target) and die())
elif point == "during-command":
    started = panel_install.process_started
    panel_install.process_started = lambda pid: (threading.Timer(5, die).start(), started(pid))[1]
elif point == "removing":
    copy = panel_install.copy_files
    panel_install.copy_files = lambda source, dest, names: die() if "kept" in str(dest) else copy(source, dest, names)
elif point == "half-deleted":
    remove = panel_install.remove_tree
    panel_install.remove_tree = lambda path, *a: (remove(path / "data"), die()) if path.parent.name == "trash" and path.exists() else remove(path, *a)
installer.apply("demo", action, installer.plan("demo", action)["token"], wait=True)
'''


class ClosedHalfWay(Case):
    def crash(self, point, action):
        done = subprocess.run([sys.executable, "-B", "-c", CRASH, str(ROOT), str(self.home), point, action],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=150)
        self.assertEqual(done.returncode, 9)

    def reopen(self):
        installer = self.installer()
        self.assertIn("未完成", installer.overview()["unfinished"])
        with self.assertRaisesRegex(InstallError, "未完成"):
            installer.plan("demo", "install")
        result = installer.recover(wait=True)
        self.assertTrue(result["ok"], result["message"])
        self.assertEqual(installer.overview()["unfinished"], "")
        return installer

    def test_during_download(self):
        self.package()
        self.installer()
        self.crash("download", "install")
        self.assert_nothing_installed(self.reopen())

    @contextmanager
    def journal_open_elsewhere(self, installer, times, until=None):
        """Writing down which command was just started fails that many times, or until this is said. Gives what was started."""
        write, left, begun, start = panel_install.write_json, [times], [], installer._popen

        def refusing(path, value):
            if value.get("child") and left[0]:
                left[0] -= 1
                raise PermissionError(13, "拒绝访问", str(path))
            write(path, value)

        def popen(*args):
            begun.append(start(*args))
            return begun[-1]

        def tell(text):
            if until and until in text:
                left[0] = 0
        with patch.object(panel_install, "write_json", refusing), patch.object(panel_install, "PATIENCE", 0.5), \
                patch.object(installer, "_popen", popen), patch.object(installer, "tell", tell):
            yield begun

    def updating(self, **files):
        self.package()
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        self.package("2.0.0", files=files)
        return installer

    def test_a_journal_that_is_open_elsewhere_for_a_moment_does_not_matter(self):
        installer = self.updating()
        with self.journal_open_elsewhere(installer, 2):
            done = self.do(installer, "update")
        self.assertEqual((done["ok"], self.version_running()), (True, "2.0.0"), done)

    def test_a_command_that_could_not_be_written_down_is_ended_and_all_is_put_back(self):
        installer = self.updating(**{"slow-install": ""})
        installer._stop(installer.registry.get("demo"))  # so that the first command is the slow one of the new version
        with patch.object(installer, "_stop", wraps=installer._stop) as stop:
            stop.side_effect = lambda plugin: None if plugin.version == "1.0.0" else DEFAULT
            with self.journal_open_elsewhere(installer, 1000, until="恢复原状") as begun:
                done = self.do(installer, "update")
        self.assertEqual((done["ok"], "拒绝访问" in done["message"], "已恢复原状" in done["message"]), (False, True, True), done)
        self.assertIsNotNone(begun[0].poll())
        self.assertEqual(((self.folder / "demo/release.txt").read_text(), installer.pending()), ("1.0.0", False))

    def test_a_restoration_that_fails_as_well_is_finished_the_next_time(self):
        installer = self.updating(**{"slow-install": ""})
        installer._stop(installer.registry.get("demo"))
        with patch.object(installer, "_stop", wraps=installer._stop) as stop:
            stop.side_effect = lambda plugin: None if plugin.version == "1.0.0" else DEFAULT
            with self.journal_open_elsewhere(installer, 1000) as begun:
                done = self.do(installer, "update")
        self.assertEqual((done["ok"], "恢复未完成" in done["message"]), (False, True), done)
        self.assertEqual([process.poll() is None for process in begun], [False] * len(begun))
        self.assertIn(self.folder / "demo", installer.held())  # neither the old nor the new one: nobody is to use it
        self.assertEqual(self.reopen().registry.scan().get("demo").version, "1.0.0")

    def test_success_is_only_what_is_on_disk(self):
        """The last note fails for good: it was put back, and is not reported as done."""
        installer = self.updating()
        write = panel_install.write_json

        def refusing(path, value):
            if value.get("phase") == "done":
                raise PermissionError(13, "拒绝访问", str(path))
            write(path, value)
        with patch.object(panel_install, "write_json", refusing), patch.object(panel_install, "PATIENCE", 0.2):
            done = self.do(installer, "update")
        self.assertEqual((done["ok"], "已恢复原状" in done["message"], self.version_running()), (False, True, "1.0.0"), done)

    def test_a_journal_that_cannot_be_read_just_now_is_not_taken_for_none(self):
        self.package()
        installer = self.installer()
        self.crash("after-health", "install")
        with patch.object(Path, "read_text", side_effect=PermissionError(13, "拒绝访问")), patch.object(Path, "read_bytes", side_effect=PermissionError(13, "拒绝访问")):
            self.assertTrue(installer.pending())
            with self.assertRaises(PermissionError):
                installer._recover()
        # In use while it is looked at, free just when it is about to be put away as unreadable.
        read = Path.read_text

        def in_use(path, *args, **options):
            if path.name == "journal.json":
                raise PermissionError(13, "拒绝访问")
            return read(path, *args, **options)
        with patch.object(Path, "read_text", in_use), patch.object(panel_install, "PATIENCE", 1):
            self.assertEqual(installer._recover(), (False, "已恢复原状"))
        self.assertFalse((self.folder / ".install/journal.bad.json").exists())
        self.assert_nothing_installed(self.installer())

    def spoil_journal(self):
        file = self.folder / ".install/journal.json"
        file.write_bytes(bytes(file.stat().st_size))  # what a lost power supply leaves of it

    def test_a_spoiled_journal_does_not_cost_the_data(self):
        """Upgrading broke off with the old folder moved away: the only copy of the data was there, and two installs later gone."""
        installer = self.updating()
        installer._stop(installer.registry.get("demo"))
        data = self.folder / "demo/data/settings.txt"
        data.write_text("mine")
        self.crash("old-moved-away", "update")
        self.assertFalse(data.exists())
        self.spoil_journal()
        installer = self.installer()
        with patch.object(panel_install, "move", side_effect=InstallError("还被占用")):
            done = installer.recover(wait=True)
        self.assertEqual((done["ok"], "还被占用" in done["message"], installer.pending()), (False, True, True), done)
        self.assertEqual((self.folder / ".install/backup/demo/data/settings.txt").read_text(), "mine")
        self.assertIn("已恢复「demo」原目录", installer.recover(wait=True)["message"])
        self.assertEqual((data.read_text(), installer.pending(), installer.registry.scan().get("demo").version), ("mine", False, "1.0.0"))
        for action in ("update", "uninstall", "install"):
            done = self.do(installer, action)
            self.assertTrue(done["ok"], done["message"])
        self.assertEqual(data.read_text(), "mine")

    def test_a_spoiled_journal_with_the_new_version_in_place_keeps_the_old_one_for_the_user(self):
        installer = self.updating()
        (self.folder / "demo/data/settings.txt").write_text("mine")
        self.crash("after-health", "update")
        self.spoil_journal()
        installer = self.installer()
        self.assertIsNone(installer.registry.get("demo"))  # nobody knows yet whether it is any good
        done = installer.recover(wait=True)
        saved, = (self.folder / ".install/rescued").iterdir()
        self.assertEqual((done["ok"], str(saved) in done["message"], (saved / "data/settings.txt").read_text(), (saved / "release.txt").read_text()),
                         (True, True, "mine", "1.0.0"), done)
        self.assertEqual((self.folder / "demo/data/settings.txt").read_text(), "mine")
        self.assertFalse((self.folder / ".install/backup/demo").exists())

    def test_a_spoiled_journal_in_a_removal_puts_the_folder_back(self):
        self.package(service=False, files={"data/x.txt": "x"}, manifest={"userData": ["data"]})
        self.assertTrue(self.do(self.installer(), "install")["ok"])
        (self.folder / "demo/data/x.txt").write_text("mine")
        self.crash("removing", "uninstall")
        self.assertFalse((self.folder / "demo").exists())
        self.spoil_journal()
        self.assertIn("已恢复", self.installer().recover(wait=True)["message"])
        self.assertEqual((self.folder / "demo/data/x.txt").read_text(), "mine")

    def test_data_that_is_only_among_what_was_kept_outlives_an_update(self):
        """The removal broke off with the data already gone from the folder, and the journal was spoiled: the folder is put
        back without it. No update brings the data back, so none may throw it away."""
        build = lambda version: self.package(version, service=False, files={"readme.txt": version}, manifest={"userData": ["data"]})
        build("1.0.0")
        self.assertTrue(self.do(self.installer(), "install")["ok"])
        data, kept = self.folder / "demo/data/x.txt", self.folder / ".install/kept/demo/data/x.txt"
        data.parent.mkdir()
        data.write_text("mine")
        self.crash("half-deleted", "uninstall")
        self.spoil_journal()
        installer = self.installer()
        self.assertTrue(installer.recover(wait=True)["ok"])
        self.assertEqual((data.exists(), kept.read_text()), (False, "mine"))
        build("2.0.0")
        done = self.do(installer, "update")
        self.assertEqual((done["ok"], kept.read_text()), (True, "mine"), done)
        for action in ("uninstall", "install"):
            done = self.do(installer, action)
            self.assertTrue(done["ok"], done["message"])
        self.assertEqual((data.read_text(), kept.exists()), ("mine", False))

    def test_removed_is_not_reported_as_put_back(self):
        self.package(service=False)
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        write, refused = panel_install.write_json, []

        def refusing(path, value):
            if value.get("phase") == "removing" and len(refused) < 1:
                refused.append(path)
                raise PermissionError(13, "拒绝访问", str(path))
            write(path, value)
        with patch.object(panel_install, "write_json", refusing), patch.object(panel_install, "PATIENCE", 0):
            done = self.do(installer, "uninstall")
        self.assertEqual((done["ok"], "卸载完成" in done["message"], len(refused), (self.folder / "demo").exists()), (True, True, 1, False), done)

    def test_after_an_install_was_placed_and_started(self):
        self.package()
        self.crash("after-health", "install")
        self.assertEqual(self.version_running(), "1.0.0")
        self.assertIsNone(self.installer().registry.get("demo"))  # not loaded while unfinished
        installer = self.reopen()
        self.assert_nothing_installed(installer)
        self.assertIsNone(self.version_running())
        self.assertTrue(self.do(installer, "install")["ok"])

    def test_during_an_update(self):
        for point in ("old-moved-away", "after-health"):
            with self.subTest(point):
                self.package()
                installer = self.installer()
                if not (self.folder / "demo").exists():
                    self.assertTrue(self.do(installer, "install")["ok"])
                (self.folder / "demo/data/settings.txt").write_text("mine")
                self.package("2.0.0")
                self.crash(point, "update")
                installer = self.reopen()
                self.assertEqual((self.folder / "demo/release.txt").read_text(), "1.0.0")
                self.assertEqual((self.folder / "demo/data/settings.txt").read_text(), "mine")
                self.assertEqual(self.version_running(), "1.0.0")
                self.assertEqual(installer.overview()["managed"]["demo"]["version"], "1.0.0")

    def test_a_command_still_running_is_stopped_before_putting_back(self):
        self.package(files={"slow-install": ""})
        self.crash("during-command", "install")
        child = json.loads((self.folder / ".install/journal.json").read_text(encoding="utf-8"))["child"]
        self.assertEqual(panel_install.process_started(child[0]), child[1])
        os.remove(self.folder / "demo/slow-install")  # so the undo's own command returns at once
        installer = self.reopen()
        self.assertIsNone(panel_install.process_started(child[0]))
        self.assert_nothing_installed(installer)

    def test_during_a_removal_it_is_finished(self):
        self.package()
        installer = self.installer()
        self.assertTrue(self.do(installer, "install")["ok"])
        (self.folder / "demo/data/settings.txt").write_text("mine")
        self.crash("removing", "uninstall")
        installer = self.reopen()
        self.assertFalse((self.folder / "demo").exists())
        self.assertEqual((self.folder / ".install/kept/demo/data/settings.txt").read_text(), "mine")
        self.assertEqual(installer.overview()["managed"], {})


class Unpacking(Case):
    def archive(self, *names, link=False):
        path = self.home / "bad.zip"
        with zipfile.ZipFile(path, "w") as out:
            out.writestr("plugin.json", "{}")
            for name in names:
                info = zipfile.ZipInfo("placeholder")
                info.filename = name  # kept exactly as written, however hostile
                if link:
                    info.create_system, info.external_attr = 3, 0o120777 << 16
                out.writestr(info, "x")
        return path

    def test_nothing_is_written_outside(self):
        bad = ("../evil", "a/../../evil", "/evil", "C:/evil", "..\\evil", "a//b", "nul", "a/CON.txt", "trail./x",
               "space /x", "file.txt:stream", "PLUGIN.JSON")
        for index, name in enumerate(bad):
            with self.subTest(name), self.assertRaises(InstallError):
                unpack(self.archive(name), self.home / f"out{index}" / "files")
        with self.assertRaisesRegex(InstallError, "链接"):
            unpack(self.archive("shortcut", link=True), self.home / "link-out")
        self.assertEqual([p.name for p in self.home.rglob("evil")], [])

    def test_hostile_package_installs_nothing(self):
        self.package(files={"../../escaped.txt": "x"})
        installer = self.installer()
        result = self.do(installer, "install")
        self.assertIn("不安全的路径", result["message"])
        self.assert_nothing_installed(installer)
        self.assertEqual(list(self.home.rglob("escaped.txt")), [])

    def test_no_manifest_and_not_a_zip(self):
        junk = self.home / "junk.zip"
        junk.write_bytes(b"not a zip")
        with self.assertRaisesRegex(InstallError, "无法打开安装包"):
            unpack(junk, self.home / "a")
        with zipfile.ZipFile(junk, "w") as out:
            out.writestr("readme.txt", "x")
        with self.assertRaisesRegex(InstallError, "缺少"):
            unpack(junk, self.home / "b")


class Addresses(Case):
    def test_only_https_or_a_file_on_this_computer(self):
        self.assertEqual(location("https://example.com/a.zip"), ("https", "https://example.com/a.zip"))
        self.assertEqual(location("file:///C:/x/a.zip")[1], Path("C:/x/a.zip"))
        self.assertEqual(location("a.zip", self.home)[1], self.home / "a.zip")
        for url in ("http://example.com/a.zip", "ftp://example.com/a.zip", "data:text/plain,x", "https://user@example.com/a",
                    "https://", "file://server/share/a.zip", "file:////server/share/a.zip", "\\\\server\\share\\a.zip",
                    "//server/share/a.zip", "a.zip", ""):
            with self.subTest(url), self.assertRaises(InstallError):
                location(url)

    def test_sources_users_entries_and_bad_entries(self):
        self.package()
        installer = self.installer()
        good = {"id": "mine", "name": "我的", "version": "1", "url": str(self.packages / "x.zip"), "sha256": "A" * 64}
        self.assertEqual(installer.add_source(good), {"ok": True})
        for change in ({"url": "http://example.com/x.zip"}, {"url": "x.zip"}, {"sha256": "abc"}, {"id": "Bad Id"}, {"name": ""}):
            with self.subTest(change), self.assertRaises(InstallError):
                installer.add_source({**good, **change})
        items, problems = installer.sources()
        self.assertEqual((sorted(items), items["mine"]["sha256"], items["mine"]["own"], problems), (["demo", "mine"], "a" * 64, True, []))
        with self.assertRaises(InstallError):
            installer.remove_source("demo")  # ships with the console
        installer.remove_source("mine")
        self.list({"id": "broken", "url": "http://x"})
        items, problems = installer.sources()
        self.assertEqual(sorted(items), ["demo"])
        self.assertIn("broken", problems[0])
        self.user.write_text("{", encoding="utf-8")
        self.assertTrue(installer.sources()[1])
        with self.assertRaises(InstallError):
            installer.add_source(good)
        self.assertEqual(self.user.read_text(encoding="utf-8"), "{")  # not overwritten

    def test_the_list_that_ships_is_readable(self):
        data = json.loads((ROOT / "plugins/sources.json").read_text(encoding="utf-8"))
        self.assertIsInstance(data["items"], list)
        for raw in data["items"]:
            Installer._source(raw, ROOT / "plugins")

    def test_a_manager_without_a_package_is_listed_only_while_its_page_is_empty(self):
        self.list({"id": "demo", "name": "演示", "description": "说明",
                   "pages": [{"id": "desk", "title": "看板", "icon": ICON, "order": 40, "missing": "装上后显示看板"}]})
        installer = self.installer()
        self.assertEqual(installer.sources()[1], [])
        self.assertEqual(installer.overview()["available"], [])
        installer.registry.listing = installer.listing
        installer.registry.scan()
        self.assertEqual(installer.overview()["available"], [{"id": "demo", "name": "演示", "description": "说明",
                                                            "fills": ["desk"], "pages": ["看板"], "planned": True}])
        with self.assertRaises(InstallError):
            installer._prepare("demo", "install")


def openssl():
    found = shutil.which("openssl")
    git = Path(shutil.which("git") or "C:/Program Files/Git/cmd/git.exe").parents[1] / "usr/bin/openssl.exe"
    return found or (str(git) if git.is_file() else None)


@unittest.skipUnless(openssl(), "needs openssl to make a throwaway certificate")
class MadeUpDownloadAddress(Case):
    """A https server on this computer standing in for the release address."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cert, key = Path(temp.name) / "cert.pem", Path(temp.name) / "key.pem"
        subprocess.run([openssl(), "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-keyout", str(key),
                        "-out", str(cert), "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
                       check=True, capture_output=True, env={**os.environ, "MSYS_NO_PATHCONV": "1"})
        cls.trust = ssl.create_default_context(cafile=str(cert))
        cls.server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.server_context.load_cert_chain(cert, key)

    def serve(self, body):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                if self.path.startswith("/to/"):
                    self.send_response(302)
                    self.send_header("Location", self.server.redirects[self.path[4:]])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/missing":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[:len(body) // 2] if self.path == "/cut" else body)
                self.close_connection = True

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.socket = self.server_context.wrap_socket(server.socket, server_side=True)
        base = f"https://127.0.0.1:{server.server_address[1]}"
        server.redirects = {"same": base + "/package.zip", "http": "http://127.0.0.1:9/package.zip",
                            "file": "file:///C:/Windows/win.ini", "ftp": "ftp://127.0.0.1/x"}
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return base

    def test_https_download_redirects_and_a_cut_line(self):
        path = self.package(service=False)
        body, digest = path.read_bytes(), sha(path)
        base = self.serve(body)
        out = self.home / "got.zip"
        for good in ("/package.zip", "/to/same"):
            fetch("https", base + good, out, digest, context=self.trust, proxies={})
            self.assertEqual(out.read_bytes(), body)
        for url, words in (("/to/http", "非 HTTPS"), ("/to/file", "HTTP 302"), ("/to/ftp", "非 HTTPS"),
                           ("/cut", "下载中断"), ("/missing", "HTTP 404")):
            with self.subTest(url), self.assertRaisesRegex(InstallError, words):
                fetch("https", base + url, out, digest, context=self.trust, proxies={})
        with self.assertRaisesRegex(InstallError, "无法连接"):
            fetch("https", base + "/package.zip", out, digest, proxies={})  # a certificate nobody vouches for

        installer = self.installer(context=self.trust)
        self.list({**self.items[0], "url": base + "/cut"})
        result = self.do(installer, "install")
        self.assertIn("下载中断", result["message"])
        self.assert_nothing_installed(installer)
        self.list({**self.items[0], "url": base + "/to/same"})
        self.assertTrue(self.do(installer, "install")["ok"])


class WebRoutes(Case):
    def test_plan_then_apply_over_the_page_interface(self):
        self.package(service=False)
        installer = self.installer()
        console = ConsoleServer({
            "plugins_list": lambda: {**installer.registry.describe(), "install": installer.overview()},
            "plugins_plan": lambda p: installer.plan(p.get("id"), p.get("action")),
            "plugins_apply": lambda p: installer.apply(p.get("id"), p.get("action"), p.get("token"), p.get("deleteData") is True),
        }, plugins=installer.registry)
        self.addCleanup(console.close)

        def call(method, path, body=None, token=console.token):
            connection = http.client.HTTPConnection("127.0.0.1", console.port, timeout=10)
            connection.request(method, path, json.dumps(body) if body is not None else None, {"X-Console-Token": token})
            response = connection.getresponse()
            data = json.loads(response.read())
            connection.close()
            return response.status, data

        for path in ("/api/plugins/plan", "/api/plugins/apply"):
            self.assertEqual(call("POST", path, {"id": "demo", "action": "install"}, token="guess")[0], 403)
        status, plan = call("POST", "/api/plugins/plan", {"id": "demo", "action": "install"})
        self.assertEqual(status, 200)
        status, refused = call("POST", "/api/plugins/apply", {"id": "demo", "action": "install", "token": "old"})
        self.assertEqual((status, "重新确认" in refused["error"]), (400, True))
        status, _ = call("POST", "/api/plugins/apply", {"id": "demo", "action": "install", "token": plan["token"]})
        self.assertEqual(status, 200)
        installer.thread.join(120)
        status, listed = call("GET", "/api/plugins")
        self.assertTrue(listed["install"]["last"]["ok"])
        self.assertIn("demo", listed["install"]["managed"])
        self.assertEqual(call("POST", "/api/plugins/plan", {"id": "../x", "action": "install"})[0], 400)


if __name__ == "__main__":
    unittest.main()
