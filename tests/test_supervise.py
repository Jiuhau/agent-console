"""Keeping plugins' data interfaces running, the log of their starts, and settings files with a slip in them.

No lasting program is started here: the health check and the start command are made up, and the clock is turned by hand.
"""
import isolation  # noqa: F401  first of all

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import patch

import panel_config
import panel_launch
from panel_data import Settings
from panel_install import Installer
from panel_supervise import SETTLE_SECONDS, START_SECONDS, Supervisor
from test_plugins import SECRET, Case, manifest, panel

ROOT = Path(__file__).resolve().parents[1]
DOWN = ("stopped", "没启动（连不上它的本机端口）")
OK = ("ok", "")


class World(Case):
    """One console with a made-up clock, health check and start command."""

    def setUp(self):
        super().setUp()
        self.now, self.healthy, self.starts, self.comes_up = 1000.0, {}, [], False
        self.changes = []

    def supervise(self, *idents, **kwargs):
        for ident in idents or ("demo",):
            self.remote(ident, manage={"start": {"command": ["python", "-V"]}, "autostart": True}, todo={"order": 5}, alerts={})
        self.reg = self.registry()
        self.reg.health = lambda ident, fresh=False: OK if self.healthy.get(ident) else DOWN

        def start(ident, how=""):
            self.starts.append((ident, how))
            self.healthy[ident] = self.comes_up
        self.reg.start = start
        # The manifests were written long ago, as far as the watcher can tell.
        kwargs.setdefault("wall", lambda: 1e10 + self.now)
        self.watcher = Supervisor(self.reg, clock=lambda: self.now, on_change=lambda: self.changes.append(self.now), **kwargs)
        return self.watcher

    def step(self, ident="demo", seconds=0):
        self.now += seconds
        self.watcher.step(self.reg.get(ident))

    def run_for(self, seconds, ident="demo"):
        for _ in range(int(seconds)):
            self.step(ident, 1)

    def words(self, ident="demo"):
        return self.watcher.tell(self.reg.get(ident))["watch"]

    def log(self, ident="demo"):
        return (self.plugins / ".install/logs" / f"{ident}.log").read_text(encoding="utf-8")


