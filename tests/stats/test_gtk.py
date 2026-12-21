#!/usr/bin/env python3
"""Statistics in a real GTK main loop: speed, lag, selection, shutdown.

Run under a virtual display:  xvfb-run -a python3 tests/stats/test_gtk.py
(tests/stats/run-tests.sh does that).  Set ENYE_STATS_DOCS to a directory of
.md files to also time those.  Timings are printed; the machine may be
shared, so they are compared against bounds with generous margins.
"""

import os
import random
import statistics
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gtk_env  # noqa: E402,F401  (must come before Gtk)

from gi.repository import GLib, Gtk  # noqa: E402

import corpus  # noqa: E402
from enye.stats_handler import StatsHandler  # noqa: E402
from enye.text_buffer import EnyeTextBuffer  # noqa: E402
from upstream_reference import upstream_count  # noqa: E402

Gtk.init()

# As in the application (Application.do_startup): Python's cyclic garbage
# collector runs only on the main loop, never in the statistics worker,
# where it once finalized this process's closed GTK widgets and aborted it.
from enye import gc_policy  # noqa: E402
gc_policy.install()

# The displayed count must be exact this long after typing stops (ms).
LAG_TARGET = 300
# Allowance for a loaded machine before a test fails (ms).
LAG_LIMIT = 1000


def iterate(seconds):
    """Run the main loop for about this long."""
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(0.0005)


def run_until(predicate, timeout):
    """Run the main loop until predicate() is true; return the time it
    took in ms, or None on timeout."""
    context = GLib.MainContext.default()
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        while context.pending():
            context.iteration(False)
        if predicate():
            return (time.monotonic() - start) * 1000
        time.sleep(0.0005)
    return None


class TimedHandler(StatsHandler):
    """StatsHandler recording the time spent in each main-thread entry."""

    def __init__(self, *args):
        self.timings = {}
        self.deliveries = []
        super().__init__(*args)

    def _timed(self, name, method, *args):
        start = time.perf_counter()
        result = method(*args)
        self.timings.setdefault(name, []).append(time.perf_counter() - start)
        return result

    def on_insert_text(self, *args):
        return self._timed("keystroke", super().on_insert_text, *args)

    def on_delete_range(self, *args):
        return self._timed("keystroke", super().on_delete_range, *args)

    def on_text_changed(self, *args):
        return self._timed("keystroke", super().on_text_changed, *args)

    def on_text_selected(self, *args):
        return self._timed("keystroke", super().on_text_selected, *args)

    def _on_document_timer(self):
        return self._timed("timer", super()._on_document_timer)

    def _on_selection_timer(self):
        return self._timed("timer", super()._on_selection_timer)

    def _on_resync_timer(self):
        return self._timed("resync", super()._on_resync_timer)

    def update_stats(self, stats):
        self.deliveries.append((time.monotonic(), stats))
        return self._timed("deliver", super().update_stats, stats)

    def update_selection_stats(self, stats):
        return self._timed("deliver", super().update_selection_stats,
                           stats)


class Editor:
    """A window with the widgets StatsHandler needs, and Enye's buffer."""

    def __init__(self, handler_class=TimedHandler):
        self.window = Gtk.Window(default_width=800, default_height=600)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.buffer = EnyeTextBuffer()
        self.view = Gtk.TextView.new_with_buffer(self.buffer)
        self.view.set_wrap_mode(Gtk.WrapMode.WORD)
        scrolled = Gtk.ScrolledWindow(vexpand=True)
        scrolled.set_child(self.view)
        self.button = Gtk.MenuButton()
        self.button_short = Gtk.MenuButton()
        box.append(scrolled)
        box.append(self.button)
        box.append(self.button_short)
        self.window.set_child(box)
        self.handler = handler_class(self.button, self.button_short,
                                     self.view)
        self.window.present()

    def text(self):
        return self.buffer.get_text(self.buffer.get_start_iter(),
                                    self.buffer.get_end_iter(), False)

    def shown(self):
        h = self.handler
        return (h.characters, h.words, h.sentences, h.paragraphs,
                h.read_time)

    def shown_selection(self):
        h = self.handler
        return (h.selected_characters, h.selected_words,
                h.selected_sentences, h.selected_paragraphs,
                h.selected_read_time)

    def load(self, text):
        self.buffer.set_text(text, -1)
        self.buffer.place_cursor(self.buffer.get_start_iter())
        expected = upstream_count(text)
        took = run_until(lambda: self.shown() == expected, 30)
        assert took is not None, "initial count never arrived"
        return took

    def close(self):
        # As MainWindow.do_close_request does.
        self.handler.on_destroy()
        self.window.destroy()
        iterate(0.05)


