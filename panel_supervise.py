"""Keeps the data interfaces of the plugins that asked for it (`manage.autostart`) running while the console is open.

One `Watch` per plugin goes round like this:

    up       the health check passes
    down     it does not; `due` says when it is started (again)
    starting its start command was given; only the health check decides whether that worked
    failed   not tried again by itself: the user has to look (or, without autostart, the user's own start failed)

Nothing here waits for a start command to end: usually it is the service itself. Every plugin is looked at in a
shared pool, so slow checks can run concurrently without holding up the page.
"""
from contextlib import suppress
from concurrent.futures import ThreadPoolExecutor
import threading
import time

from panel_launch import log_path, on_hold, write_log
from panel_plugins import parse_manifest, tidy

SETTLE_SECONDS = 20   # after an interface that was running stops, or its files change: an installer may be at work
START_SECONDS = 30    # how long a start command has until the health check must pass
STABLE_SECONDS = 60   # one that falls over sooner after being started counts as not having come up
GONE = "它的文件夹不在了（可能被卸载或移走），到插件管理页点「刷新」"


class Watch:
    def __init__(self):
        self.lock = threading.Lock()
        self.busy = False      # a look at it is under way
        self.look_at = 0.0     # when to look next
        self.phase = None      # None until the first look
        self.failures = 0      # in a row
        self.due = 0.0         # down: when to start it
        self.due_clock = ""    # the same for people
        self.deadline = 0.0    # starting: until when it may take
        self.began = 0.0
        self.up_since = 0.0
        self.process = None    # up: the program started here, while it runs; None when somebody else's answers
        self.fell = False      # it stopped answering soon after coming up; whether it really stopped is still open
        self.pulls = []        # when it was brought back after having stopped by itself
        self.often = 0         # the user is being told: this many times within the span
        self.pulling = False   # the start under way is such a one
        self.manual = False    # the last start was the user's
        self.why = ""          # why the last start did not work
        self.released = False  # whoever changed them said so, so there is no need to wait and see
        self.gone = None       # since when its manifest is missing