class Watching(World):
    def test_a_start_command_that_never_ends_counts_as_up_once_the_check_passes(self):
        process = SimpleNamespace(poll=lambda: None, wait=lambda *a: self.fail("must not wait for it"))
        self.supervise()
        self.step()
        self.reg.started["demo"] = process
        self.assertEqual(self.starts, [("demo", "自动启动（第 1 次）")])
        self.assertIn("最多等 30 秒", self.words())
        self.step(seconds=3)
        self.healthy["demo"] = True
        self.step(seconds=1)
        self.assertIn("起来了，用了 4 秒", self.log())
        self.run_for(200)
        self.assertEqual((len(self.starts), self.watcher.given_up()), (1, []))

    def test_ending_with_0_without_the_check_passing_is_not_up(self):
        self.supervise()
        self.reg.started["demo"] = SimpleNamespace(poll=lambda: 0)
        self.step()
        self.run_for(START_SECONDS - 1)
        self.assertEqual(self.watcher._watch("demo").failures, 0)
        self.step(seconds=1)
        self.assertEqual(self.watcher._watch("demo").failures, 1)
        self.assertIn("没起来：等了 30 秒，健康检查还没通过（没启动（连不上它的本机端口））", self.log())

    def test_the_check_is_asked_well_within_the_180_seconds_after_which_some_leave(self):
        self.assertLess(panel_config.Config().pluginCheckSeconds, 180)
        self.assertEqual(panel_config.make({"pluginCheckSeconds": 170}).pluginCheckSeconds, 5)  # not even on request
        self.supervise()
        asked = []
        self.reg.health = lambda ident, fresh=False: asked.append(self.now) or OK
        for _ in range(60):
            self.watcher.tick()
            while self.watcher._watch("demo").busy:
                time.sleep(0.001)
            self.now += 1
        self.assertLessEqual(max(b - a for a, b in zip(asked, asked[1:])), 6)

    def test_one_that_stops_is_started_again_after_a_short_wait(self):
        self.supervise()
        self.healthy["demo"] = self.comes_up = True
        self.step()
        self.healthy["demo"] = False
        self.step()
        self.assertIn("20 秒左右还没恢复", self.words())
        self.run_for(SETTLE_SECONDS - 1)
        self.assertEqual(self.starts, [])  # an installer may be at work, or it was one slow answer
        self.step(seconds=1)
        self.assertEqual(self.starts, [("demo", "自动启动（第 1 次）")])
        self.step(seconds=1)
        self.assertEqual(self.watcher._watch("demo").phase, "up")

    def test_pauses_grow_then_it_stops_and_asks_for_the_user(self):
        self.supervise(retry=20, retry_max=60, times=4)
        began = []
        for _ in range(600):
            count = len(self.starts)
            self.step(seconds=1)
            if len(self.starts) > count:
                began.append(self.now)
        pauses = [round(b - a) - START_SECONDS for a, b in zip(began, began[1:])]
        self.assertEqual((len(self.starts), pauses), (4, [20, 40, 60]))
        self.assertEqual([p.id for p, _ in self.watcher.given_up()], ["demo"])
        self.assertEqual(len(self.changes), 1)
        self.assertIn("连着 4 次没起来，中控台不再自动试", self.words())
        self.assertIn("连着 4 次没起来，不再自动试", self.log())

    def test_the_words_while_trying_again(self):
        self.supervise()
        self.step()
        self.run_for(START_SECONDS)
        self.assertRegex(self.words(), r"正在自动重试：已经试了 1 次，\d\d:\d\d:\d\d 再试；连着 5 次起不来就停下，在待处理里提醒你。上次没起来的原因：等了 30 秒")

    def give_up(self):
        self.supervise(times=1)
        self.step()
        self.run_for(START_SECONDS)
        self.assertTrue(self.watcher.given_up())

    def coming(self, ident="demo"):
        return self.watcher.tell(self.reg.get(ident))["coming"]

    def test_it_is_said_to_be_coming_until_the_console_gives_up(self):
        self.supervise(times=2)
        self.assertTrue(self.coming())  # not looked at yet
        self.step()
        self.run_for(START_SECONDS + 5)
        self.assertEqual((self.coming(), self.watcher.given_up()), (True, []))  # between two tries
        self.run_for(20 + START_SECONDS)
        self.assertEqual((self.coming(), len(self.watcher.given_up())), (False, 1))
        self.watcher.start_now("demo")
        self.assertTrue(self.coming())

    def test_one_the_console_does_not_start_is_coming_only_after_the_user_pressed_start(self):
        self.remote("demo", manage={"start": {"command": ["python", "-V"]}})
        self.supervise("other")
        self.step()
        self.assertFalse(self.coming())
        self.watcher.start_now("demo")
        self.assertTrue(self.coming())
        self.run_for(START_SECONDS)
        self.assertFalse(self.coming())

    def test_the_users_start_begins_counting_anew(self):
        self.give_up()
        self.watcher.times = 3
        self.assertEqual(self.watcher.start_now("demo")["message"], "已发出启动命令")
        self.assertEqual((self.starts[-1], self.watcher.given_up(), self.watcher._watch("demo").failures), (("demo", "手动启动"), [], 0))
        self.run_for(START_SECONDS + 20)
        self.assertEqual(self.starts[-1], ("demo", "自动启动（第 2 次）"))

    def test_coming_back_by_itself_clears_it(self):
        self.give_up()
        self.healthy["demo"] = True
        self.step(seconds=5)
        self.assertEqual((self.watcher.given_up(), len(self.changes)), ([], 2))
        self.run_for(60)
        self.assertEqual(self.watcher._watch("demo").failures, 0)

    def test_one_that_is_slow_to_come_up_and_then_falls_over_is_not_started_for_ever(self):
        self.supervise(times=3)
        for _ in range(1500):
            self.step(seconds=1)
            age = self.now - self.watcher._watch("demo").began
            self.healthy["demo"] = START_SECONDS + 5 <= age < START_SECONDS + 15
        self.assertLessEqual(len(self.starts), 3)
        self.assertEqual(len(self.watcher.given_up()), 1)

    def test_no_second_one_beside_a_program_that_still_runs(self):
        self.supervise(times=3)
        self.step()
        self.reg.started["demo"] = SimpleNamespace(poll=lambda: None)
        self.run_for(300)
        self.assertEqual((len(self.starts), len(self.watcher.given_up())), (1, 1))
        self.assertIn("还在跑，但接口一直不应答", self.words())
        ended = []
        self.reg.end = lambda ident: ended.append(ident) or self.reg.started.clear()
        self.watcher.start_now("demo")  # only the user's own press replaces it
        self.assertEqual((ended, len(self.starts)), (["demo"], 2))

    def test_ending_one_asks_it_first_and_leaves_what_it_started(self):
        ends = [sys.executable, "-c", "open('asked', 'w').close()"]
        root = self.remote(manage={"start": {"command": ["python"]}, "stop": {"command": ends}})
        registry = self.registry()
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], creationflags=subprocess.CREATE_NO_WINDOW)
        registry.started["demo"] = process
        self.assertTrue(registry.running("demo"))
        registry.end("demo", seconds=2)
        self.assertEqual(((root / "asked").exists(), registry.running("demo")), (True, False))

    def test_one_that_falls_over_right_after_every_start_is_not_started_for_ever(self):
        self.supervise(times=3)
        self.comes_up = True
        for _ in range(400):
            self.step(seconds=1)
            if self.watcher._watch("demo").phase == "up" and self.now - self.watcher._watch("demo").up_since > 5:
                self.healthy["demo"] = False
        self.assertEqual((len(self.starts), len(self.watcher.given_up())), (3, 1))
        self.assertIn("起来后不到 60 秒又停了", self.watcher.given_up()[0][1])

    def alive(self):
        """Each start leaves a program behind that runs until told otherwise."""
        plain = self.reg.start

        def start(ident, how=""):
            plain(ident, how)
            process = SimpleNamespace(code=None)
            process.poll = lambda: process.code
            self.reg.started[ident] = process
        self.reg.start = start
        self.comes_up = True

    def test_a_check_that_fails_while_the_program_still_runs_is_not_a_stop(self):
        self.supervise(times=2)
        self.alive()
        self.step()
        self.step(seconds=1)
        for _ in range(8):  # a busy computer: now and then one check does not get through
            self.healthy["demo"] = False
            self.step(seconds=3)
            self.healthy["demo"] = True
            self.step(seconds=3)
        watch = self.watcher._watch("demo")
        self.assertEqual((len(self.starts), watch.failures, self.watcher.given_up(), watch.phase), (1, 0, [], "up"))
        self.assertLess(watch.up_since, self.now - 40)  # nor does it begin its 60 seconds anew
        self.assertNotIn("没起来", self.log())

    def test_a_program_that_ends_a_moment_after_it_stopped_answering_still_counts(self):
        self.supervise()
        self.alive()
        self.step()
        self.step(seconds=1)
        self.healthy["demo"] = False
        self.step(seconds=5)
        self.assertEqual(self.watcher._watch("demo").failures, 0)
        self.reg.started["demo"].code = 1
        self.step(seconds=5)
        self.assertEqual(self.watcher._watch("demo").failures, 1)
        self.assertIn("起来后不到 60 秒又停了", self.log())

    def test_one_that_hangs_and_then_ends_counts_once(self):
        self.supervise()
        self.alive()
        self.step()
        self.step(seconds=1)
        self.healthy["demo"] = False
        self.run_for(SETTLE_SECONDS + 2)
        self.assertEqual(self.watcher._watch("demo").failures, 1)
        self.assertIn("还在跑，但接口一直不应答", self.words())
        self.reg.started["demo"].code = 1
        self.run_for(5)
        self.assertEqual((self.watcher._watch("demo").failures, len(self.starts)), (1, 1))

    def stop_every(self, seconds, times):
        for _ in range(times):
            self.run_for(seconds)
            self.healthy["demo"] = False
            self.reg.started["demo"].code = 1
            self.run_for(SETTLE_SECONDS + 3)

    def test_one_that_keeps_stopping_is_told_once_and_still_started(self):
        self.supervise()
        self.alive()
        self.step()  # the start at the opening of the console is not one of them
        self.step(seconds=1)
        self.stop_every(90, 4)
        self.assertEqual((self.watcher.keeps_stopping(), self.changes), ([], []))
        self.stop_every(90, 1)
        self.assertEqual([(p.id, n) for p, n in self.watcher.keeps_stopping()], [("demo", 5)])
        self.assertEqual((len(self.starts), self.watcher.given_up(), len(self.changes)), (6, [], 1))
        self.assertIn("30 分钟里拉起了 5 次", self.log())
        self.run_for(29 * 60)
        self.assertEqual((len(self.watcher.keeps_stopping()), len(self.changes)), (1, 1))
        self.run_for(2 * 60)
        self.assertEqual((self.watcher.keeps_stopping(), len(self.changes)), ([], 2))

    def test_stopping_now_and_then_is_not_keeping_on(self):
        self.supervise(often=3, often_minutes=10)
        self.alive()
        self.step()
        self.step(seconds=1)
        self.stop_every(400, 6)
        self.assertEqual((self.watcher.keeps_stopping(), len(self.starts)), ([], 7))

    def test_without_autostart_only_the_user_starts_it(self):
        self.remote("other", manage={"start": {"command": ["python", "-V"]}})
        self.supervise()
        self.run_for(100, "other")
        self.assertEqual(self.starts, [])
        self.assertIn("没有设成自动启动", self.words("other"))
        self.watcher.start_now("other")
        self.run_for(200, "other")
        self.assertEqual((self.starts, self.watcher.given_up()), ([("other", "手动启动")], []))
        self.assertIn("没启动成。上次没起来的原因：等了 30 秒", self.words("other"))

    def test_disabled_is_left_alone(self):
        self.supervise()
        self.reg.disabled.add("demo")
        self.reg.scan()
        self.watcher.tick()
        time.sleep(0.05)
        self.assertEqual((self.starts, self.watcher._watches), ([], {}))

    def test_two_starts_never_overlap(self):
        self.supervise()
        running, most, gate = [], [], threading.Event()

        def start(ident, how=""):
            running.append(how)
            most.append(len(running))
            gate.wait(0.2)
            running.pop()
        self.reg.start = start
        jobs = [threading.Thread(target=self.watcher.start_now, args=("demo",)) for _ in range(4)]
        jobs += [threading.Thread(target=self.watcher.step, args=(self.reg.get("demo"),)) for _ in range(4)]
        for job in jobs:
            job.start()
        for job in jobs:
            job.join(10)
        self.assertEqual(most, [1])  # and the others found it already starting

    def test_a_broken_one_does_not_hold_up_the_others(self):
        self.supervise("stuck", "bad", "fine")
        gate = threading.Event()
        self.addCleanup(gate.set)

        def health(ident, fresh=False):
            if ident == "stuck":
                gate.wait(20)
            if ident == "bad":
                raise RuntimeError("boom")
            return DOWN
        self.reg.health = health
        began = time.monotonic()
        self.watcher.tick()
        self.assertLess(time.monotonic() - began, 1)
        for _ in range(200):
            if self.starts:
                break
            time.sleep(0.01)
        self.assertEqual([ident for ident, _ in self.starts], ["fine"])


