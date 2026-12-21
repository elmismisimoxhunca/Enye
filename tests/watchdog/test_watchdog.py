"""Stall recorder and thread/subprocess hygiene tests.

Run:  scripts/run-tests stress   (or: pytest tests/watchdog)
The unit tests run in-process (``python3 -m unittest`` still runs them).
The application tests (TestInApp) run scenarios from scenarios_watchdog.py
inside the real editor through the shared harness (tests/harness): its own
process on the private Xvfb + D-Bus of the test session, temporary HOME/XDG
dirs and in-memory settings; nothing touches the desktop.
Set ENYE_SKIP_APP_TESTS=1 to skip them.
"""

import json
import os
import resource
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

try:
    import pytest
except ImportError:  # plain `python3 -m unittest` still works
    pytest = None

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, SRC)

from gi.repository import GLib  # noqa: E402

from enye import child_processes, watchdog  # noqa: E402

APP_TESTS = os.environ.get("ENYE_SKIP_APP_TESTS") != "1"


def run_loop(seconds, during=None):
    loop = GLib.MainLoop()
    if during:
        for delay_ms, fn in during:
            GLib.timeout_add(delay_ms, lambda fn=fn: (fn(), False)[1])
    GLib.timeout_add(int(seconds * 1000), loop.quit)
    loop.run()


def induced_stall_marker(seconds):
    time.sleep(seconds)


def stalls(events, min_ms=250):
    return [e for e in events if e["event"] in ("stall-end", "stall")
            and e["duration_ms"] > min_ms]


def describe(events):
    out = []
    for e in events:
        out.append("%s %s %s" % (e["event"], e.get("duration_ms", e.get("elapsed_ms")),
                                 e.get("native", "")))
        out.extend("    " + line.replace("\n", " | ") for line in e.get("stack", [])[-6:])
    return "\n".join(out)