class Supervisor:
    def __init__(self, registry, *, held=lambda ident: "", rescan=None, on_change=None, cancel=None,
                 check=5, retry=20, retry_max=300, times=5, often=5, often_minutes=30,
                 clock=time.monotonic, wall=time.time, on_recovery=None):
        self.registry = registry
        self.held = held                              # the console's own install action on this plugin, in words
        self.rescan = rescan or registry.scan
        self.on_change = on_change or (lambda: None)  # what waits for the user may have changed
        self.on_recovery = on_recovery or (lambda ident: None)
        self.cancel = cancel or threading.Event()
        self.check, self.retry, self.retry_max, self.times = check, retry, retry_max, times
        self.often, self.often_minutes = often, often_minutes
        self.clock, self.wall = clock, wall
        self._watches = {}
        self._tidy_at = 0.0
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="plugin-watch")
        self._wake = threading.Event()
        self.hidden = False

    # ---------- which plugins ----------
    @staticmethod
    def startable(plugin):
        return plugin.state == "ok" and plugin.remote and bool(plugin.manage.get("start"))

    @classmethod
    def wanted(cls, plugin):
        return cls.startable(plugin) and bool(plugin.manage.get("autostart"))

    def _watch(self, ident):
        with self._lock:
            return self._watches.setdefault(ident, Watch())

    # ---------- the round ----------
    def run(self):
        while not self.cancel.is_set():
            self._wake.clear()
            delay = self.check
            with suppress(Exception):
                delay = self.tick()
            self._wake.wait(delay)

    def close(self):
        self.cancel.set()
        self._wake.set()
        with self._lock:
            self._pool.shutdown(wait=False, cancel_futures=True)

    def wake(self):
        self._wake.set()

    def set_hidden(self, hidden):
        with self._lock:
            self.hidden = hidden
            self._tidy_at = 0
            if not hidden:
                for watch in self._watches.values():
                    watch.look_at = 0
        self._wake.set()

    def recovering(self, ident):
        with self._lock:
            watch = self._watches.get(ident)
            return watch and watch.phase in ("down", "starting")

    def interval(self, watch):
        if watch.phase == "starting":
            return 1
        if self.hidden and watch.phase not in ("down", "failed"):
            return max(20, self.check)
        return self.check

    def tick(self):
        plugins = {p.id: p for p in self.registry.active() if self.startable(p)}
        with self._lock:
            for ident in [i for i in self._watches if i not in plugins]:
                del self._watches[ident]
        if self.clock() >= self._tidy_at:  # the program of a switched-off plugin may still be writing
            self._tidy_at = self.clock() + (max(20, self.check) if self.hidden else self.check)
            self.registry.expire_connections()
            for plugin in list(self.registry.listed):
                if plugin.id not in plugins:
                    tidy(plugin)
        for ident, plugin in plugins.items():
            watch = self._watch(ident)
            with self._lock:
                if watch.busy or self.clock() < watch.look_at or self.cancel.is_set():
                    continue
                watch.busy = True
                self._pool.submit(self._look, plugin, watch)
        with self._lock:
            due = min((w.look_at for w in self._watches.values() if not w.busy), default=self._tidy_at)
            return max(0, min(due, self._tidy_at) - self.clock())

    def _look(self, plugin, watch):
        try:
            self.step(plugin, watch)
        except Exception as err:
            write_log(plugin, f"看护它时出了意外错误：{type(err).__name__}")
        finally:
            with self._lock:
                watch.look_at = self.clock() + self.interval(watch)
                watch.busy = False
            self._wake.set()

    def step(self, plugin, watch=None):
        """One look at one plugin: ask how it is, then do what follows from that."""
        watch = watch or self._watch(plugin.id)
        if not self.startable(plugin) or self.registry.get(plugin.id) is not plugin:
            return  # nothing to keep running, or the folders were read again meanwhile
        tidy(plugin)
        if not self.wanted(plugin) and watch.phase not in ("starting", "failed"):
            return  # started by hand only, and nobody did
        ok, reason = self.registry.health(plugin.id, fresh=True)
        with watch.lock:
            phase = watch.phase
            before = self._attention(watch, plugin)
            self._is_up(plugin, watch) if ok == "ok" else self._is_down(plugin, watch, reason)
            changed = before != self._attention(watch, plugin)
            recovering = watch.phase in ("starting", "down")
        if phase != watch.phase and (recovering or phase in ("down", "starting")):
            self.on_recovery(plugin.id)
        if changed:
            self.on_change()

    def _is_up(self, plugin, watch):
        now = self.clock()
        process = self.registry.started.get(plugin.id) if self.registry.running(plugin.id) else None
        if watch.phase != "up":
            if watch.phase == "starting" or process is None or process is not watch.process:
                watch.up_since = now  # else it never stopped, a check or two just did not get through
            if watch.phase == "starting":
                write_log(plugin, f"起来了，用了 {max(0, round(now - watch.began))} 秒")
                if watch.pulling:
                    self._pulled(plugin, watch, now)
            elif watch.failures:
                write_log(plugin, "它自己恢复了")
            watch.phase, watch.released, watch.gone, watch.fell, watch.pulling = "up", False, None, False, False
        watch.process = process
        if watch.pulls and now - watch.pulls[-1] >= self.often_minutes * 60:
            watch.pulls, watch.often = [], 0
        if now - watch.up_since >= STABLE_SECONDS:  # not sooner: one that keeps falling over must not count anew every time
            watch.failures, watch.why = 0, ""
        if self._reread(plugin):
            watch.pulls, watch.often = [], 0

    def _pulled(self, plugin, watch, now):
        watch.pulls = [at for at in watch.pulls if now - at < self.often_minutes * 60] + [now]
        if len(watch.pulls) >= self.often:
            watch.often = max(watch.often, len(watch.pulls))
            write_log(plugin, f"{self.often_minutes} 分钟里拉起了 {len(watch.pulls)} 次")

    def _is_down(self, plugin, watch, reason):
        now, auto = self.clock(), self.wanted(plugin)
        if watch.phase in (None, "up"):
            watch.fell = watch.phase == "up" and bool(watch.began) and now - watch.up_since < STABLE_SECONDS
            watch.pulling = watch.phase == "up"
            # At the start of the console there is nothing to wait for; later an installer may have stopped it.
            watch.due = now + (SETTLE_SECONDS if watch.phase == "up" else 0)
            watch.phase = "down"
        if self._hold(plugin):
            watch.phase, watch.released, watch.fell, watch.pulling = "down" if auto else None, True, False, False
            watch.failures, watch.why, watch.due = 0, "", now
            return
        if watch.fell:
            # One check that fails says little on a busy computer. Its program having ended does; where the program that
            # answered is not known, not answering until it would be started again.
            ended = not self.registry.running(plugin.id) if watch.process else now >= watch.due
            if ended:
                watch.fell = False
                self._not_up(plugin, watch, f"起来后不到 {STABLE_SECONDS} 秒又停了（{reason}）", least=SETTLE_SECONDS)
                return
        if watch.phase == "starting":
            if now >= watch.deadline:
                process = self.registry.started.get(plugin.id)
                code = process.poll() if process else None
                self._not_up(plugin, watch, f"等了 {START_SECONDS} 秒，健康检查还没通过（{reason}）"
                             + (f"；启动命令已经退出，退出码 {code}" if code else ""))
            return
        if not auto:
            return
        try:
            quiet = self.wall() - (plugin.folder / "plugin.json").stat().st_mtime
            watch.gone = None
        except OSError:
            watch.gone = now if watch.gone is None else watch.gone  # being replaced, or uninstalled
            return
        if self._reread(plugin):
            watch.failures, watch.why, watch.pulls, watch.often = 0, "", [], 0  # another version is worth another try
            if watch.phase == "failed":
                watch.phase = "down"
            return  # with the new manifest in the next round
        if watch.phase == "failed" or now < watch.due or not watch.released and 0 <= quiet < SETTLE_SECONDS:
            return
        self._start(plugin, watch, manual=False)

    def _hold(self, plugin):
        return self.held(plugin.id) or ("安装程序正在换它的文件" if on_hold(plugin, self.wall()) else "")

    def _reread(self, plugin):
        """An installer outside the console put another manifest there: new address, new commands."""
        if plugin.stamp == plugin.stamp_now() or parse_manifest(plugin.folder).state != "ok" or self._hold(plugin):
            return False
        self.rescan()
        return True

    # ---------- starting ----------
    def _start(self, plugin, watch, *, manual):
        """With `watch.lock` held. An install action of the console cannot begin while this is under way.
        Returns why it was not even tried, or ""."""
        with self.registry.launching:
            if self.cancel.is_set():
                return "中控台正在关闭"
            if hold := self._hold(plugin):
                return f"{hold}，弄完再试"
            if self.registry.running(plugin.id):
                # Often the service itself, so it is neither ended for being slow nor joined by a second one.
                self._not_up(plugin, watch, "上次启动的程序还在跑，但接口一直不应答，所以没有再起一个；点「启动」会先停掉它")
                return ""
            watch.manual, watch.began = manual, self.clock()
            how = "手动启动" if manual else f"自动启动（第 {watch.failures + 1} 次）"
            try:
                self.registry.start(plugin.id, how=how)
            except (OSError, ValueError) as err:
                text = str(err) if isinstance(err, ValueError) else f"它的程序启动不了：{err.strerror or err}"
                write_log(plugin, f"{how}没做成")
                self._not_up(plugin, watch, text)
                return ""
            watch.phase, watch.released, watch.deadline = "starting", False, self.clock() + START_SECONDS
            return ""

    def _not_up(self, plugin, watch, why, least=0):
        watch.failures += 1
        watch.why, watch.fell = why, False  # counted once, whatever becomes of its program afterwards
        write_log(plugin, f"没起来：{why}")
        if not self.wanted(plugin):
            watch.phase = "failed"
        elif watch.failures >= self.times:
            watch.phase = "failed"
            write_log(plugin, f"连着 {watch.failures} 次没起来，不再自动试")
        else:
            wait = max(min(self.retry * 2 ** (watch.failures - 1), self.retry_max), least)
            watch.phase, watch.due = "down", self.clock() + wait
            watch.due_clock = time.strftime("%H:%M:%S", time.localtime(self.wall() + wait))

    def start_now(self, ident):
        """The user pressed「启动」. Raises ValueError with the reason when nothing can be started."""
        plugin = self.registry.get(ident)
        if not plugin or not self.startable(plugin):
            raise ValueError("这个插件没有提供启动方式")
        if self.registry.health(plugin.id, fresh=True)[0] == "ok":
            return {"ok": True, "message": "它已经在跑了"}
        watch = self._watch(plugin.id)
        with watch.lock:
            if watch.phase == "starting":
                return {"ok": True, "message": "已经在启动了，稍等"}
            if hold := self._hold(plugin):
                raise ValueError(f"{hold}，弄完再试")
            if self.registry.running(plugin.id):
                write_log(plugin, "手动启动：上次启动的程序还在跑但不应答，先停掉它")
                self.registry.end(plugin.id)
            watch.failures, watch.why, watch.fell, watch.pulling = 0, "", False, False
            problem = self._start(plugin, watch, manual=True) or watch.why
            watch.look_at = 0.0
        self._wake.set()
        self.on_recovery(plugin.id)
        self.on_change()
        if problem:
            raise ValueError(problem)
        return {"ok": True, "message": "已发出启动命令"}

    # ---------- for the rest of the console ----------
    def _attention(self, watch, plugin):
        """What of it the user is told; `on_change` follows when this becomes another."""
        return self.wanted(plugin) and (watch.phase == "failed", watch.often)

    def expects(self, ident):
        """It is down for a moment only, so what it last reported still stands."""
        plugin = self.registry.get(ident)
        if not plugin or not self.wanted(plugin):
            return False
        watch = self._watch(plugin.id)
        return watch.phase != "failed" and (watch.gone is None or self.clock() - watch.gone < SETTLE_SECONDS)

    def given_up(self):
        """(plugin, why) of the ones the user has to look at."""
        rows = [(p, self._watch(p.id)) for p in self.registry.active() if self.wanted(p)]
        return [(p, w.why) for p, w in rows if w.phase == "failed"]

    def keeps_stopping(self):
        """(plugin, how many times) of the ones that run, but only because they are started again and again."""
        rows = [(p, self._watch(p.id)) for p in self.registry.active() if self.wanted(p)]
        return [(p, w.often) for p, w in rows if w.often and w.phase != "failed"]

    def tell(self, plugin):
        """For a plugin whose interface is not running: what the console is doing about it, where the log is, and
        whether it may come up without the user doing anything more."""
        if not self.startable(plugin):
            return {}
        watch = self._watch(plugin.id)
        return {"watch": self._words(plugin, watch), "log": str(log_path(plugin)),
                "coming": watch.phase == "starting" or self.expects(plugin.id)}

    def _words(self, plugin, watch):
        auto, last = self.wanted(plugin), f"上次没起来的原因：{watch.why}。" if watch.why else ""
        if hold := self._hold(plugin):
            return f"{hold}。弄完" + ("会自动启动它。" if auto else "再点「启动」。")
        if watch.phase == "starting":
            begun = "已经发出启动命令" if watch.manual else f"正在自动启动它（第 {watch.failures + 1} 次）"
            return f"{begun}，最多等 {START_SECONDS} 秒。{last}"
        if not auto:
            return f"没启动成。{last}" if watch.phase == "failed" else "它没有设成自动启动，要用时点「启动」。"
        if watch.gone is not None:
            return GONE + "。"
        if watch.phase == "failed":
            return f"连着 {watch.failures} 次没起来，中控台不再自动试。{last}处理好以后点「启动」。"
        if watch.failures:
            return (f"中控台正在自动重试：已经试了 {watch.failures} 次，{watch.due_clock} 再试；"
                    f"连着 {self.times} 次起不来就停下，在待处理里提醒你。{last}")
        return f"刚停下。{SETTLE_SECONDS} 秒左右还没恢复，中控台会自动启动它。" if watch.phase == "down" else "中控台马上检查并启动它。"