class ChangingFiles(World):
    """Nobody starts a program whose files are only half there."""

    def test_not_while_the_console_itself_installs(self):
        self.supervise()
        installer = Installer(self.reg, default_sources=self.home / "none.json", user_sources=self.home / "own.json")
        self.watcher.held = installer.working_on
        installer.busy = {"id": "demo", "name": "示例", "action": "update", "stage": "停掉旧版"}
        self.run_for(300)
        self.assertEqual(self.starts, [])
        self.assertIn("中控台正在更新它。弄完会自动启动它", self.words())
        with self.assertRaisesRegex(ValueError, "中控台正在更新它，弄完再试"):
            self.watcher.start_now("demo")
        installer.busy = {**installer.busy, "id": "another"}
        self.step(seconds=1)
        self.assertEqual(len(self.starts), 1)

    def test_not_after_an_install_that_broke_off(self):
        self.supervise()
        installer = Installer(self.reg, default_sources=self.home / "none.json", user_sources=self.home / "own.json")
        self.watcher.held = installer.working_on
        (self.plugins / ".install").mkdir(exist_ok=True)
        (self.plugins / ".install/journal.json").write_text(json.dumps({"id": "demo", "action": "update", "phase": "stopping"}), encoding="utf-8")
        self.run_for(100)
        self.assertEqual(self.starts, [])
        self.assertIn("先到插件管理页点「恢复」", self.words())

    def test_install_actions_wait_for_a_start_that_is_being_given(self):
        self.supervise()
        installer = Installer(self.reg, default_sources=self.home / "none.json", user_sources=self.home / "own.json")
        journal = self.plugins / ".install/journal.json"
        done = []
        installer._prepare = lambda *args: done.append("apply") or (_ for _ in ()).throw(ValueError("far enough"))

        def apply():
            with self.assertRaisesRegex(ValueError, "far enough"):
                installer.apply("demo", "update", "")
        with self.reg.launching:
            job = threading.Thread(target=apply)
            job.start()
            job.join(0.2)
            self.assertEqual((done, installer.busy["id"]), ([], "demo"))
        job.join(5)
        self.assertEqual(done, ["apply"])

        journal.write_text(json.dumps({"id": "demo", "action": "update", "phase": "download"}), encoding="utf-8")
        with self.reg.launching:
            job = threading.Thread(target=installer.recover, kwargs={"wait": True})
            job.start()
            job.join(0.2)
            self.assertTrue(journal.exists())
        job.join(5)
        self.assertFalse(journal.exists())

    def test_starts_after_an_installer_are_not_counted_as_stopping_by_itself(self):
        self.supervise(often=2)
        self.comes_up = True
        self.step()
        for _ in range(4):
            self.run_for(70)
            self.healthy["demo"] = False
            self.watcher.held = lambda ident: "中控台正在更新它"
            self.run_for(3)
            self.watcher.held = lambda ident: ""
            self.run_for(3)
        self.assertEqual((len(self.starts), self.watcher.keeps_stopping()), (5, []))

    def test_the_button_under_a_note_changes_nothing(self):
        self.supervise(times=1)
        self.step()
        self.run_for(START_SECONDS)
        self.watcher.held = lambda ident: "中控台正在更新它"
        with self.assertRaises(ValueError):
            self.watcher.start_now("demo")
        self.watcher.held = lambda ident: ""
        self.assertIn("连着 1 次没起来，中控台不再自动试。上次没起来的原因", self.words())

    def test_not_while_an_outside_installer_left_its_note_and_at_once_when_it_is_gone(self):
        clock = lambda: time.time() + self.now - 1000 + SETTLE_SECONDS + 1  # real files, so a real clock
        self.supervise(wall=clock)
        self.healthy["demo"] = True
        self.step()
        note = panel_launch.hold_path(self.reg.get("demo"))
        self.assertEqual(note, self.plugins / ".install/hold/demo")
        note.parent.mkdir(parents=True)
        note.write_text("")
        self.healthy["demo"] = False
        self.run_for(60)
        self.assertEqual(self.starts, [])
        self.assertIn("安装程序正在换它的文件。弄完会自动启动它", self.words())
        self.assertTrue(self.watcher.expects("demo"))
        with self.assertRaisesRegex(ValueError, "正在换它的文件"):
            self.watcher.start_now("demo")
        note.unlink()
        self.step(seconds=1)
        self.assertEqual(len(self.starts), 1)

    def test_a_note_left_behind_stops_counting_by_itself(self):
        self.supervise(wall=lambda: time.time() + self.now - 1000 + SETTLE_SECONDS + 1)
        note = panel_launch.hold_path(self.reg.get("demo"))
        note.parent.mkdir(parents=True)
        note.write_text("")
        self.run_for(90)
        self.assertEqual(self.starts, [])
        self.run_for(30)
        self.assertEqual(len(self.starts), 1)

    def test_without_a_note_it_waits_until_the_files_have_been_quiet_for_a_while(self):
        self.supervise(wall=lambda: time.time() + self.now - 1000)  # the manifest was written just now
        self.run_for(SETTLE_SECONDS - 2)
        self.assertEqual(self.starts, [])
        self.run_for(3)
        self.assertEqual(len(self.starts), 1)

    def test_a_folder_that_is_gone_is_not_started_and_soon_not_waited_for(self):
        self.supervise()
        self.healthy["demo"] = True
        self.step()
        shutil.rmtree(self.plugins / "demo")
        self.healthy["demo"] = False
        self.run_for(SETTLE_SECONDS - 1)
        self.assertTrue(self.watcher.expects("demo"))  # an installer may be putting the new one there
        self.run_for(60)
        self.assertEqual((self.starts, self.watcher.expects("demo"), self.watcher.given_up()), ([], False, []))
        self.assertIn("文件夹不在了", self.words())

    def test_another_manifest_is_read_and_tried_afresh(self):
        self.supervise(times=1)
        self.step()
        self.run_for(START_SECONDS)
        self.assertTrue(self.watcher.given_up())
        self.write("demo", "{ half")
        self.step(seconds=1)
        self.assertEqual(self.reg.get("demo").version, "1.0.0")  # half written: what was read still stands
        self.write("demo", {**manifest(api={"url": "http://127.0.0.1:1", "tokenFile": "token"},
                                       manage={"start": {"command": ["python", "-V"]}, "autostart": True}), "version": "2.0.0"})
        self.step(seconds=1)
        self.assertEqual(self.reg.get("demo").version, "2.0.0")
        self.step(seconds=1)
        self.assertEqual(len(self.starts), 2)