class TestStallRecorderUnit(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.log = os.path.join(self.tmp, "stalls.log")
        self.rec = watchdog.StallRecorder(log_path=self.log)
        self.rec.start()

    def tearDown(self):
        self.rec.stop()

    def test_induced_500ms_stall_recorded_with_stack(self):
        run_loop(1.5, during=[(300, lambda: induced_stall_marker(0.5))])
        events = list(self.rec.events)
        starts = [e for e in events if e["event"] == "stall-start"]
        ends = [e for e in events if e["event"] == "stall-end"]
        self.assertEqual(len(starts), 1, describe(events))
        self.assertEqual(len(ends), 1, describe(events))
        self.assertTrue(any("induced_stall_marker" in line for line in starts[0]["stack"]),
                        describe(events))
        self.assertEqual(starts[0]["native"].get("wchan"), "hrtimer_nanosleep")
        self.assertGreaterEqual(ends[0]["duration_ms"], 450)
        self.assertLess(ends[0]["duration_ms"], 800)
        # Same events in the log file, one JSON object per line.
        with open(self.log) as f:
            logged = [json.loads(line) for line in f]
        self.assertEqual([e["event"] for e in logged], ["stall-start", "stall-end"])

    def test_short_blocks_are_not_stalls(self):
        run_loop(1.5, during=[(200, lambda: time.sleep(0.15)),
                              (700, lambda: time.sleep(0.2))])
        self.assertEqual(list(self.rec.events), [])
        self.assertFalse(os.path.exists(self.log))

    def test_long_stall_is_resampled_and_capped(self):
        run_loop(4, during=[(200, lambda: induced_stall_marker(2.6))])
        kinds = [e["event"] for e in self.rec.events]
        self.assertEqual(kinds, ["stall-start", "stall-sample", "stall-sample", "stall-end"])

    def test_rate_limit_and_rotation(self):
        self.rec.stop()
        old = watchdog.MAX_LOG_BYTES
        watchdog.MAX_LOG_BYTES = 2000
        try:
            for i in range(30):
                self.rec._stall_id = i
                self.rec._record({"event": "stall-start", "id": i, "stack": ["x" * 100]})
                self.rec._record({"event": "stall-end", "id": i, "duration_ms": 300})
        finally:
            watchdog.MAX_LOG_BYTES = old
        self.assertLessEqual(os.path.getsize(self.log), 2000)
        self.assertTrue(os.path.exists(self.log + ".1"))
        lines = []
        for path in (self.log + ".1", self.log):
            with open(path) as f:
                lines += [json.loads(line) for line in f]
        starts = [e for e in lines if e["event"] == "stall-start"]
        self.assertLessEqual(len(starts), watchdog.RATE_LIMIT)
        # The in-memory API still has everything.
        self.assertEqual(len(self.rec.events), 60)


class TestOverhead(unittest.TestCase):

    def cpu_fraction(self, with_recorder, seconds=5):
        rec = watchdog.StallRecorder(log_path=os.devnull) if with_recorder else None
        if rec:
            rec.start()
        u0 = resource.getrusage(resource.RUSAGE_SELF)
        t0 = time.monotonic()
        run_loop(seconds)
        u1 = resource.getrusage(resource.RUSAGE_SELF)
        elapsed = time.monotonic() - t0
        if rec:
            rec.stop()
        cpu = (u1.ru_utime + u1.ru_stime) - (u0.ru_utime + u0.ru_stime)
        return cpu / elapsed

    def test_idle_overhead_is_negligible(self):
        base = self.cpu_fraction(False)
        on = self.cpu_fraction(True)
        print("\nidle CPU: without recorder %.3f%%, with recorder %.3f%%"
              % (base * 100, on * 100))
        # 20 wake-ups/s on each side; must stay well under 1% of one core.
        self.assertLess(on - base, 0.01)

    def test_beat_cost(self):
        rec = watchdog.StallRecorder(log_path=os.devnull)
        n = 100000
        t0 = time.perf_counter()
        for _ in range(n):
            rec._beat()
        per_beat = (time.perf_counter() - t0) / n
        print("\nheartbeat callback: %.2f us" % (per_beat * 1e6))
        self.assertLess(per_beat, 50e-6)


class TestChildProcesses(unittest.TestCase):

    def in_thread(self, fn, *args):
        box = {}

        def target():
            try:
                box["value"] = fn(*args)
            except BaseException as e:  # pylint: disable=broad-except
                box["error"] = e
        t = threading.Thread(target=target)
        t.start()
        t.join(60)
        return box

    def test_refuses_main_thread(self):
        with self.assertRaises(RuntimeError):
            child_processes.run(["true"])

    def test_cancel_kills_child(self):
        token = child_processes.CancelToken()
        threading.Timer(0.3, token.cancel).start()
        t0 = time.monotonic()
        box = self.in_thread(child_processes.run, ["sleep", "30"], None, None, token)
        self.assertIsInstance(box.get("error"), child_processes.Cancelled)
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(child_processes.live_children(), [])

    def test_timeout_kills_child(self):
        box = self.in_thread(child_processes.run, ["sleep", "30"], None, 0.5)
        self.assertIsInstance(box.get("error"), child_processes.ChildError)
        self.assertEqual(child_processes.live_children(), [])

    def test_missing_program(self):
        box = self.in_thread(child_processes.run, ["enye-no-such-program"])
        self.assertIsInstance(box.get("error"), FileNotFoundError)

    def test_pandoc_math_method_on_any_pandoc(self):
        # --math-method is unknown to pandoc 3.1 (Debian 13); it is rewritten.
        box = self.in_thread(child_processes.pandoc, "$x^2$", "html5", "markdown",
                             ["--standalone", "--math-method=mathjax",
                              "--metadata=pagetitle:x"])
        self.assertNotIn("error", box, box.get("error"))
        self.assertIn("math inline", box["value"])
        self.assertIn("MathJax", box["value"])
        self.assertNotIn("polyfill", box["value"])     # Enye's own template

    def test_child_dies_with_parent_sigkill(self):
        # A helper process runs "sleep 300" through child_processes in a
        # worker thread; SIGKILL the helper, the sleep must die too.
        code = (
            "import sys, threading, time; sys.path.insert(0, %r)\n"
            "from enye import child_processes\n"
            "threading.Thread(target=child_processes.run, args=(['sleep', '300'],),"
            " daemon=True).start()\n"
            "while not child_processes.live_children(): time.sleep(0.05)\n"
            "print(child_processes.live_children()[0], flush=True)\n"
            "time.sleep(300)\n" % SRC)
        helper = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                  text=True)
        try:
            pid = int(helper.stdout.readline())
            # With setpriv, the pid is setpriv exec'd into sleep.
            self.assertTrue(os.path.exists("/proc/%d" % pid))
            helper.kill()
            helper.wait()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and _alive(pid):
                time.sleep(0.05)
            self.assertFalse(_alive(pid), "sleep survived its parent")
        finally:
            helper.kill()
            helper.wait()
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)


