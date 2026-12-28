"""The window comes back when its WebView2 processes die, and a reinstall waits for the old browser."""

import isolation  # noqa: F401  first of all

import ctypes as ct
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch

import webview_host as wh

ROOT = Path(__file__).resolve().parents[1]


class FakeView:
    """Stands in for one WebView2 browser; a test reports failures the way the COM handler does."""

    made = []
    errors = []  # what the next browsers fail to start with

    def __init__(self, *_):
        self.browser, self.failures, self.closed, self.navigations = True, [], False, 0
        self.error = self.errors.pop(0) if self.errors else None
        self.made.append(self)

    def navigate(self):
        self.navigations += 1

    def set_visible(self, visible):
        pass

    def resize(self, width, height):
        pass

    def close(self):
        self.closed = True


@unittest.skipUnless(os.name == "nt", "Windows Tk interface")
class Recovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        FakeView.made, FakeView.errors = [], []
        for name, value in (("WebView", FakeView), ("RECOVERY_DELAYS_MS", (1, 1, 1)), ("WATCH_MS", 5)):
            replaced = patch.object(wh, name, value, create=True)
            replaced.start()
            self.addCleanup(replaced.stop)
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.host = wh.WebViewHost(self.root, self.state, "http://127.0.0.1:1/", "http://127.0.0.1:1/", auto_init=False)
        self.host.pack()
        self.host.start()
        self.load()

    def pump(self, check, seconds=3):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, "the window did not get there")
            self.root.update()
            time.sleep(.005)

    def load(self):
        """The current browser's page reports in."""
        self.pump(lambda: self.host.view is not None)
        self.host.mark_ready()
        self.pump(lambda: self.host.revealed)

    def report(self, kind):
        self.host.view.failures.append((kind, "reason=crashed code=0xC0000005"))

    def log(self):
        return (self.state / "webview.log").read_text(encoding="utf-8")

    def test_browser_exit_after_the_page_is_shown_builds_a_new_one(self):
        first = self.host.view
        self.report("browser-exited")
        self.pump(lambda: len(FakeView.made) == 2)
        self.assertTrue(first.closed)
        self.load()
        self.assertIn("browser-exited reason=crashed code=0xC0000005", self.log())
        self.assertIn("recovered rebuild", self.log())

    def test_renderer_exit_reloads_the_same_browser(self):
        first = self.host.view
        self.report("renderer-exited")
        self.pump(lambda: first.navigations == 1)
        self.host.mark_ready()
        self.assertIs(self.host.view, first)
        self.assertIn("recovered reload", self.log())

    def test_a_reload_that_never_reports_in_is_replaced(self):
        with patch.object(wh, "RELOAD_TIMEOUT", .05, create=True):
            first = self.host.view
            self.report("renderer-unresponsive")
            self.pump(lambda: len(FakeView.made) == 2)
        self.assertEqual(first.navigations, 1)
        self.assertTrue(first.closed)

    def test_hung_again_during_the_reload_rebuilds(self):
        first = self.host.view
        self.report("renderer-unresponsive")
        self.pump(lambda: first.navigations == 1)
        self.report("renderer-unresponsive")
        self.pump(lambda: len(FakeView.made) == 2)

    def test_helper_processes_are_left_to_the_browser(self):
        self.report("gpu-exited")
        self.pump(lambda: not self.host.view.failures)
        self.assertEqual((len(FakeView.made), self.host.view.navigations), (1, 0))
        self.assertIn("gpu-exited", self.log())

    def test_stops_after_the_limit_and_retry_starts_over(self):
        for _ in range(3):
            self.report("browser-exited")
            self.pump(lambda: self.host.view is None)
            self.load()
        self.report("browser-exited")
        self.pump(lambda: self.host.view is None)
        self.root.after(40, self.root.quit)
        self.root.mainloop()
        self.assertEqual(len(FakeView.made), 4)
        self.assertIsNone(self.host.view)
        self.assertIn("重试", self.host.message.cget("text"))
        self.assertEqual(self.host.retry_button.winfo_manager(), "place")
        self.host.retry_button.invoke()
        self.load()
        self.assertEqual(len(FakeView.made), 5)
        self.assertEqual(self.host.retry_button.winfo_manager(), "")

    def test_a_browser_that_cannot_start_is_retried_then_explained(self):
        FakeView.errors = [OSError("WebView2 HRESULT 0x8007139F")] * 3
        self.report("browser-exited")
        self.pump(lambda: self.host.retry_button.winfo_manager() == "place")
        self.assertIn("WebView2 Runtime", self.host.message.cget("text"))
        self.assertIn("start-failed WebView2 HRESULT 0x8007139F", self.log())

    def test_the_log_stays_small(self):
        (self.state / "webview.log").write_text("x" * wh.LOG_LIMIT, encoding="utf-8")
        self.report("browser-exited")
        self.pump(lambda: len(FakeView.made) == 2)
        self.assertLess((self.state / "webview.log").stat().st_size, 1000)
        self.assertEqual((self.state / "webview.log.1").stat().st_size, wh.LOG_LIMIT)