def descendants(pid):
    """All live processes descending from pid."""
    parents = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                with open("/proc/%s/stat" % entry) as f:
                    fields = f.read().rsplit(")", 1)[1].split()
                parents.setdefault(int(fields[1]), []).append(int(entry))
            except (OSError, IndexError):
                pass
    found = []
    todo = [pid]
    while todo:
        for child in parents.get(todo.pop(), []):
            found.append(child)
            todo.append(child)
    return found


def alive(pid):
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def stats_threads():
    return [t for t in threading.enumerate() if t.name == "enye-stats"]


def child_processes():
    children = []
    pid = os.getpid()
    for tid in os.listdir("/proc/%d/task" % pid):
        try:
            with open("/proc/%d/task/%s/children" % (pid, tid)) as f:
                children += f.read().split()
        except OSError:
            pass
    return children


def type_text(editor, rnd, keystrokes, interval):
    """Type at random places, sometimes deleting, like a user would."""
    buf = editor.buffer
    for i in range(keystrokes):
        if i % 20 == 0:
            buf.place_cursor(buf.get_iter_at_offset(
                rnd.randint(0, buf.get_char_count())))
        if rnd.random() < 0.15 and buf.get_char_count() > 0:
            cursor = buf.get_iter_at_mark(buf.get_insert())
            before = cursor.copy()
            if before.backward_char():
                buf.delete_interactive(before, cursor, True)
        else:
            buf.insert_interactive_at_cursor(
                rnd.choice("abcde fghij.\n,ñ*#-$"), -1, True)
        iterate(interval)


def measure_lag(editor, wait=LAG_LIMIT / 1000):
    """Call right after the last edit.  Runs the main loop for ``wait``
    seconds, checks that the final count is upstream's, and returns how
    long after the call the exact count was first shown (ms)."""
    stopped = time.monotonic()
    shown_at_stop = editor.shown()
    iterate(wait)
    expected = upstream_count(editor.text())
    assert editor.shown() == expected, (editor.shown(), expected)
    for stamp, stats in editor.handler.deliveries:
        if stamp >= stopped and stats == expected:
            return (stamp - stopped) * 1000
    assert shown_at_stop == expected
    return 0.0