def _alive(pid):
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def make_markdown(size_bytes, seed=1):
    """A realistic markdown document of about ``size_bytes``: headings,
    paragraphs with emphasis and links, lists, code blocks, tables, math."""
    import random
    rnd = random.Random(seed)
    words = ("lorem ipsum dolor sit amet consectetur adipiscing elit sed do "
             "eiusmod tempor incididunt ut labore et dolore magna aliqua enim "
             "minim veniam quis nostrud exercitation ullamco laboris nisi").split()
    out = []
    size = 0
    n = 0
    while size < size_bytes:
        n += 1
        parts = ["## Section %d\n\n" % n]
        for _ in range(3):
            sentence = " ".join(rnd.choice(words) for _ in range(60))
            parts.append(sentence.replace("dolor", "**dolor**")
                         .replace("magna", "*magna*")
                         .replace("veniam", "[veniam](https://example.org/%d)" % n)
                         + "\n\n")
        parts.append("".join("- item %d %s\n" % (i, rnd.choice(words)) for i in range(5)))
        parts.append("\n```python\ndef f%d(x):\n    return x * %d\n```\n\n" % (n, n))
        parts.append("| a | b | c |\n|---|---|---|\n| %d | %s | $x^%d$ |\n\n"
                     % (n, rnd.choice(words), n % 9))
        chunk = "".join(parts)
        out.append(chunk)
        size += len(chunk.encode())
    return "# Big document\n\n" + "".join(out)