@unittest.skipUnless(shutil.which("powershell"), "needs Windows PowerShell")
class OwnInstaller(unittest.TestCase):
    def test_the_overlay_copy_leaves_the_note_only_while_it_changes_plugins(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            code = ("import pathlib,sys\nhere=pathlib.Path(__file__).parent\n"
                    "(here.parent.parent/'seen.txt').write_text(sys.argv[1]+' '+str((here.parent/'.install/hold/demo').exists()))\n")
            for root in ("data", "overlay"):
                folder = home / root / "plugins/demo"
                folder.mkdir(parents=True)
                (folder / "server.py").write_text(code, encoding="utf-8")
                (folder / "plugin.json").write_text(json.dumps(manifest()), encoding="utf-8")
            broken = home / "overlay/plugins/slip/plugin.json"
            broken.parent.mkdir()
            broken.write_text("{,", encoding="utf-8")
            done = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1"),
                 "-InstallDir", str(home / "app"), "-DataDir", str(home / "data"), "-Overlay", str(home / "overlay"),
                 "-StartMenuDir", str(home), "-StartupDir", str(home), "-NoAutostart", "-PreserveRunning"],
                capture_output=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue((home / "data/plugins/slip/plugin.json").exists())
            self.assertEqual((home / "data/seen.txt").read_text(), "stop True")
            self.assertEqual(list((home / "data/plugins/.install/hold").iterdir()), [])


