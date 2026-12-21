"""In-process driver: runs *inside* the editor process.

Started by ``runner.py`` as::

    python3 agent.py --spec spec.json

It imports the target editor (Enye or Apostrophe), opens the document,
waits for it to settle, then runs a *scenario*: a generator function that
receives a ``Session`` and yields delays. While everything runs, probes
measure the main loop (heartbeat), per-action main-thread time, process CPU
(including child processes), RSS and stalls (with stack samples).

The result is written as JSON to ``spec["out"]``.

Nothing here imports pytest: it must stay importable by the editor process.
"""

import faulthandler
import importlib
import importlib.util
import json
import os
import random
import signal
import sys
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load_enye_harness():
    """Import tests/harness as ``enye_harness`` (see _loader.py)."""
    spec = importlib.util.spec_from_file_location("_enye_harness_loader",
                                                  HERE / "_loader.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.load()


_eh = _load_enye_harness()
procfs = _eh.procfs
summarize = _eh.stats.summarize

perf = time.perf_counter
# Stack-dump request signal. Not SIGUSR1: WebKit (JSC) takes it over for GC.
DUMP_SIGNAL = signal.SIGRTMIN + 6
tcpu = time.thread_time

SYSCALLS_X86_64 = {"0": "read", "1": "write", "7": "poll", "23": "select",
                   "2": "open", "3": "close", "9": "mmap", "16": "ioctl",
                   "61": "wait4", "202": "futex", "232": "epoll_wait", "230": "clock_nanosleep", "257": "openat",
                   "270": "pselect6", "271": "ppoll", "281": "epoll_pwait",
                   "running": "running"}


# ---------------------------------------------------------------------------
# Probes
# ---------------------------------------------------------------------------
class Probes:
    """Heartbeat on the GLib main loop + a watchdog thread.

    * heartbeat: a GLib timeout every ``period_ms``; the gap between beats
      is the main-loop latency. Gaps above ``stall_ms`` are stalls.
    * watchdog thread: notices stalls *while they happen*, samples the main
      thread's Python stack every 20 ms (poor man's profiler), records the
      kernel wait channel of every thread and child process (pipe_write,
      pipe_read, futex...), and samples CPU/RSS once per second.
    * if the main loop does not beat for ``hang_s`` seconds the run is a
      hang: stacks are dumped, a partial result is written and the process
      exits with code 3.
    """

    def __init__(self, glib, stall_ms=250, hang_s=20.0, period_ms=10,
                 sample_s=1.0, on_hang=None):
        self.GLib = glib
        self.period_ms = period_ms
        self.stall_ms = stall_ms
        self.hang_s = hang_s
        self.sample_s = sample_s
        self.on_hang = on_hang
        self.main_ident = threading.get_ident()
        self.pid = os.getpid()
        self.last_beat = perf()
        self.beats = 0
        self.gaps = []            # (t, gap_ms, phase, label) for gaps > 2*period
        self.stalls = []
        self.samples = []
        self.phase = "startup"
        self.label = ""
        self.t0 = perf()
        self._stop = threading.Event()
        self._source = None
        self._thread = None
        self._cur_stall = None
        self._lock = threading.Lock()

    # main thread ----------------------------------------------------------
    def start(self):
        self.last_beat = perf()
        self._source = self.GLib.timeout_add(self.period_ms, self._beat,
                                             priority=self.GLib.PRIORITY_HIGH)
        self._thread = threading.Thread(target=self._watch, name="enye-test-watchdog",
                                        daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._source:
            self.GLib.source_remove(self._source)
            self._source = None
        if self._thread:
            self._thread.join(2)
        faulthandler.cancel_dump_traceback_later()

    def _beat(self):
        now = perf()
        gap = (now - self.last_beat) * 1000.0
        self.last_beat = now
        self.beats += 1
        if gap > 2 * self.period_ms + 5:
            self.gaps.append((round(now - self.t0, 4), round(gap, 2), self.phase, self.label))
        return True

    def set_phase(self, phase, label=""):
        self.phase, self.label = phase, label

    # watchdog thread --------------------------------------------------------
    def _watch(self):
        next_sample = perf()
        armed_at = 0.0
        while not self._stop.wait(0.02):
            now = perf()
            since = (now - self.last_beat) * 1000.0
            if now - armed_at > 1.0 and since < self.stall_ms:
                # Re-arm the C-level hang dumper (works even if the GIL is stuck).
                faulthandler.dump_traceback_later(self.hang_s + 10, exit=True)
                armed_at = now
            hang = False
            with self._lock:
                if since > self.stall_ms:
                    self._sample_stall(since)
                    hang = since > self.hang_s * 1000.0
                elif self._cur_stall is not None:
                    self._close_stall()
            if hang:
                self._hang()
                return
            if now >= next_sample:
                self.samples.append(self.resource_sample())
                next_sample = now + self.sample_s

    def _sample_stall(self, since):
        st = self._cur_stall
        if st is None:
            st = self._cur_stall = {
                "start_s": round(self.last_beat - self.t0, 3),
                "phase": self.phase, "label": self.label,
                "samples": {}, "wchan": {}, "nsamples": 0,
            }
        frame = sys._current_frames().get(self.main_ident)
        stack = "".join(traceback.format_stack(frame)) if frame else "<no frame>"
        st["samples"][stack] = st["samples"].get(stack, 0) + 1
        st["nsamples"] += 1
        if st["nsamples"] in (1, 10, 50) or st["nsamples"] % 250 == 0:
            st["wchan"] = self.wait_channels()
        st["duration_ms"] = round(since, 1)

    @staticmethod
    def _top(samples):
        return [{"count": c, "stack": s} for s, c in
                sorted(samples.items(), key=lambda kv: -kv[1])[:5]]

    def _close_stall(self):
        st, self._cur_stall = self._cur_stall, None
        # exact duration: the heartbeat gap that ended the stall
        for t, gap, *_ in reversed(self.gaps[-50:]):
            if t >= st["start_s"]:
                st["duration_ms"] = max(st["duration_ms"], gap)
                break
        st["samples"] = self._top(st["samples"])
        self.stalls.append(st)

    def finish_open_stall(self):
        with self._lock:
            if self._cur_stall is not None:
                self._close_stall()

    def wait_channels(self):
        """Kernel wait channel of each thread of this process and children."""
        out = {}
        idle = 0
        for tid, name in procfs.thread_names(self.pid).items():
            sc = procfs.syscall(self.pid, tid)
            w = procfs.wchan(self.pid, tid)
            if tid != self.pid and (w.startswith("futex") or w == "do_sys_poll"
                                    or tid == threading.get_native_id()):
                idle += 1           # parked worker threads: not interesting
                continue
            key = "main" if tid == self.pid else f"thread/{name}/{tid}"
            out[key] = f"{w} [{SYSCALLS_X86_64.get(sc, sc)}]"
        out["parked_threads"] = str(idle)
        for st in procfs.descendants(self.pid):
            sc = procfs.syscall(st["pid"])
            out[f"child/{st['comm']}/{st['pid']}"] = (
                f"{procfs.wchan(st['pid'])} [{SYSCALLS_X86_64.get(sc, sc)}] "
                f"state={st['state']}")
        return out

    def resource_sample(self):
        try:
            me = procfs.stat(self.pid)
        except OSError:
            return {}
        kids = procfs.descendants(self.pid)
        return {
            "t": round(perf() - self.t0, 2),
            "phase": self.phase,
            "cpu_self_s": round(me["utime"] + me["stime"], 3),
            # reaped children + live descendants
            "cpu_children_s": round(me["cutime"] + me["cstime"]
                                    + sum(k["utime"] + k["stime"] for k in kids), 3),
            "rss_self_kb": me["rss_kb"],
            "rss_children_kb": sum(k["rss_kb"] for k in kids),
            "threads": me["threads"],
            "children": len(kids),
        }

    def _hang(self):
        with self._lock:
            st = self._cur_stall
            st = dict(st, hang=True, samples=self._top(st["samples"]),
                      wchan=self.wait_channels())
            self.stalls.append(st)
            self._cur_stall = None
        sys.stderr.write(f"\n*** HANG: main loop silent for > {self.hang_s}s; "
                         "dumping all threads ***\n")
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
        sys.stderr.flush()
        if self.on_hang:
            try:
                self.on_hang()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        os._exit(3)

    def heartbeat_summary(self, since_s=None, until_s=None):
        gaps = [g for t, g, *_ in self.gaps
                if (since_s is None or t >= since_s) and (until_s is None or t <= until_s)]
        # a stall still in progress (hang) has no closing heartbeat gap yet
        gaps += [st.get("duration_ms", 0) for st in self.stalls
                 if st.get("hang") and (since_s is None or st["start_s"] >= since_s)]
        return {
            "period_ms": self.period_ms,
            "beats": self.beats,
            "max_gap_ms": round(max(gaps, default=self.period_ms), 1),
            "gaps_over_50ms": sum(g > 50 for g in gaps),
            "gaps_over_100ms": sum(g > 100 for g in gaps),
            "gaps_over_250ms": sum(g > 250 for g in gaps),
            "gaps_over_1s": sum(g > 1000 for g in gaps),
        }


# ---------------------------------------------------------------------------
# Session: what scenarios use
# ---------------------------------------------------------------------------
class Until:
    """Yield ``Until(pred, timeout)`` from a scenario to wait for a condition."""

    def __init__(self, pred, timeout=30.0, poll=0.02, soft=False):
        self.pred, self.timeout, self.poll, self.soft = pred, timeout, poll, soft


class ScenarioTimeout(AssertionError):
    pass


#: ``yield PARK`` (or ``yield None``): stop advancing the scenario but keep
#: the editor running (results are written; the test kills or signals it).
PARK = None


class Session:
    """Handle given to scenario generators. See tests/harness/README.md."""

    def __init__(self, agent):
        self._agent = agent
        self.app = agent.app
        self.window = agent.window
        self.view = agent.window.textview
        self.buffer = self.view.get_buffer()
        self.params = agent.spec.get("params", {})
        self.rng = random.Random(self.params.get("seed", 1234))
        self.records = {}          # label -> list of per-action dicts
        self.custom = {}
        self.Gtk, self.Gdk, self.GLib = agent.Gtk, agent.Gdk, agent.GLib
        self.target = agent.spec["target"]
        self.doc_path = agent.spec.get("doc")
        self.workdir = agent.spec.get("workdir")

    # -- information ---------------------------------------------------------
    @property
    def text(self):
        b = self.buffer
        return b.get_text(b.get_start_iter(), b.get_end_iter(), False)

    @property
    def char_count(self):
        return self.buffer.get_char_count()

    @property
    def cursor(self):
        return self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_offset()

    @property
    def phases(self):
        """Startup timings measured so far (``result["phases"]``), e.g.
        ``process_to_first_frame_ms`` once the first frame is painted."""
        return self._agent.result["phases"]

    def emit(self, **data):
        """Send an event to the test while the scenario runs (the test reads
        it with ``running.read_until(...)``). One JSON object per line."""
        with open(self._agent.spec["events"], "a") as f:
            f.write(json.dumps(data, default=str) + "\n")

    def record(self, key, value):
        """Store a JSON-serialisable value in the result (``result['custom']``)."""
        self.custom[key] = value

    def log(self, *args):
        print("[scenario]", *args, file=sys.stderr, flush=True)

    def sample(self):
        """A resource sample now (CPU seconds, RSS, threads, children)."""
        return self._agent.probes.resource_sample()

    # -- positions -------------------------------------------------------------
    def offset_of(self, where):
        """Resolve a position: int offset, 'start', 'middle', 'end',
        'table' (inside a body cell of the first table past the middle),
        'paragraph' (middle of the longest line), 'line:N', or a float in
        [0,1] (fraction of the document)."""
        n = self.char_count
        if isinstance(where, bool):
            raise ValueError("bad position")
        if isinstance(where, int):
            return max(0, min(n, where))
        if isinstance(where, float):
            return int(n * where)
        if where == "start":
            return 0
        if where == "end":
            return n
        if where == "middle":
            return n // 2
        text = self.text
        if where == "paragraph":
            lines = text.split("\n")
            i = max(range(len(lines)), key=lambda k: len(lines[k]))
            return sum(len(line) + 1 for line in lines[:i]) + len(lines[i]) // 2
        if where == "table":
            start = text.find("\n|", n // 2)
            if start < 0:
                start = text.find("\n|")
            if start < 0:
                raise ValueError("document has no table")
            pos = start + 1
            for _ in range(2):          # skip header and delimiter rows
                pos = text.find("\n", pos) + 1
            cell = text.find("|", pos + 1)
            return cell + 2 if cell > 0 else pos + 2
        if isinstance(where, str) and where.startswith("line:"):
            it = self.buffer.get_iter_at_line(int(where[5:]))
            it = it[1] if isinstance(it, tuple) else it
            return it.get_offset()
        raise ValueError(f"bad position {where!r}")

    def place(self, where):
        """Move the cursor (and scroll to it) without editing."""
        it = self.buffer.get_iter_at_offset(self.offset_of(where))
        self.buffer.place_cursor(it)
        self.view.scroll_mark_onscreen(self.buffer.get_insert())

    # -- timing core -------------------------------------------------------------
    def _timed(self, label, fn, kind="action"):
        """Run *fn* synchronously and record its main-thread cost.

        Recorded per action:
          sync_ms   : wall time of the synchronous call (signal handlers etc.)
          cpu_ms    : main-thread CPU time from this action until the next
                      action with the same label (or the end of the burst):
                      includes layout, drawing and idle handlers it caused
          settle_ms : wall time until the main loop had processed everything
                      more urgent than PRIORITY_DEFAULT_IDLE (events, redraw,
                      layout, timeouts) -- an idle callback at
                      PRIORITY_DEFAULT_IDLE ran
        """
        probes = self._agent.probes
        probes.set_phase("scenario", label)
        recs = self.records.setdefault(label, [])
        c0, t0 = tcpu(), perf()
        if recs and recs[-1].get("_c0") is not None and recs[-1].get("cpu_ms") is None:
            recs[-1]["cpu_ms"] = (c0 - recs[-1]["_c0"]) * 1000.0
        ret = fn()
        t1 = perf()
        rec = {"t": round(t0 - probes.t0, 4), "sync_ms": (t1 - t0) * 1000.0,
               "_c0": c0, "cpu_ms": None, "settle_ms": None, "kind": kind}
        recs.append(rec)

        def settled():
            rec["settle_ms"] = (perf() - t0) * 1000.0
            return False
        self.GLib.idle_add(settled, priority=self.GLib.PRIORITY_DEFAULT_IDLE)
        return ret

    def _wait_settled(self, label, timeout=10.0):
        recs = self.records.get(label, [])
        yield Until(lambda: all(r["settle_ms"] is not None for r in recs[-50:]),
                    timeout, soft=True)

    def _close_cpu_window(self, label):
        recs = self.records.get(label)
        if recs and recs[-1].get("cpu_ms") is None and recs[-1].get("_c0") is not None:
            recs[-1]["cpu_ms"] = (tcpu() - recs[-1]["_c0"]) * 1000.0

    def _paced(self, n, rate, step, label):
        """Call step(i) n times at *rate* per second. Deadline based: if the
        app stalls, the backlog is replayed at once, like queued X events."""
        period = 1.0 / rate
        start = perf()
        for i in range(n):
            deadline = start + i * period
            delay = deadline - perf()
            if delay > 0:
                yield delay
            lateness = (perf() - deadline) * 1000.0
            self._timed(label, lambda: step(i), kind="key")
            self.records[label][-1]["late_ms"] = lateness
        yield period
        self._close_cpu_window(label)
        yield from self._wait_settled(label)

    # -- editing actions (generators: use ``yield from``) -------------------------
    def _commit(self, text):
        """Mimic GtkTextView's commit of typed text (gtk_text_view_commit_text):
        one user action that replaces the selection, inserts at the cursor
        and keeps the cursor on screen."""
        b = self.buffer
        b.begin_user_action()
        b.delete_selection(True, True)
        b.insert_interactive_at_cursor(text, -1, True)
        b.end_user_action()
        self.view.scroll_mark_onscreen(b.get_insert())

    def type(self, text, cps=40, where=None, label="type"):
        """Type *text* one character at a time at *cps* characters/second."""
        if where is not None:
            self.place(where)
        chars = list(text)
        yield from self._paced(len(chars), cps, lambda i: self._commit(chars[i]), label)

    def backspace(self, n, cps=33, where=None, label="backspace"):
        """Key-repeat backspace (*n* presses at *cps*/s)."""
        if where is not None:
            self.place(where)

        def bs(_i):
            b = self.buffer
            b.begin_user_action()
            if not b.delete_selection(True, True):
                it = b.get_iter_at_mark(b.get_insert())
                b.backspace(it, True, True)
            b.end_user_action()
            self.view.scroll_mark_onscreen(b.get_insert())
        yield from self._paced(n, cps, bs, label)

    def paste(self, text, where=None, label="paste", timeout=60.0):
        """Paste *text* through the real clipboard path (paste-clipboard)."""
        if where is not None:
            self.place(where)
        clip = self.view.get_clipboard()
        clip.set_content(self.Gdk.ContentProvider.new_for_value(text))
        expect = self.char_count + len(text) - self._selection_len()
        self._timed(label, lambda: self.view.emit("paste-clipboard"))
        t0 = perf()
        yield Until(lambda: self.char_count == expect, timeout)
        self.records[label][-1]["done_ms"] = (perf() - t0) * 1000.0
        yield 0.05
        self._close_cpu_window(label)

    def insert(self, text, where=None, label="insert"):
        """Insert *text* in one user action, synchronously (no clipboard)."""
        if where is not None:
            self.place(where)
        self._timed(label, lambda: self._commit(text))
        yield 0.05
        self._close_cpu_window(label)

    def _selection_len(self):
        sel = self.buffer.get_selection_bounds()
        if not sel:
            return 0
        return sel[1].get_offset() - sel[0].get_offset()

    def undo(self, label="undo"):
        self._timed(label, self.buffer.undo)
        yield 0.05
        self._close_cpu_window(label)

    def redo(self, label="redo"):
        self._timed(label, self.buffer.redo)
        yield 0.05
        self._close_cpu_window(label)

    def jump(self, where, label="jump"):
        self._timed(label, lambda: self.place(where))
        yield 0.0

    def jumps(self, n, rate=20, label="jump"):
        """*n* random cursor jumps (click somewhere far away) at *rate*/s."""
        targets = [self.rng.random() for _ in range(n)]
        yield from self._paced(n, rate, lambda i: self.place(targets[i]), label)

    def arrows(self, n, rate=30, forward=True, label="arrow"):
        """One-character cursor moves (held arrow key)."""
        def step(_i):
            it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
            (it.forward_char if forward else it.backward_char)()
            self.buffer.place_cursor(it)
            self.view.scroll_mark_onscreen(self.buffer.get_insert())
        yield from self._paced(n, rate, step, label)

    def scroll(self, fraction, label="scroll"):
        """Scroll the editor to *fraction* (0..1) of the document."""
        adj = self.view.get_vadjustment()

        def do():
            adj.set_value(max(0.0, (adj.get_upper() - adj.get_page_size()) * fraction))
        self._timed(label, do)
        yield 0.0

    def scrolls(self, n, rate=30, label="scroll"):
        """*n* mouse-wheel scroll steps at *rate*/s (down 50, up 50, ...)."""
        adj = self.view.get_vadjustment()

        def step(i):
            inc = (adj.get_step_increment() or 20) * 3
            direction = 1 if (i // 50) % 2 == 0 else -1
            adj.set_value(min(max(0.0, adj.get_value() + direction * inc),
                              adj.get_upper() - adj.get_page_size()))
        yield from self._paced(n, rate, step, label)

    def select_all(self, label="select_all"):
        self._timed(label, lambda: self.view.emit("select-all", True))
        yield 0.0

    def unselect(self):
        self.buffer.place_cursor(self.buffer.get_iter_at_mark(self.buffer.get_insert()))

    def toggle_preview(self, on=None, label="preview"):
        w = self.window
        value = (not w.props.preview) if on is None else bool(on)
        self._timed(label, lambda: w.set_property("preview", value))
        yield 0.2
        self._close_cpu_window(label)

    def action(self, name, param=None, label=None):
        """Activate a window or app action ('win.save', 'app.quit', ...)."""
        self._timed(label or name, lambda: self.window.activate_action(name, param))
        yield 0.0

    # -- waiting -----------------------------------------------------------------
    def wait(self, seconds):
        yield float(seconds)

    def until(self, pred, timeout=30.0):
        yield Until(pred, timeout)

    def settle(self, quiet_ms=500, timeout=30.0):
        """Wait until the main loop had no gap > 50 ms for *quiet_ms*."""
        probes = self._agent.probes

        def quiet():
            since = perf() - probes.t0 - quiet_ms / 1000.0
            return not any(t >= since and g > 50 for t, g, *_ in probes.gaps[-200:])
        t_end = perf() + timeout
        yield quiet_ms / 1000.0
        while perf() < t_end and not quiet():
            yield 0.1

    def mark_unmodified(self):
        """Clear the 'document changed' state so quitting won't ask to save."""
        _mark_unmodified(self.window)


def _mark_unmodified(window):
    if hasattr(window, "close_anyway"):
        window.close_anyway = True      # Enye: skip the "save changes?" dialog
    try:
        window.set_property("did_change", False)
    except TypeError:
        pass
    window.textview.get_buffer().set_modified(False)


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------
def _load_scenario(ref):
    mod_ref, _, func = ref.rpartition(":")
    if mod_ref.endswith(".py"):
        path = Path(mod_ref)
        sys.path.insert(0, str(path.parent))
        mspec = importlib.util.spec_from_file_location(
            f"_enye_scenario_{path.stem}", path)
        mod = importlib.util.module_from_spec(mspec)
        mspec.loader.exec_module(mod)
    else:
        mod = importlib.import_module(mod_ref)
    obj = mod
    for part in func.split("."):
        obj = getattr(obj, part)
    return obj


class Agent:
    def __init__(self, spec):
        self.spec = spec
        self.out = Path(spec["out"])
        self.result = {
            "ok": False, "error": None, "target": spec["target"],
            "doc": dict(spec.get("doc_info", {})), "params": spec.get("params", {}),
            "scenario": spec["scenario"], "phases": {},
            # runtime PM state of the display PCI devices (see procfs)
            "gpus": {"process_start": _GPUS_AT_START},
        }
        self.app = self.window = self.probes = None
        self.session = None
        self._t_start = perf()
        self._done = False

    def boot(self):
        tgt = self.spec["target"]
        sys.path.insert(0, tgt["python_path"])
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, Gio, GLib, Gtk
        self.Gtk, self.Gdk, self.GLib, self.Gio = Gtk, Gdk, GLib, Gio
        Gio.Resource._register(Gio.resource_load(tgt["gresource"]))
        appmod = importlib.import_module(f"{tgt['package']}.application")
        try:
            app_id = getattr(importlib.import_module(f"{tgt['package']}.config"),
                             "APP_ID", None)
        except ImportError:
            app_id = None
        app_id = app_id or "org.gnome.gitlab.somas.Apostrophe"
        self._apply_settings(Gio, GLib, app_id)
        self.app = appmod.Application(app_id)
        self.app.set_flags(self.app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
        self.probes = Probes(GLib, stall_ms=self.spec.get("stall_ms", 250),
                             hang_s=self.spec.get("hang_s", 20.0),
                             on_hang=self._write_partial)
        self.result["env"] = {
            "gsk_renderer": os.environ.get("GSK_RENDERER", "default"),
            "python": sys.version.split()[0],
            "gtk": f"{Gtk.get_major_version()}.{Gtk.get_minor_version()}."
                   f"{Gtk.get_micro_version()}",
            "module": appmod.__file__,
            "pid": os.getpid(),
        }

    def _apply_settings(self, Gio, GLib, schema_id):
        """spec["settings"]: {key: value} set before the application exists
        (GSettings uses the in-memory backend: only this process sees it)."""
        values = self.spec.get("settings") or {}
        if not values:
            return
        settings = Gio.Settings.new(schema_id)
        for key, value in values.items():
            vtype = settings.get_value(key).get_type_string()
            settings.set_value(key, GLib.Variant(vtype, value))
        Gio.Settings.sync()

    def run(self):
        self.boot()
        self.probes.start()
        self._frame_hooked = False
        self.app.connect("window-added", self._on_window_added)
        self.GLib.timeout_add(50, self._wait_window)
        argv = [self.spec["target"]["package"]]
        if self.spec.get("doc"):
            argv.append(self.spec["doc"])
        rc = self.app.run(argv)
        self.result["exit"] = self._exit_info(rc)
        self._write()
        return rc

    def _wait_window(self):
        win = self.app.get_active_window()
        expected = self.spec.get("doc_info", {}).get("chars", 0)
        if win is None or not hasattr(win, "textview") or (
                expected and win.textview.get_buffer().get_char_count() == 0):
            if perf() - self._t_start > self.spec.get("startup_timeout", 60):
                self.window = win
                self._finish(ok=False, error="editor window/document did not appear")
                return False
            return True
        self.window = win
        self.result["phases"]["startup_ms"] = round((perf() - self._t_start) * 1000)
        self.result["phases"]["process_to_window_ms"] = round(
            (time.clock_gettime(time.CLOCK_BOOTTIME) - _process_start()) * 1000)
        _EARLY.window_ms = self.result["phases"]["process_to_window_ms"]
        self.result["phases"]["main_blocked_before_window"] = _EARLY.before_window()
        if not self._frame_hooked:
            self._connect_first_frame(win)
        self.probes.set_phase("settle")
        self._settle_t0, self._settle_c0 = perf(), tcpu()
        self.GLib.timeout_add(int(self.spec.get("settle_s", 3.0) * 1000),
                              self._start_scenario)
        return False

    def _on_window_added(self, _app, win):
        """Hook the first frame of the first window as soon as it is
        realized (polling for the window could miss it)."""
        if self._frame_hooked:
            return
        self._frame_hooked = True
        if win.get_realized():
            self._connect_first_frame(win)
        else:
            hid = []

            def realized(w):
                w.disconnect(hid[0])
                self._connect_first_frame(w)
            hid.append(win.connect("realize", realized))

    def _connect_first_frame(self, win):
        clock = win.get_frame_clock()
        if clock is None:
            return
        self._frame_hooked = True
        ph = self.result["phases"]

        def painted(clk):
            clk.disconnect(hid)
            if "process_to_first_frame_ms" in ph:
                return
            ph["process_to_first_frame_ms"] = round(
                (time.clock_gettime(time.CLOCK_BOOTTIME) - _process_start()) * 1000)
            # on the probes' clock, to split the heartbeat gaps
            ph["first_frame_t_s"] = round(perf() - self.probes.t0, 4)
            self.result["gpus"]["first_frame"] = procfs.gpu_runtime_states()
            _EARLY.stop()
            ph["main_blocked_startup"] = list(_EARLY.blocked)
        hid = clock.connect("after-paint", painted)

    def _start_scenario(self):
        el = perf() - self._settle_t0
        self.result["phases"]["settle_ms"] = round(el * 1000)
        self.result["phases"]["settle_main_cpu_pct"] = round(
            100 * (tcpu() - self._settle_c0) / el, 1)
        self.result["doc"]["chars_loaded"] = self.window.textview.get_buffer().get_char_count()
        try:
            fn = _load_scenario(self.spec["scenario"])
            self.session = Session(self)
            self._scen_t0 = perf() - self.probes.t0
            import inspect
            if len(inspect.signature(fn).parameters) == 2:
                # tests/save style: steps(app, out) with out(**event)
                gen = fn(self.app, self.session.emit)
            else:
                gen = fn(self.session)
            self._gen = gen if hasattr(gen, "__next__") else iter(())
        except Exception:  # noqa: BLE001
            self._finish(ok=False, error=traceback.format_exc())
            return False
        self.probes.set_phase("scenario")
        if self.spec.get("profile"):
            import cProfile
            self._profiler = cProfile.Profile()
            self._profiler.enable()
        self._step()
        return False

    def _advance(self, throw=None):
        """Advance the scenario; returns the yielded item or None if done."""
        try:
            return self._gen.throw(throw) if throw else next(self._gen)
        except StopIteration:
            self._finish(ok=True)
        except Exception:  # noqa: BLE001
            self._finish(ok=False, error=traceback.format_exc())
        return None

    def _step(self, throw=None):
        GLib = self.GLib
        item = self._advance(throw)
        if self._done:
            return False
        if isinstance(item, Until):
            t_end = perf() + item.timeout

            def poll():
                try:
                    ok = item.pred()
                except Exception as e:  # noqa: BLE001
                    self._step(throw=e)
                    return False
                if ok:
                    self._step()
                elif perf() > t_end and item.soft:
                    self._step()
                elif perf() > t_end:
                    self._step(throw=ScenarioTimeout(
                        f"condition not met within {item.timeout}s"))
                else:
                    return True
                return False
            GLib.timeout_add(max(1, int(item.poll * 1000)), poll)
            return False
        if item is PARK:
            self.result["parked"] = True
            self._finish(ok=True, park=True)
            return False
        delay = float(item)
        if delay <= 0:
            GLib.idle_add(self._step, priority=GLib.PRIORITY_DEFAULT)
        else:
            GLib.timeout_add(max(1, int(round(delay * 1000))), self._step)
        return False

    # -- results -----------------------------------------------------------------
    def _profile_report(self):
        prof = getattr(self, "_profiler", None)
        if prof is None:
            return None
        prof.disable()
        import io
        import pstats
        out = io.StringIO()
        pstats.Stats(prof, stream=out).sort_stats("tottime").print_stats(25)
        st = io.StringIO()
        pstats.Stats(prof, stream=st).sort_stats("cumulative").print_stats(25)
        return {"by_tottime": out.getvalue(), "by_cumulative": st.getvalue()}

    def _collect(self):
        p = self.probes
        prof = self._profile_report()
        if prof:
            self.result["profile"] = prof
        p.finish_open_stall()
        res = self.result
        s = self.session
        if s is not None:
            actions = {}
            for label, recs in s.records.items():
                for r in recs:
                    r.pop("_c0", None)
                a = actions[label] = {
                    "count": len(recs),
                    "sync_ms": summarize([r["sync_ms"] for r in recs]),
                    "cpu_ms": summarize([r["cpu_ms"] for r in recs if r["cpu_ms"] is not None]),
                    "settle_ms": summarize([r["settle_ms"] for r in recs
                                            if r["settle_ms"] is not None]),
                }
                for key in ("late_ms", "done_ms"):
                    vals = [r[key] for r in recs if key in r]
                    if vals:
                        a[key] = summarize(vals)
                if self.spec.get("raw"):
                    a["raw"] = recs
            res["actions"] = actions
            res["custom"] = s.custom
        scen_t0 = getattr(self, "_scen_t0", None)
        res["heartbeat"] = p.heartbeat_summary()
        if scen_t0 is not None:
            res["heartbeat_scenario"] = p.heartbeat_summary(since_s=scen_t0)
            res["phases"]["scenario_s"] = round(perf() - p.t0 - scen_t0, 2)
            res["phases"]["scenario_t0_s"] = round(scen_t0, 3)
        ff = res["phases"].get("first_frame_t_s")
        if ff is not None:
            res["heartbeat_before_first_frame"] = p.heartbeat_summary(until_s=ff + 0.005)
            res["heartbeat_after_first_frame"] = p.heartbeat_summary(since_s=ff + 0.005)
        else:
            res["phases"].setdefault("main_blocked_startup", list(_EARLY.blocked))
        res["gpus"]["end"] = procfs.gpu_runtime_states()
        res["stalls"] = list(p.stalls)
        res["app_stalls"] = self._app_stalls()
        try:
            from enye import gc_policy
            res["gc_pauses"] = gc_policy.pause_stats()
        except Exception as e:  # pylint: disable=broad-except
            res["gc_pauses"] = {"error": repr(e)}
        res["samples"] = p.samples + [p.resource_sample()]
        res["gaps_top"] = sorted(p.gaps, key=lambda g: -g[1])[:20]
        res["threads_at_end"] = sorted(procfs.thread_names(os.getpid()).values())
        res["children_at_end"] = [
            {"pid": c["pid"], "comm": c["comm"], "starttime": c["starttime"],
             "cmd": procfs.cmdline(c["pid"])[:200]}
            for c in procfs.descendants(os.getpid())]

    def _app_stalls(self):
        """Events of the editor's own stall recorder (Enye's enye.watchdog),
        if this target has one."""
        try:
            wd = sys.modules.get(f"{self.spec['target']['package']}.watchdog")
            rec = wd.get_recorder() if wd and hasattr(wd, "get_recorder") else None
            if rec is None:
                return []
            return json.loads(json.dumps(list(rec.events), default=str))
        except Exception:  # noqa: BLE001
            return [{"error": traceback.format_exc()}]

    def _write(self):
        tmp = self.out.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.result, indent=1, default=str))
        os.replace(tmp, self.out)

    def _write_partial(self):
        self.result["ok"] = False
        self.result["error"] = self.result.get("error") or "hang: main loop blocked"
        self.result["hang"] = True
        self._collect()
        self._write()

    def _finish(self, ok, error=None, park=False):
        if self._done:
            return
        self._done = True
        self.result["ok"] = ok and error is None
        self.result["error"] = error
        if self.session is not None and not park:
            try:
                if error:
                    self.session.emit(event="error", error=error.strip().splitlines()[-1],
                                      trace=error)
                else:
                    self.session.emit(event="done")
            except OSError:
                pass
        if error:
            sys.stderr.write(f"scenario error:\n{error}\n")
        self._collect()
        self._write()
        mode = "stay" if park else self.spec.get("quit", "normal")
        if mode == "stay":
            sys.stderr.write("agent: results written, staying alive (quit=stay)\n")
            sys.stderr.flush()
            return
        self.probes.set_phase("quit")
        if self.window is not None:
            try:
                _mark_unmodified(self.window)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        # Other windows the scenario opened (e.g. "open both" in recovery)
        # close without the "save changes?" dialog too; their state (and
        # recovery copies) is left as the scenario left it.
        for win in self.app.get_windows():
            if win is not self.window and hasattr(win, "close_anyway"):
                win.close_anyway = True
        self._quit_t0 = perf()
        if mode == "normal" and self.app.lookup_action("quit"):
            self.app.activate_action("quit", None)
            # If something (a dialog) blocks the quit, force it later.
            self.GLib.timeout_add(10000, self._force_quit)
        else:
            self.app.quit()

    def _force_quit(self):
        self.result["quit_blocked"] = True
        self.app.quit()
        return False

    def _exit_info(self, rc):
        self.probes.stop()
        info = {"rc": rc}
        if hasattr(self, "_quit_t0"):
            info["quit_ms"] = round((perf() - self._quit_t0) * 1000)
        info["python_threads"] = sorted(
            f"{t.name}{' (daemon)' if t.daemon else ''}" for t in threading.enumerate()
            if t is not threading.main_thread() and t.name != "enye-test-watchdog")
        info["non_daemon_threads"] = sorted(
            t.name for t in threading.enumerate()
            if t is not threading.main_thread() and not t.daemon and t.is_alive())
        info["os_threads"] = sorted(procfs.thread_names(os.getpid()).values())
        info["children"] = [
            {"pid": c["pid"], "comm": c["comm"], "starttime": c["starttime"]}
            for c in procfs.descendants(os.getpid())]
        return info


def _process_start():
    """Process start on CLOCK_BOOTTIME (s)."""
    with open("/proc/self/stat") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return int(fields[19]) / os.sysconf("SC_CLK_TCK")


# Syscalls in which an idle main loop waits (x86-64: poll, select,
# epoll_wait, pselect6, ppoll, epoll_pwait): time in them is not blocking.
IDLE_SYSCALLS = {"7", "23", "232", "270", "271", "281"}


class _EarlyProbe:
    """From before Gtk is imported until the first frame is painted: every
    5 ms, note when the main thread is blocked in the kernel, with its
    wchans, syscall and Python stack, and for how long. Blocked means in
    uninterruptible sleep (state D, e.g. a runtime-suspended GPU waking up)
    or continuously inside the same system call other than the main loop's
    poll (opening a suspended GPU's render node shows up as one long
    openat() with wchans like msleep / rpm_resume). Intervals >= 20 ms are
    kept in ``blocked``."""

    # A thread waiting for a GPU to resume may spin for a while (state R,
    # /proc/.../syscall says "running") inside the same open(): samples of
    # the same call less than MERGE_S apart are one interval.
    MERGE_S = 0.03
    MIN_MS = 20

    def __init__(self):
        self.tid = threading.get_native_id()
        self.ident = threading.get_ident()
        self.blocked = []
        self.window_ms = None
        self._stop = threading.Event()
        self._t = None

    def start(self):
        self._t = threading.Thread(target=self._run, name="enye-test-early", daemon=True)
        self._t.start()

    def stop(self):
        self._stop.set()
        if self._t is not None and self._t is not threading.current_thread():
            self._t.join(1)

    def before_window(self):
        """Intervals in state D that started before the window existed."""
        return [b for b in self.blocked if "D" in b["states"]
                and (self.window_ms is None or b["start_ms"] < self.window_ms)]

    @staticmethod
    def _read(path):
        try:
            with open(path) as f:
                return f.read().strip()
        except OSError:
            return ""

    def _run(self):
        t_start = _process_start()
        base = f"/proc/self/task/{self.tid}/"
        cur = None
        last_seen = 0.0

        def close():
            if cur is not None and cur["duration_ms"] >= self.MIN_MS:
                cur.pop("_key", None)
                self.blocked.append(cur)

        while not self._stop.wait(0.005):
            stat = self._read(base + "stat")
            if not stat:
                return
            state = stat.rsplit(")", 1)[1].split()[0]
            sc = self._read(base + "syscall")
            number = sc.split(" ")[0]
            in_call = number.isdigit() and number not in IDLE_SYSCALLS
            key = sc if in_call else ("D" if state == "D" else None)
            t = time.clock_gettime(time.CLOCK_BOOTTIME)
            now_ms = round((t - t_start) * 1000, 1)
            if cur is not None:
                same = key is not None and key == cur["_key"]
                spinning = key is None and sc == "running" and t - last_seen < self.MERGE_S
                if same or spinning:
                    if same:
                        last_seen = t
                        cur["duration_ms"] = round(now_ms - cur["start_ms"], 1)
                        if state not in cur["states"]:
                            cur["states"] += state
                        w = self._read(base + "wchan")
                        if w and w != "0" and w not in cur["wchan"]:
                            cur["wchan"].append(w)
                    continue
                close()
                cur = None
            if key is not None:
                frame = sys._current_frames().get(self.ident)
                stack = traceback.format_stack(frame)[-8:] if frame else []
                w = self._read(base + "wchan")
                last_seen = t
                cur = {"start_ms": now_ms, "duration_ms": 0.0, "states": state,
                       "wchan": [w] if w and w != "0" else [],
                       "syscall": SYSCALLS_X86_64.get(number, number),
                       "syscall_args": sc.split(" ")[1:2],
                       "stack": [line.rstrip() for line in stack],
                       "_key": key}
        close()


_EARLY = _EarlyProbe()
_GPUS_AT_START = {}


def main():
    global _GPUS_AT_START
    _GPUS_AT_START = procfs.gpu_runtime_states()
    _EARLY.start()
    spec_path = sys.argv[sys.argv.index("--spec") + 1]
    spec = json.loads(Path(spec_path).read_text())
    faulthandler.enable(file=sys.stderr, all_threads=True)
    faulthandler.register(DUMP_SIGNAL, file=sys.stderr, all_threads=True)
    agent = Agent(spec)
    try:
        rc = agent.run()
    except Exception:  # noqa: BLE001
        agent.result["error"] = traceback.format_exc()
        agent._write()
        raise
    sys.stderr.write("agent: main loop returned\n")
    sys.stderr.flush()
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()