if pytest is not None:

    def _scen(name):
        """'tests/watchdog/scenarios_watchdog.py:<name>' (loaded in the editor)."""
        return os.path.join(HERE, "scenarios_watchdog.py") + ":" + name

    class Docs:
        BIG = 1_000_000

        def __init__(self, root):
            self.tmp = str(root)
            self.big = os.path.join(self.tmp, "big.md")
            self.big_text = make_markdown(self.BIG)
            with open(self.big, "w") as f:
                f.write(self.big_text)
            self.small = os.path.join(self.tmp, "small.md")
            with open(self.small, "w") as f:
                f.write(make_markdown(20_000))
            self.min_big = len(self.big_text) - 10

    @pytest.fixture(scope="module")
    def docs(tmp_path_factory):
        return Docs(tmp_path_factory.mktemp("watchdog-docs"))

    def _ok(res):
        assert res.ok, res.describe() + "\n" + res.stderr[-3000:]
        return res.custom

    @pytest.mark.skipif(not APP_TESTS, reason="ENYE_SKIP_APP_TESTS=1")
    @pytest.mark.gui
    @pytest.mark.stress
    class TestInApp:
        """Run scenarios from scenarios_watchdog.py inside the real application."""

        def test_induced_stall_in_app(self, editor):
            r = _ok(editor.run(_scen("induced_sleep"), settle_s=0.5))
            events = r["events"]
            starts = [e for e in events if e["event"] == "stall-start"]
            assert len(starts) == 1, describe(events)
            assert any("induced_stall_marker" in line for line in starts[0]["stack"])
            ends = [e for e in events if e["event"] == "stall-end"]
            assert 450 <= ends[0]["duration_ms"] < 800, describe(events)

        def test_typing_no_false_positives_and_overhead(self, editor, docs):
            on = _ok(editor.run(_scen("idle_and_typing"), docs.small, settle_s=0.5,
                                params={"idle_s": 8}))
            off = _ok(editor.run(_scen("idle_and_typing"), docs.small, settle_s=0.5,
                                 params={"idle_s": 8}, env={"ENYE_WATCHDOG": "0"}))
            print("\nidle CPU with/without recorder: %.2f%% / %.2f%%; typing: %.1f%% / %.1f%%"
                  % (on["idle_cpu_fraction"] * 100, off["idle_cpu_fraction"] * 100,
                     on["typing_cpu_fraction"] * 100, off["typing_cpu_fraction"] * 100))
            assert stalls(on["events"]) == [], describe(on["events"])
            assert on["beats_per_s"] > 15
            assert off["recorder_events_total"] is None      # really disabled
            # Noise on a shared machine is larger than the recorder's cost; this
            # only catches a gross regression.
            assert on["idle_cpu_fraction"] - off["idle_cpu_fraction"] < 0.02

        def test_preview_big_document_no_stalls(self, editor, docs):
            # Spell checking is off: libspelling 0.4.8 stalls the main loop for
            # ~1 s on a 1 MB document by itself, unrelated to the preview (a
            # GTask completion in libspelling, g_object_unref; seen with
            # ENYE_STALL_PY_SPY).
            r = _ok(editor.run(_scen("preview_big"), docs.big, settle_s=0.5, timeout=900,
                               params={"min_chars": docs.min_big, "toggles": 20},
                               settings={"spellcheck": False}))
            assert r["doc_loaded"]
            assert r["rendered"], r
            assert r["rendered_after_toggles"], r
            print("\n1 MB preview: first render %.1f s" % r["first_render_s"])
            for phase, events in r["phases"].items():
                assert stalls(events) == [], "%s:\n%s" % (phase, describe(events))
            # pandoc 3.1 rejects --math-method: every conversion failed (#694).
            assert r["preview_errors"] == []
            # Coalescing: at most the newest conversion is still running.
            assert len(r["live_children"]) <= 1

        def test_export_does_not_block(self, editor, docs):
            out = os.path.join(docs.tmp, "out.html")
            r = _ok(editor.run(_scen("export_big"), docs.big, settle_s=0.5, timeout=900,
                               params={"min_chars": docs.min_big, "output": out,
                                       "to": "html5", "args": ["--standalone", "--toc"]},
                               settings={"spellcheck": False}))
            assert r["done"] == {"ok": True}, r
            assert r["export_call_s"] < 0.1
            assert r["typed_during_export"] > 0
            assert stalls(r["events"]) == [], describe(r["events"])
            assert os.path.getsize(out) > docs.BIG
            print("\n1 MB export: %.1f s, %d keystrokes typed meanwhile"
                  % (r["export_s"], r["typed_during_export"]))

        def test_preview_web_process_hang(self, editor, docs):
            r = _ok(editor.run(_scen("preview_hang"), docs.small, settle_s=0.5,
                               params={"min_chars": 19000, "load_timeout": 3}))
            assert r["rendered"], r
            assert r["web_processes"], "no WebKit web process found"
            assert r["error_page_shown"], r
            assert stalls(r["hang_events"]) == [], describe(r["hang_events"])
            assert r["rendered_after_retry"], r
            assert stalls(r["retry_events"]) == [], describe(r["retry_events"])

        def test_recents_popover_fast(self, editor, docs):
            # Upstream #592. 3000 recent markdown files, half of them missing,
            # in the run's private XDG_DATA_HOME.
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "_scenarios_watchdog", os.path.join(HERE, "scenarios_watchdog.py"))
            scen = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(scen)
            home = editor.new_home()
            recent_docs = os.path.join(docs.tmp, "recents")
            scen.write_recents(3000, str(home / "data"), recent_docs)
            r = _ok(editor.run(_scen("recents"), home=home, settle_s=0.5,
                               params={"docs": recent_docs}))
            assert stalls(r["popup_events"]) == [], describe(r["popup_events"])
            assert stalls(r["changed_events"]) == [], describe(r["changed_events"])
            assert r["rows"] <= 100
            assert r["rows"] > 0
            # Missing files are hidden, not deleted from the user's recent list.
            # (GtkRecentManager itself keeps at most 1000 items when it saves.)
            assert r["items_after"] >= min(r["items_before"], 1000)

        def _children_die(self, editor, docs, how, python_workers=False):
            out = os.path.join(docs.tmp, "held-%s.html" % how)
            run = editor.start(_scen("hold_children"), docs.big, settle_s=0.5,
                               params={"min_chars": docs.min_big, "output": out,
                                       "mode": how})
            try:
                ready = run.read_until(lambda e: e.get("event") == "ready", timeout=300)
                assert ready["children"], "no pandoc running at kill time"
                assert ready["pid"] == run.pid
                names = {p["comm"] for p in run.survivors()}
                assert "pandoc" in names, names
                assert any(n.startswith("WebKit") for n in names), names
                if how == "quit":
                    assert run.wait_exit(60) is not None, "the editor did not quit"
                else:
                    run.send(signal.SIGKILL if how == "kill" else signal.SIGTERM)

                def leftovers():
                    # Every live process of the run (found by its tag, its
                    # process tree or its session), the editor included.
                    left = [(p["pid"], p["comm"]) for p in run.survivors()
                            if python_workers or p["comm"] != "python3"]
                    if run.proc.poll() is None:
                        left.append((run.pid, "editor"))
                    return left
                deadline = time.monotonic() + 10
                left = leftovers()
                while left and time.monotonic() < deadline:
                    time.sleep(0.2)
                    left = leftovers()
                assert left == [], "processes outlived the app (%s)" % how
            finally:
                run.kill_all()

        def test_no_orphans_after_sigkill(self, editor, docs):
            self._children_die(editor, docs, "kill")

        def test_no_orphans_after_sigterm(self, editor, docs):
            self._children_die(editor, docs, "term")

        def test_no_orphans_after_quit(self, editor, docs):
            self._children_die(editor, docs, "quit", python_workers=True)

        def test_no_orphan_python_workers_after_sigkill(self, editor, docs):
            # Enye has no multiprocessing workers any more (stats and markup run
            # in threads/the main loop), so nothing may survive a SIGKILL.
            self._children_die(editor, docs, "kill", python_workers=True)


if __name__ == "__main__":
    unittest.main()
