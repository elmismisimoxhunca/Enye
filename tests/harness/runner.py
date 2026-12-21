"""Parent side: start the editor in a child process and collect results.

The editor never runs inside the pytest process. Each run is a child
process in its own session (``setsid``), so a hard timeout can kill it and
everything it spawned -- and only that -- by PID.
"""

import inspect
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import procfs
from .environment import make_profile
from .stats import slope

AGENT = Path(__file__).resolve().parent / "agent.py"
DUMP_SIGNAL = signal.SIGRTMIN + 6      # same as agent.DUMP_SIGNAL


def scenario_ref(scenario):
    """Accept a callable, 'module:func' or '/path/file.py:func'."""
    if callable(scenario):
        path = inspect.getsourcefile(scenario)
        return f"{os.path.abspath(path)}:{scenario.__qualname__}"
    return str(scenario)


class RunResult:
    """Result of one run. ``data`` is the agent's JSON (see README)."""

    def __init__(self, data, *, returncode, timed_out, stderr, workdir,
                 elapsed_s, seen_processes):
        self.data = data or {}
        self.returncode = returncode
        self.timed_out = timed_out
        self.stderr = stderr
        self.workdir = workdir
        self.elapsed_s = elapsed_s
        self.seen_processes = seen_processes

    # convenience --------------------------------------------------------------
    @property
    def ok(self):
        return bool(self.data.get("ok")) and not self.timed_out

    @property
    def error(self):
        if self.timed_out:
            return "hard timeout: process killed"
        return self.data.get("error")

    @property
    def hang(self):
        return self.timed_out or bool(self.data.get("hang")) or self.returncode == 3

    @property
    def stalls(self):
        return self.data.get("stalls", [])

    @property
    def app_stalls(self):
        """Stalls recorded by Enye's own stall recorder (enye/watchdog.py),
        when the target has one; [] otherwise."""
        return self.data.get("app_stalls", [])

    @property
    def gc_pauses(self):
        """{generation: {count, total_ms, max_ms}} of the in-app collector
        (enye/gc_policy.py); keys are strings after the JSON round trip."""
        return self.data.get("gc_pauses", {})

    def gc_pause_problems(self, editing_ms=5.0, any_ms=100.0):
        """Collections longer than allowed (enye/gc_policy.py): any that
        started within 2 s of a text change must take under *editing_ms*;
        any collection at all, under *any_ms*."""
        out = []
        for gen, st in self.gc_pauses.items():
            if gen == "error":
                out.append(f"no gc stats: {st}")
                continue
            if st.get("editing_max_ms", 0) > editing_ms:
                out.append(f"generation {gen}: {st['editing_max_ms']} ms while editing "
                           f"> {editing_ms} ms ({st})")
            if st["max_ms"] > any_ms:
                out.append(f"generation {gen}: {st['max_ms']} ms > {any_ms} ms ({st})")
        return out

    def gc_pause_summary(self):
        """Worst pauses: overall, while editing, within 0.5 s of a keystroke."""
        g = {k: v for k, v in self.gc_pauses.items() if k != "error"}
        if not g:
            return "no gc stats"
        worst = lambda key: max(v.get(key, 0) for v in g.values())  # noqa: E731
        return (f"gc: {sum(v['count'] for v in g.values())} collections, longest "
                f"{worst('max_ms')} ms, while editing {worst('editing_max_ms')} ms, "
                f"within 0.5 s of a keystroke {worst('near_key_max_ms')} ms")

    @property
    def custom(self):
        return self.data.get("custom", {})

    def action(self, label):
        return self.data.get("actions", {}).get(label, {})

    def max_stall_ms(self, phase="scenario"):
        """Longest main-loop stall during *phase* ('scenario' by default:
        startup and the settle period are reported, not counted; pass
        phase=None for all phases)."""
        hb = (self.data.get("heartbeat") if phase is None else
              self.data.get("heartbeat_scenario")) or {}
        return max([s.get("duration_ms", 0) for s in self.stalls
                    if phase is None or s.get("phase") == phase]
                   + [hb.get("max_gap_ms", 0)]
                   + [float(s.get("duration_ms") or s.get("ms") or 0)
                      for s in self.app_stalls if isinstance(s, dict)])

    def scenario_samples(self):
        t0 = self.data.get("phases", {}).get("scenario_t0_s", 0)
        return [s for s in self.data.get("samples", []) if s and s.get("t", 0) >= t0]

    def trend(self):
        """CPU per minute (main process + children) and RSS slope over the
        scenario, from the 1 s samples."""
        ss = self.scenario_samples()
        if len(ss) < 3:
            return {}
        t = [s["t"] for s in ss]
        cpu = [s["cpu_self_s"] + s["cpu_children_s"] for s in ss]
        rss = [(s["rss_self_kb"] + s["rss_children_kb"]) / 1024 for s in ss]
        minutes = (t[-1] - t[0]) / 60 or 1
        # CPU % per minute-sized window, first vs last
        def window(i0, i1):
            dt = t[i1] - t[i0]
            return 100 * (cpu[i1] - cpu[i0]) / dt if dt > 0 else 0
        n = len(ss)
        q = max(1, n // 4)
        return {
            "minutes": round(minutes, 2),
            "cpu_pct_mean": round(100 * (cpu[-1] - cpu[0]) / (t[-1] - t[0]), 1),
            "cpu_pct_first_quarter": round(window(0, q), 1),
            "cpu_pct_last_quarter": round(window(n - 1 - q, n - 1), 1),
            "rss_mb_start": round(rss[0], 1),
            "rss_mb_end": round(rss[-1], 1),
            "rss_mb_max": round(max(rss), 1),
            "rss_mb_per_min": round(slope(t, rss) * 60, 2),
            # after warm-up (font/glyph caches, first preview...): leak signal
            "rss_mb_per_min_second_half": round(slope(t[n // 2:], rss[n // 2:]) * 60, 2),
            **self._process_trend(t, ss),
        }

    @staticmethod
    def _process_trend(t, ss, warmup_s=60.0):
        """The main process and the preview's helper processes apart: the
        editor's own memory should flatten after warm-up; the web
        processes go up and down (WebKit frees only under memory pressure,
        Enye's own MemoryPressureSettings) and must stay bounded."""
        me = [s["rss_self_kb"] / 1024 for s in ss]
        kids = [s["rss_children_kb"] / 1024 for s in ss]
        n = len(ss)
        third = 2 * n // 3
        after = [i for i in range(n) if t[i] - t[0] >= warmup_s] or list(range(n))
        w = after[0]

        def med(vals):
            vals = sorted(vals)
            return vals[len(vals) // 2]
        # 3-minute windows (or 1/4 of the run if shorter): slopes, MB/min.
        span = max(180.0, (t[-1] - t[0]) / 4)
        windows, i0 = [], w
        while i0 < n - 1:
            i1 = max(j for j in range(i0, n) if t[j] - t[i0] <= span)
            if i1 - i0 >= 3:
                windows.append(round(slope(t[i0:i1 + 1], me[i0:i1 + 1]) * 60, 2))
            i0 = i1 + 1 if i1 > i0 else n
        k = max(1, min(20, n // 20))
        half = n // 2
        return {
            "main_mb_after_warmup": round(me[w], 1),
            "main_mb_end": round(me[-1], 1),
            # medians of ~20 samples at each end: robust to single steps
            "main_mb_growth_after_warmup": round(med(me[-k:]) - med(me[w:w + k]), 1),
            "main_mb_per_min_last_third": round(slope(t[third:], me[third:]) * 60, 2),
            "main_mb_per_min_windows": windows,
            "children_mb_max_first_half": round(max(kids[:half] or [0]), 1),
            "children_mb_max_second_half": round(max(kids[half:] or [0]), 1),
        }

    def describe(self, label=None):
        """A short human-readable summary (for assertion messages)."""
        from .report import describe_run
        return describe_run(self, label)

    def stack_evidence(self, limit=2):
        """The most frequent main-thread stacks seen during the longest stalls."""
        out = []
        for st in sorted(self.stalls, key=lambda s: -s.get("duration_ms", 0))[:limit]:
            out.append(f"--- stall {st.get('duration_ms')} ms during "
                       f"{st.get('phase')}/{st.get('label')} (t={st.get('start_s')}s)")
            for k, v in sorted(st.get("wchan", {}).items()):
                out.append(f"    wchan {k}: {v}")
            if st.get("samples"):
                top = st["samples"][0]
                out.append(f"    main thread ({top['count']} samples):")
                out.extend("    " + line for line in top["stack"].rstrip().splitlines()[-12:])
        return "\n".join(out)

    def __repr__(self):
        return f"<RunResult ok={self.ok} rc={self.returncode} timed_out={self.timed_out}>"


class Running:
    """A started editor process (see ``Editor.start``)."""

    def __init__(self, proc, spec, workdir, stderr_path, t0):
        self.proc = proc
        self.pid = proc.pid
        self.spec = spec
        self.workdir = workdir
        self.stderr_path = stderr_path
        self.out = Path(spec["out"])
        self.t0 = t0
        self.seen = {}          # pid -> stat dict (descendants ever seen)
        self._stop = threading.Event()
        self._tracker = threading.Thread(target=self._track, daemon=True)
        self._tracker.start()

    def _track(self):
        while not self._stop.wait(0.5):
            try:
                snap = procfs.snapshot()
            except OSError:
                continue
            for st in procfs.descendants(self.pid, snap) + procfs.session_members(self.pid, snap):
                if st["pid"] != self.pid:
                    self.seen.setdefault(st["pid"], st)
            if self.proc.poll() is not None:
                return

    @property
    def events_path(self):
        return Path(self.spec["events"])

    def events(self):
        """Events emitted so far by the scenario with ``s.emit(...)``."""
        try:
            lines = self.events_path.read_text().splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass        # partially written last line
        return out

    def read_until(self, predicate, timeout=30):
        """Wait for an event matching *predicate*; raise AssertionError on
        timeout, on a scenario error or if the editor exits first."""
        end = time.monotonic() + timeout
        seen = 0
        while time.monotonic() < end:
            evs = self.events()
            for ev in evs[seen:]:
                if predicate(ev):
                    return ev
            seen = len(evs)
            if self.out.exists():
                data = json.loads(self.out.read_text())
                if data.get("error"):
                    raise AssertionError("scenario error:\n" + data["error"])
            if self.proc.poll() is not None:
                evs = self.events()
                for ev in evs[seen:]:
                    if predicate(ev):
                        return ev
                break
            time.sleep(0.05)
        raise AssertionError(f"event not seen within {timeout}s; events: {self.events()}\n"
                             f"stderr tail:\n{self.stderr()[-2000:]}")

    def result_ready(self):
        return self.out.exists()

    def wait_result(self, timeout):
        """Wait for the agent's result file (scenario finished)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.out.exists() or self.proc.poll() is not None:
                return self.out.exists()
            time.sleep(0.05)
        return False

    def wait_exit(self, timeout):
        try:
            return self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def send(self, sig):
        if self.proc.poll() is None:
            os.kill(self.pid, sig)

    def survivors(self):
        """Descendants seen during the run that are still alive (orphans)."""
        snap = procfs.snapshot()
        out = []
        for pid, st in self.seen.items():
            cur = snap.get(pid)
            if cur and cur["starttime"] == st["starttime"] and cur["state"] != "Z":
                out.append({"pid": pid, "comm": cur["comm"], "ppid": cur["ppid"],
                            "cmd": procfs.cmdline(pid)[:200]})
        for pid in procfs.tagged(getattr(self, "tag", None)):
            st = snap.get(pid)
            if st and pid != self.pid and st["state"] != "Z" and \
                    pid not in {o["pid"] for o in out}:
                out.append({"pid": pid, "comm": st["comm"], "ppid": st["ppid"],
                            "cmd": procfs.cmdline(pid)[:200]})
        for st in procfs.session_members(self.pid, snap):
            if st["pid"] not in self.seen and st["pid"] != self.pid and st["state"] != "Z" \
                    and st["pid"] not in {o["pid"] for o in out}:
                out.append({"pid": st["pid"], "comm": st["comm"], "ppid": st["ppid"],
                            "cmd": procfs.cmdline(st["pid"])[:200]})
        return out

    def kill_all(self):
        """Kill the editor and everything it spawned that is still alive
        (by PID, only processes started by this run)."""
        victims = set()
        if self.proc.poll() is None:
            victims.add(self.pid)
        for s in self.survivors():
            victims.add(s["pid"])
        for pid in victims:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            pass
        # SIGKILL is asynchronous: wait until the victims are really gone.
        starts = {pid: st["starttime"] for pid, st in self.seen.items()}
        end = time.monotonic() + 10
        while time.monotonic() < end and any(
                procfs.alive(pid, starts[pid]) for pid in victims if pid in starts):
            time.sleep(0.05)
        self._stop.set()

    def stderr(self):
        try:
            return Path(self.stderr_path).read_text(errors="replace")
        except OSError:
            return ""

    def finish(self, timed_out=False):
        self._stop.set()
        self._keep_cores()
        data = None
        if self.out.exists():
            try:
                data = json.loads(self.out.read_text())
            except json.JSONDecodeError:
                data = None
        return RunResult(data, returncode=self.proc.poll(), timed_out=timed_out,
                         stderr=self.stderr(), workdir=self.workdir,
                         elapsed_s=time.monotonic() - self.t0,
                         seen_processes=list(self.seen.values()))


    def _keep_cores(self):
        """A core dump left in the run directory (the editor's cwd) is moved
        to $ENYE_CORE_DIR (set by scripts/run-tests), which outlives the
        temporary run directories."""
        dest = os.environ.get("ENYE_CORE_DIR")
        if not dest:
            return
        for core in Path(self.workdir).glob("core*"):
            if core.is_file():
                Path(dest).mkdir(parents=True, exist_ok=True)
                shutil.move(str(core), Path(dest) / f"{Path(self.workdir).name}-{core.name}")


class Editor:
    """Factory for editor runs inside a ``Sandbox``.

    ``editor.run(scenario, doc=...)`` returns a ``RunResult``.
    """

    def __init__(self, sandbox, target, workroot=None, python=None, keep=False):
        self.sandbox = sandbox
        self.target = target
        self.workroot = Path(workroot or tempfile.mkdtemp(prefix="enye-runs-"))
        self.workroot.mkdir(parents=True, exist_ok=True)
        self.python = python or sys.executable
        self.keep = keep
        self._n = 0
        self.running = []

    def _prepare(self, scenario, doc, params, settle_s, quit, stall_ms, hang_s,
                 copy_doc, doc_label, raw, startup_timeout, profile=False,
                 settings=None):
        """Create the run directory and spec."""
        self._n += 1
        workdir = self.workroot / f"run{self._n:03d}"
        workdir.mkdir(parents=True, exist_ok=True)
        doc_info = {}
        doc_path = None
        if doc is not None:
            src = Path(doc)
            doc_path = workdir / src.name if copy_doc else src
            if copy_doc:
                shutil.copyfile(src, doc_path)
            data = doc_path.read_bytes()
            doc_info = {"label": doc_label or src.name, "bytes": len(data),
                        "chars": len(data.decode("utf-8", errors="replace")),
                        "lines": data.count(b"\n") + 1}
        spec = {
            "target": self.target.__dict__ if hasattr(self.target, "__dict__") else self.target,
            "scenario": scenario_ref(scenario),
            "doc": str(doc_path) if doc_path else None,
            "doc_info": doc_info,
            "params": params or {},
            "settings": settings or {},
            "settle_s": settle_s,
            "quit": quit,
            "stall_ms": stall_ms,
            "hang_s": hang_s,
            "raw": raw,
            "profile": profile,
            "out": str(workdir / "result.json"),
            "events": str(workdir / "events.jsonl"),
            "workdir": str(workdir),
            "startup_timeout": startup_timeout,
        }
        (workdir / "spec.json").write_text(json.dumps(spec, indent=1))
        return workdir, spec

    def start(self, scenario, doc=None, *, params=None, settle_s=3.0, quit="normal",
              stall_ms=250, hang_s=20.0, copy_doc=True, doc_label=None, raw=False,
              env=None, startup_timeout=60, profile=False, home=None,
              settings=None):
        """Start a run and return a ``Running`` handle (for tests that need
        to signal the process, e.g. hygiene tests). Most tests want ``run``.

        *env*: extra environment variables; a value of None removes the
        variable (e.g. ``{"GSK_RENDERER": None}`` for GTK's default).
        *settings*: ``{key: value}`` of the editor's GSettings schema, set
        (in memory) before the application is created."""
        workdir, spec = self._prepare(scenario, doc, params, settle_s, quit,
                                      stall_ms, hang_s, copy_doc, doc_label, raw,
                                      startup_timeout, profile, settings)
        # Every run gets its own HOME/XDG dirs unless the test passes a
        # shared one (home=editor.new_home()) to simulate restarts.
        home = Path(home) if home is not None else make_profile(workdir / "home")
        full_env = self.sandbox.env_for(self.target, home)
        # Tag inherited by everything the editor spawns, so processes that
        # escape the process tree (double fork, sandboxes) are still found.
        tag = uuid.uuid4().hex
        full_env["ENYE_TEST_TAG"] = tag
        # Enye's own stall recorder (enye/watchdog.py) logs here.
        full_env["ENYE_STALL_LOG"] = str(workdir / "stalls.log")
        for key, value in (env or {}).items():
            if value is None:
                full_env.pop(key, None)
            else:
                full_env[key] = str(value)
        stderr_path = workdir / "stderr.txt"
        with open(stderr_path, "wb") as err:
            proc = subprocess.Popen(
                [self.python, "-X", "faulthandler", str(AGENT), "--spec",
                 str(workdir / "spec.json")],
                cwd=workdir, env=full_env, stdin=subprocess.DEVNULL,
                stdout=err, stderr=err, start_new_session=True,
                preexec_fn=procfs.die_with_parent)
        running = Running(proc, spec, workdir, stderr_path, time.monotonic())
        running.home = home
        running.tag = tag
        self.running.append(running)
        return running

    def run(self, scenario, doc=None, *, timeout=300, exit_timeout=20, **kw):
        """Run *scenario* on a copy of *doc* and wait for the result.

        A hard *timeout* (seconds) bounds the whole run: on expiry the child
        dumps its stacks (DUMP_SIGNAL -> faulthandler) and is killed with all
        its descendants.
        """
        r = self.start(scenario, doc, **kw)
        got = r.wait_result(timeout)
        timed_out = False
        if not got:
            timed_out = r.proc.poll() is None
            if timed_out:
                r.send(DUMP_SIGNAL)       # stacks into stderr.txt
                time.sleep(1.0)
        elif kw.get("quit", "normal") != "stay":
            if r.wait_exit(exit_timeout) is None:
                r.send(DUMP_SIGNAL)
                time.sleep(1.0)
        result = r.finish(timed_out=timed_out)
        if result.returncode is None and not timed_out and kw.get("quit", "normal") != "stay":
            result.returncode = r.proc.poll()
        if kw.get("quit", "normal") != "stay" or timed_out:
            result.survivors = r.survivors()
            r.kill_all()
        else:
            result.survivors = []
            result.running = r
        result.exit_timeout = (result.returncode is None and not timed_out
                               and kw.get("quit", "normal") != "stay")
        return result

    def new_home(self):
        """A fresh HOME/XDG profile to share between several runs (e.g. kill
        the editor, start it again and check what it recovers)."""
        self._n_homes = getattr(self, "_n_homes", 0) + 1
        return make_profile(self.workroot / f"home{self._n_homes:03d}")

    def close(self):
        for r in self.running:
            r.kill_all()
        if not self.keep:
            shutil.rmtree(self.workroot, ignore_errors=True)