class Log(World):
    def test_a_switched_off_plugin_that_still_runs_keeps_a_tidy_log_too(self):
        self.supervise()
        self.reg.disabled.add("demo")
        self.reg.scan()
        path = self.plugins / ".install/logs/demo.log"
        path.parent.mkdir(parents=True)
        path.write_text("x " + SECRET, encoding="utf-8")
        self.watcher.tick()
        self.assertEqual(path.read_text(encoding="utf-8"), "x " + "*" * len(SECRET))

    def test_a_start_that_cannot_even_run_is_written_down_and_told(self):
        self.remote(manage={"start": {"command": ["no-such-program-here", "%SOME_SECRET%"]}, "autostart": True})
        self.reg = self.registry()
        self.reg.health = lambda ident, fresh=False: DOWN
        self.watcher = Supervisor(self.reg, clock=lambda: self.now, wall=lambda: 1e10 + self.now)
        self.step()
        self.assertIn("自动启动（第 1 次）没做成", self.log())
        self.assertIn("没起来：找不到它要运行的程序 no-such-program-here", self.log())
        with self.assertRaisesRegex(ValueError, "找不到它要运行的程序"):
            self.watcher.start_now("demo")
        self.assertIn("手动启动没做成", self.log())

    def test_command_time_and_output_are_kept_without_the_token(self):
        os.environ["PLUGIN_TEST_VALUE"] = "from-the-environment"
        self.addCleanup(os.environ.pop, "PLUGIN_TEST_VALUE")
        self.remote(manage={"start": {"command": [sys.executable, "-c", f"print('hello', '{SECRET}')", "%PLUGIN_TEST_VALUE%"]}})
        registry = self.registry()
        plugin = registry.get("demo")
        registry.start("demo", how="手动启动")
        self.assertEqual(registry.started["demo"].wait(30), 0)
        panel_launch.tidy_log(plugin, SECRET)
        text = self.log()
        self.assertRegex(text, r"== \d{4}-\d\d-\d\d \d\d:\d\d:\d\d 手动启动：")
        self.assertIn("hello", text)
        self.assertIn("%PLUGIN_TEST_VALUE%", text)
        for secret in (SECRET, "from-the-environment"):
            self.assertNotIn(secret, text)

    def test_a_long_log_is_cut_while_the_program_still_writes_to_it(self):
        plugin = SimpleNamespace(id="demo", folder=self.plugins / "demo", tidied=None,
                                 manage={"start": {"command": ["x"]}})
        plugin.folder.mkdir()
        code = "import sys\nprint('x' * 99 + chr(10), end='', flush=True)\nfor line in sys.stdin: print('after', line, end='', flush=True)"
        kept = {}

        def popen(args, **options):
            kept["p"] = subprocess.Popen(args, **{**options, "stdin": subprocess.PIPE}, text=True)
            return kept["p"]
        process = panel_launch.launch(plugin, [sys.executable, "-c", code], "start", popen=popen)
        path = panel_launch.log_path(plugin)
        try:
            for _ in range(500):
                if b"xxx" in path.read_bytes():
                    break
                time.sleep(0.02)
            with panel_launch.open_log(path) as out:
                out.write(b"filler\n" * (panel_launch.LOG_LIMIT // 7 + 1))
            panel_launch.tidy_log(plugin)
            self.assertLess(path.stat().st_size, panel_launch.LOG_KEEP + 200)
            process.stdin.write("cut\n")
            process.stdin.close()
            self.assertEqual(process.wait(30), 0)
        finally:
            process.kill()
            process.wait()
        data = path.read_bytes()
        self.assertTrue(data.startswith("-- 前面的内容太长，已经删掉\nfiller".encode()))
        self.assertTrue(data.rstrip().endswith(b"after cut"))
        self.assertNotIn(b"\0", data)


class Bell(World):
    """What the bell and the dots show while an interface is away."""

    def console(self):
        fake = SimpleNamespace(plugins=self.reg, supervisor=self.watcher, plugin_alerts={}, todo_last={}, ask_alerts=set(), count=None, closed=False,
                               _lock=threading.RLock(), sent=[], settings=Settings(self.home), config=panel_config.Config(),
                               data_root=self.home)
        for name in ("_api_pending", "_read_alerts", "_shell_todo", "_file_problems", "_api_settings_seen", "_alert_dots"):
            setattr(fake, name, MethodType(getattr(panel.Panel, name), fake))
        fake._set_todo = lambda count: setattr(fake, "count", count)
        fake.update_todo = lambda: fake._api_pending()
        fake.broadcast_state = lambda: fake.sent.append(fake._alert_dots())
        return fake

    def test_nothing_jumps_while_it_is_started_again_and_a_notice_takes_over_when_it_is_not(self):
        self.supervise(times=2)
        self.reg.todo = lambda ident, problems=None: [{"id": f"{ident}:1", "kind": "plugin", "title": "等你"}]
        self.reg.alerts = lambda ident: {"pages": {ident: {"alert": True, "badge": 2}}, "todo": "1"}
        self.healthy["demo"] = True
        self.step()
        fake = self.console()
        fake._read_alerts({})
        dots = fake._alert_dots()
        self.assertEqual((fake.count, dots), (1, {"pluginAlerts": {"demo": {"alert": True, "badge": 2}}}))

        self.healthy["demo"] = False
        fake.sent.clear()
        for _ in range(60):  # stopped, waited for, started, and once not come up
            self.step(seconds=1)
            fake._read_alerts({})
            answer = fake._api_pending()
            self.assertEqual((fake.count, fake._alert_dots(), fake.sent), (1, dots, []))
        self.assertIn("正在重新启动，先显示它上一次报的", answer["message"])

        self.run_for(60)
        fake._read_alerts({})
        answer = fake._api_pending()
        self.assertEqual((fake.count, fake._alert_dots()), (1, {}))
        item, = answer["items"]
        self.assertEqual((item["title"], item["plugin"]), ("「示例」的接口没在跑，中控台不再自动试了", "demo"))
        self.assertIn("健康检查还没通过", item["text"])
        self.assertTrue(item["log"].endswith("demo.log"))

        self.healthy["demo"] = True
        self.step(seconds=5)
        self.assertEqual([i["title"] for i in fake._api_pending()["items"]], ["等你"])

    def test_one_that_keeps_stopping_has_a_card_beside_its_own(self):
        self.supervise()
        self.healthy["demo"] = True
        self.step()
        self.reg.todo = lambda ident, problems=None: [{"id": "demo:1", "kind": "plugin", "title": "等你"}]
        fake = self.console()
        self.watcher._watch("demo").often = 6
        first, own = fake._api_pending()["items"]
        self.assertEqual((first["title"], own["title"]), ("「示例」的接口老是停，30 分钟里拉起了 6 次", "等你"))
        self.assertIn("demo.log", first["text"])

    def test_a_question_that_fails_because_it_just_stopped_keeps_the_dots(self):
        self.supervise()
        self.healthy["demo"] = True
        self.step()
        fake = self.console()
        self.reg.todo = lambda ident, problems=None: []
        self.reg.alerts = lambda ident: {"pages": {"demo": {"alert": True}}, "todo": "1"}
        fake._read_alerts({})

        def gone(ident):
            self.healthy["demo"] = False
            raise panel.PluginError("没启动")
        self.reg.alerts = gone
        fake._read_alerts({})
        self.assertTrue(fake._alert_dots())


class WrongFiles(World):
    def test_settings_with_a_slip_are_kept_aside_and_never_written_over(self):
        text = '{"pluginDirs": ["mine"], "disabledPlugins": ["billing"],, "theme": "light"}'
        (self.home / "settings.json").write_text(text, encoding="utf-8")
        settings = Settings(self.home)
        settings.set_theme("light")
        settings.set_geometry(1, 2, 900, 700)
        backup, = self.home.glob("settings.json.bad-*")
        self.assertEqual(backup.read_text(encoding="utf-8"), text)

        self.supervise()
        fake = Bell.console(self)
        item, = fake._api_pending()["items"]
        self.assertIn("第 1 行第", item["title"])
        self.assertIn(str(backup), item["text"])
        self.assertEqual(len(Bell.console(self)._api_pending()["items"]), 1)  # still told after the console was closed
        fake._api_settings_seen({})
        self.assertEqual((fake._api_pending()["items"], Settings(self.home).broken()), ([], None))
        self.assertEqual((Settings(self.home).theme(), backup.exists()), ("light", True))

    def test_good_settings_that_were_only_held_for_a_moment_are_used_as_they_are(self):
        path = self.home / "settings.json"
        path.write_text('{"theme": "light", "disabledPlugins": ["billing"]}', encoding="utf-8")
        before, real, reads = path.read_bytes(), Path.read_text, []

        def read(file, *args, **kwargs):
            reads.append(file)
            if len(reads) == 1:
                raise PermissionError(13, "Permission denied")
            return real(file, *args, **kwargs)
        with patch.object(Path, "read_text", read):
            settings = Settings(self.home)
        self.assertEqual(len(reads), 2)
        self.assertEqual((settings.theme(), settings.disabled_plugins(), settings.broken()), ("light", {"billing"}, None))
        self.assertEqual((path.read_bytes(), list(self.home.glob("settings.json.bad-*"))), (before, []))
        settings.set_theme("dark")
        self.assertEqual(Settings(self.home).disabled_plugins(), {"billing"})

    def test_settings_that_stay_unreadable_are_neither_moved_nor_written(self):
        path = self.home / "settings.json"
        path.write_text('{"theme": "light"}', encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=PermissionError(13, "Permission denied")):
            settings = Settings(self.home)
        settings.set_theme("dark")
        self.assertEqual((path.read_text(encoding="utf-8"), list(self.home.glob("settings.json.bad-*"))), ('{"theme": "light"}', []))
        self.assertIn("读不到它", settings.broken()[0])

    def test_settings_that_cannot_be_moved_are_left_alone(self):
        (self.home / "settings.json").write_text("[1]", encoding="utf-8")
        with (self.home / "settings.json").open("rb"):  # held open: Windows will not rename it
            settings = Settings(self.home)
            settings.set_theme("light")
        self.assertEqual((settings.theme(), (self.home / "settings.json").read_text()), ("light", "[1]"))
        self.assertEqual(settings.broken(), ("最外层要是一对花括号", ""))

    def test_a_missing_settings_file_is_no_problem(self):
        settings = Settings(self.home)
        settings.set_theme("light")
        self.assertEqual((settings.broken(), Settings(self.home).theme()), (None, "light"))

    def test_config_with_a_slip_is_said_on_the_pages(self):
        (self.home / "config.json").write_text('{"schedulerCli": "a\\x"}', encoding="utf-8")
        config = panel_config.load(self.home)
        self.assertIn("第 1 行", config.problem)
        self.supervise()
        fake = Bell.console(self)
        fake.config = config
        self.assertIn("config.json 用不了", fake._api_pending()["items"][0]["title"])
        self.assertEqual((self.home / "config.json").read_text(encoding="utf-8"), '{"schedulerCli": "a\\x"}')

    def test_numbers_in_config(self):
        config = panel_config.make({"pluginRetrySeconds": 40, "pluginRetryTimes": 0, "pluginRetryMaxSeconds": True, "problem": "x",
                                    "pluginOftenTimes": 1, "pluginOftenMinutes": 60})
        self.assertEqual((config.pluginRetrySeconds, config.pluginRetryTimes, config.pluginRetryMaxSeconds, config.problem), (40, 5, 300, ""))
        self.assertEqual((config.pluginOftenTimes, config.pluginOftenMinutes), (5, 60))


if __name__ == "__main__":
    unittest.main()