def summary(values):
    values = sorted(values)
    return (statistics.mean(values) * 1000, values[len(values) // 2] * 1000,
            values[int(len(values) * 0.99)] * 1000, values[-1] * 1000)


class StatsGtkTest(unittest.TestCase):

    def setUp(self):
        self.baseline_threads = len(threading.enumerate())

    def test_counts_exact_after_typing(self):
        editor = Editor()
        try:
            editor.load(corpus.markdown_document(5, 30000))
            rnd = random.Random(1)
            lags = []
            for _ in range(8):
                type_text(editor, rnd, 15, 0.01)
                lags.append(measure_lag(editor))
            print("\n  30 KB: lag after typing stops: median %.0f ms, "
                  "max %.0f ms" % (statistics.median(lags), max(lags)),
                  file=sys.stderr)
            self.assertLessEqual(statistics.median(lags), LAG_TARGET)
        finally:
            editor.close()

    def test_keystroke_cost_and_lag(self):
        docs = corpus.sized_documents()
        docs.update(corpus.extra_documents())
        rows = []
        for name, text in docs.items():
            editor = Editor()
            try:
                load_ms = editor.load(text)
                editor.handler.timings.clear()
                rnd = random.Random(len(text))
                lags = []
                for _ in range(4):
                    type_text(editor, rnd, 25, 0.02)
                    lags.append(measure_lag(editor))
                iterate(1.7)  # let the resync after a pause happen
                self.assertEqual(editor.shown(),
                                 upstream_count(editor.text()), name)
                t = editor.handler.timings
                rows.append((name, len(text), load_ms,
                             summary(t["keystroke"]),
                             summary(t.get("timer", [0])),
                             summary(t.get("resync", [0])),
                             summary(t.get("deliver", [0])),
                             statistics.median(lags), max(lags)))
                # "Well under 1 ms": 99% of keystrokes under 0.25 ms; the
                # max is printed but only loosely bounded (on a shared
                # machine a scheduler hiccup can land anywhere).
                self.assertLess(summary(t["keystroke"])[2], 0.25, name)
                self.assertLess(max(t["keystroke"]), 0.010, name)
            finally:
                editor.close()
        print("\n  main-thread time per entry point (ms: mean/p50/p99/max)",
              file=sys.stderr)
        for (name, size, load_ms, key, timer, resync, deliver,
             lag_median, lag_max) in rows:
            print("  %-30s %8d chars  first count %6.0f ms\n"
                  "      keystroke handlers %.4f/%.4f/%.4f/%.4f\n"
                  "      timer flush        %.4f/%.4f/%.4f/%.4f\n"
                  "      pause resync       %.4f/%.4f/%.4f/%.4f\n"
                  "      result delivery    %.4f/%.4f/%.4f/%.4f\n"
                  "      exact after typing stops: median %.0f ms, "
                  "max %.0f ms"
                  % ((name, size, load_ms) + key + timer + resync + deliver
                     + (lag_median, lag_max)), file=sys.stderr)

    def test_typing_cpu(self):
        """CPU used by the statistics thread while typing steadily on 1 MB,
        and while idle afterwards."""
        text = corpus.sized_documents()["1m"]
        rate = float(os.environ.get("ENYE_STATS_KEYS_PER_SECOND", "40"))
        editor = Editor()
        try:
            editor.load(text)
            iterate(2.0)    # let the resync after loading pass
            thread = editor.handler.stats_counter._thread
            clock = 1.0 / os.sysconf("SC_CLK_TCK")

            def cpu():
                with open("/proc/self/task/%d/stat" % thread.native_id) as f:
                    fields = f.read().rsplit(")", 1)[1].split()
                return (int(fields[11]) + int(fields[12])) * clock

            rnd = random.Random(40)
            buf = editor.buffer
            buf.place_cursor(buf.get_iter_at_offset(len(text) // 2))
            start_cpu, start = cpu(), time.monotonic()
            keys = 0
            while time.monotonic() - start < 10:
                buf.insert_interactive_at_cursor(rnd.choice("abcde ."), -1,
                                                 True)
                keys += 1
                iterate(1.0 / rate)
            typing = (cpu() - start_cpu) / (time.monotonic() - start)
            measure_lag(editor)
            iterate(2.0)    # the resync after the pause
            start_cpu, start = cpu(), time.monotonic()
            iterate(5.0)
            idle = (cpu() - start_cpu) / (time.monotonic() - start)
            print("\n  1 MB, %d keys in 10 s: statistics thread %.1f%% of a "
                  "core while typing, %.2f%% idle" % (keys, typing * 100,
                                                       idle * 100),
                  file=sys.stderr)
            self.assertLess(typing, 0.10)
            self.assertLess(idle, 0.01)
        finally:
            editor.close()

    def test_select_all_1mb(self):
        text = corpus.sized_documents()["1m"]
        expected = upstream_count(text)
        editor = Editor()
        try:
            editor.load(text)
            editor.handler.timings.clear()
            buf = editor.buffer
            start = time.monotonic()
            buf.select_range(buf.get_start_iter(), buf.get_end_iter())
            took = run_until(lambda: editor.shown_selection() == expected,
                             LAG_LIMIT / 1000)
            self.assertIsNotNone(took)
            took = (time.monotonic() - start) * 1000
            label = editor.button.get_label()
            self.assertIn(" of ", label)
            # A partial selection too.
            a, b = 1234, 765432
            buf.select_range(buf.get_iter_at_offset(a),
                             buf.get_iter_at_offset(b))
            expected_part = upstream_count(text[a:b])
            took_part = run_until(
                lambda: editor.shown_selection() == expected_part,
                LAG_LIMIT / 1000)
            self.assertIsNotNone(took_part)
            t = editor.handler.timings
            print("\n  select all on 1 MB: exact after %.0f ms; main thread:"
                  " handlers max %.3f ms, timer max %.3f ms" % (
                      took, max(t["keystroke"]) * 1000,
                      max(t["timer"]) * 1000), file=sys.stderr)
            self.assertLess(took, LAG_LIMIT)
            self.assertLess(max(t["keystroke"]), 0.001)
            self.assertLess(max(t["timer"]), 0.001)
        finally:
            editor.close()

    def test_main_loop_stays_responsive(self):
        """While the worker counts 1 MB from scratch, the main loop keeps
        running: measure the longest gap between 1 ms timer callbacks."""
        text = corpus.sized_documents()["1m"]

        def longest_gap(seconds, action=None):
            stamps = []

            def tick():
                stamps.append(time.perf_counter())
                return GLib.SOURCE_CONTINUE
            source = GLib.timeout_add(1, tick)
            iterate(0.05)
            if action:
                action()
            stamps.clear()
            iterate(seconds)
            GLib.source_remove(source)
            return max(b - a for a, b in zip(stamps, stamps[1:])) * 1000

        idle_gap = longest_gap(1.0)
        editor = Editor()
        try:
            busy = []

            def start_count():
                # A new worker, cold caches: the most work there is.
                editor.handler.stats_counter.set_text(text)
                editor.handler.stats_counter.count_document()
                editor.handler.stats_counter.count_selection(0, len(text))
                busy.append(time.perf_counter())
            busy_gap = longest_gap(1.5, start_count)
        finally:
            editor.close()
        print("\n  longest main-loop gap: idle %.1f ms, while counting "
              "1 MB cold %.1f ms" % (idle_gap, busy_gap), file=sys.stderr)
        self.assertLess(busy_gap, max(50.0, idle_gap * 3))

    def test_nothing_outlives_the_window(self):
        before_children = child_processes()
        editors = [Editor() for _ in range(3)]
        for i, editor in enumerate(editors):
            editor.load(corpus.markdown_document(20 + i, 50000))
        self.assertEqual(len(stats_threads()), 3)
        # Close one while it is busy counting a large document.
        editors[0].buffer.set_text(corpus.sized_documents()["1m"], -1)
        iterate(0.3)
        start = time.monotonic()
        editors[0].close()
        close_ms = (time.monotonic() - start) * 1000
        self.assertEqual(len(stats_threads()), 2)
        for editor in editors[1:]:
            editor.close()
        iterate(0.2)
        self.assertEqual(stats_threads(), [])
        self.assertEqual(child_processes(), before_children)
        self.assertEqual(len(threading.enumerate()), self.baseline_threads)
        print("\n  closing a window while counting 1 MB took %.0f ms; no "
              "statistics thread or process left" % close_ms,
              file=sys.stderr)

    def _kill_target(self, mode):
        """Start kill_target.py, return (its pid, its descendants just
        before kill -KILL, those still alive after)."""
        import signal
        import subprocess
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "kill_target.py")
        process = subprocess.Popen([sys.executable, script, mode],
                                   stdout=subprocess.PIPE, text=True)
        try:
            line = process.stdout.readline()
            self.assertTrue(line.startswith("READY"), line)
            iterate(0.3)
            before = descendants(process.pid)
            os.kill(process.pid, signal.SIGKILL)
            process.wait(10)
            time.sleep(0.5)
            survivors = [pid for pid in before if alive(pid)]
            return process.pid, before, survivors
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()

    def test_kill_with_several_windows_leaves_nothing(self):
        """kill -KILL with three editors open, one of them busy counting:
        Enye's statistics run in threads, so nothing can survive."""
        pid, before, survivors = self._kill_target("enye")
        self.assertEqual(before, [])
        self.assertEqual(survivors, [])
        self.assertFalse(alive(pid))
        print("\n  kill -KILL with 3 editors: 0 helper processes before, "
              "0 after", file=sys.stderr)

    def test_kill_detects_upstream_orphans(self):
        """Control: the same check catches upstream's worker processes,
        which survive kill -KILL of the app."""
        import signal
        _pid, before, survivors = self._kill_target("upstream")
        try:
            self.assertEqual(len(before), 3)
            self.assertEqual(len(survivors), 3)
        finally:
            for orphan in survivors:   # we started them: clean up
                try:
                    os.kill(orphan, signal.SIGKILL)
                except OSError:
                    pass
        print("\n  control: upstream left %d orphaned worker processes "
              "after kill -KILL (now killed)" % len(survivors),
              file=sys.stderr)

    def test_hidden_text_falls_back_to_whole_text(self):
        """Invisible text is excluded by get_text(), like upstream."""
        editor = Editor()
        try:
            editor.load("Visible words here.\n\nMore words.")
            tag = editor.buffer.create_tag(None, invisible=True)
            buf = editor.buffer
            buf.insert_with_tags(buf.get_end_iter(), " hidden words", tag)
            expected = upstream_count(editor.text())
            self.assertIsNotNone(run_until(lambda: editor.shown() == expected,
                                           LAG_LIMIT / 1000))
            buf.insert(buf.get_start_iter(), "New ")
            expected = upstream_count(editor.text())
            self.assertIsNotNone(run_until(lambda: editor.shown() == expected,
                                           LAG_LIMIT / 1000))
        finally:
            editor.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