@unittest.skipUnless(os.name == "nt", "Windows COM")
class ProcessFailedHandler(unittest.TestCase):
    def test_subscribes_to_process_failures(self):
        view = object.__new__(wh.WebView)
        view.browser = None
        with patch.object(wh, "com_call", return_value=0), patch.object(wh.WebView, "add_handler") as add:
            view.configure_browser()
        self.assertIn((25, "79e0aea4-990b-42d9-aa1d-0fcc2e5bc7f1"), [call.args[:2] for call in add.call_args_list])

    def test_reads_kind_reason_and_exit_code_from_the_event(self):
        """A stand-in for ICoreWebView2ProcessFailedEventArgs2: its own methods follow the one it inherits."""
        def getter(value):
            def get(_, out):
                out[0] = value
                return 0
            return ct.WINFUNCTYPE(ct.c_long, ct.c_void_p, ct.POINTER(ct.c_int))(get)

        def query(this, guid, out):
            out[0] = this
            return 0

        methods = [ct.WINFUNCTYPE(ct.c_long, ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_void_p))(query),
                   ct.WINFUNCTYPE(ct.c_ulong, ct.c_void_p)(lambda _: 1),
                   ct.WINFUNCTYPE(ct.c_ulong, ct.c_void_p)(lambda _: 1),
                   getter(1), getter(2), getter(-1073741819)]  # renderer, terminated, 0xC0000005
        table = (ct.c_void_p * len(methods))(*(ct.cast(method, ct.c_void_p).value for method in methods))
        args = ct.c_void_p(ct.addressof(table))
        view = object.__new__(wh.WebView)
        view.closed, view.failures = False, []
        view.process_failed(None, ct.addressof(args))
        self.assertEqual(view.failures, [("renderer-exited", "reason=terminated code=0xC0000005")])


# Runs install.ps1's own restart function against a stand-in panel and stand-in browser processes.
STOP_PANEL = r'''
$ErrorActionPreference = 'Stop'
$ast = [Management.Automation.Language.Parser]::ParseFile($env:T_SCRIPT, [ref]$null, [ref]$null)
$function = $ast.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and
    $n.Name -eq 'Stop-RunningPanel' }, $true)
Invoke-Expression $function.Extent.Text
$running = '*' + [WildcardPattern]::Escape((Join-Path $env:T_APP 'agent_panel.pyw')) + '*'
$stateDir = $env:T_STATE
Stop-RunningPanel
foreach ($id in $env:T_PIDS -split ',') {
    if (Get-Process -Id $id -ErrorAction SilentlyContinue) { "alive $id" } else { "gone $id" }
}
'''


@unittest.skipUnless(os.name == "nt", "Windows install script")
class ReinstallWaitsForTheOldBrowser(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.state = self.home / "data dir"
        self.browser = self.home / "msedgewebview2.exe"
        shutil.copy(Path(sys.base_prefix) / "python.exe", self.browser)  # only its name and command line matter
        self.env = {**os.environ, "PYTHONHOME": sys.base_prefix,
                    "PATH": sys.base_prefix + os.pathsep + os.environ["PATH"]}
        self.started = []
        self.addCleanup(self.stop_all)

    def stop_all(self):
        for process in self.started:
            process.kill()
            process.wait()

    def command(self, folder, seconds):
        return [str(self.browser), "-c", f"import time; time.sleep({seconds})",
                f"--user-data-dir={folder / 'webview2' / 'EBWebView'}"]

    def fake_browser(self, folder, seconds):
        process = subprocess.Popen(self.command(folder, seconds), env=self.env)
        self.started.append(process)
        return process.pid

    def stop_panel(self, *pids):
        began = time.monotonic()
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", STOP_PANEL],
                              env={**os.environ, "T_SCRIPT": str(ROOT / "install.ps1"), "T_APP": str(self.home),
                                   "T_STATE": str(self.state), "T_PIDS": ",".join(map(str, pids))},
                              capture_output=True, text=True, errors="replace", timeout=90)
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.split("\n")
        return {pid: f"gone {pid}" in map(str.strip, lines) for pid in pids}, time.monotonic() - began

    def test_waits_for_this_data_folder_and_no_other(self):
        ours = self.fake_browser(self.state, 6)
        theirs = self.fake_browser(self.home / "another program", 60)
        neighbour = self.fake_browser(Path(f"{self.state} 2"), 60)
        gone, _ = self.stop_panel(ours, theirs, neighbour)
        self.assertEqual(gone, {ours: True, theirs: False, neighbour: False})

    def test_waits_for_the_browser_the_stopped_panel_started_however_it_spelled_the_folder(self):
        pid_file = self.home / "child.pid"
        command = self.command(self.home / "where a link points", 6)
        (self.home / "agent_panel.pyw").write_text(
            "import pathlib, subprocess, time\n"
            f"child = subprocess.Popen({command!r}, creationflags=subprocess.CREATE_NO_WINDOW)\n"
            f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))\n"
            "time.sleep(60)\n", encoding="utf-8")
        panel = subprocess.Popen([str(Path(sys.base_prefix) / "pythonw.exe"), "-B",
                                  str(self.home / "agent_panel.pyw")], env=self.env)
        self.started.append(panel)
        end = time.monotonic() + 15
        while not (pid_file.exists() and pid_file.read_text()):
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)
        gone, _ = self.stop_panel(int(pid_file.read_text()), panel.pid)
        self.assertEqual(set(gone.values()), {True})

    def test_the_wait_has_a_limit(self):
        stuck = self.fake_browser(self.state, 80)
        gone, took = self.stop_panel(stuck)
        self.assertEqual(gone, {stuck: False})
        self.assertTrue(9 < took < 45, took)


if __name__ == "__main__":
    unittest.main()
