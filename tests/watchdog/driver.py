"""Runs inside the real Enye application (started by harness.py) and drives a
scenario. Scenarios are generators: they yield a number of milliseconds to
wait (the main loop keeps running meanwhile) and fill ``result``, which is
written as JSON to $ENYE_TEST_RESULT before the application quits.

The stall recorder (enye.watchdog) is the oracle: ``stalls_since(mark)``
returns the stall events recorded after ``mark = stall_mark()``.
"""

import json
import os
import resource
import sys
import time
import traceback

PREFIX = os.environ["ENYE_PREFIX"]
sys.path.insert(1, os.path.join(PREFIX, "share", "enye", "python"))

import gi  # noqa: E402
gi.require_version('Gtk', '4.0')
from gi.repository import Gio, GLib  # noqa: E402

Gio.Resource._register(Gio.resource_load(os.path.join(PREFIX, "share", "enye", "enye.gresource")))

from enye import config, watchdog, child_processes  # noqa: E402
from enye.application import Application  # noqa: E402

PARAMS = json.loads(os.environ.get("ENYE_TEST_PARAMS", "{}"))
SCENARIOS = {}


def scenario(fn):
    SCENARIOS[fn.__name__] = fn
    return fn


# ---- helpers ---------------------------------------------------------------

def stall_mark():
    rec = watchdog.get_recorder()
    return len(rec.events) if rec else 0


def stalls_since(mark):
    rec = watchdog.get_recorder()
    return list(rec.events)[mark:] if rec else []


def cpu_seconds():
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_utime + usage.ru_stime


def write_ready(**info):
    info["pid"] = os.getpid()
    path = os.environ["ENYE_TEST_READY"]
    with open(path + ".tmp", "w") as f:
        json.dump(info, f)
    os.replace(path + ".tmp", path)


def wait_until(cond, timeout_ms, step=50):
    """yield from wait_until(...) -> True if cond() became true."""
    waited = 0
    while not cond():
        if waited >= timeout_ms:
            return False
        yield step
        waited += step
    return True


def type_text(win, text, interval_ms):
    buf = win.textview.get_buffer()
    for ch in text:
        buf.begin_user_action()
        buf.insert_at_cursor(ch)
        buf.end_user_action()
        yield interval_ms


def preview_rendered(win):
    ph = win.preview_handler
    return bool(ph.web_view) and ph.shown and not ph.loading


def doc_loaded(win, min_chars):
    return win.textview.get_buffer().get_char_count() >= min_chars


def induced_stall_marker(seconds):
    time.sleep(seconds)


# ---- scenarios -------------------------------------------------------------

@scenario
def induced_sleep(app, win, result):
    yield 1500
    mark = stall_mark()
    GLib.idle_add(lambda: induced_stall_marker(0.5))
    yield 1500
    result["events"] = stalls_since(mark)
    result["all_events"] = stalls_since(0)


@scenario
def idle_and_typing(app, win, result):
    # Overhead and false positives: idle, then normal typing.
    yield 2000
    mark = stall_mark()
    rec = watchdog.get_recorder()
    beats0 = rec.beats if rec else 0
    t0, c0 = time.monotonic(), cpu_seconds()
    yield PARAMS.get("idle_ms", 10000)
    t1, c1 = time.monotonic(), cpu_seconds()
    result["idle_cpu_fraction"] = (c1 - c0) / (t1 - t0)
    result["beats_per_s"] = ((rec.beats - beats0) / (t1 - t0)) if rec else 0
    text = ("The quick brown fox jumps over the lazy dog. " * 8)[:PARAMS.get("chars", 300)]
    t0, c0 = time.monotonic(), cpu_seconds()
    yield from type_text(win, text, PARAMS.get("interval_ms", 60))
    t1, c1 = time.monotonic(), cpu_seconds()
    result["typing_cpu_fraction"] = (c1 - c0) / (t1 - t0)
    yield 1000
    result["events"] = stalls_since(mark)


@scenario
def preview_big(app, win, result):
    """Preview on a big document: open it, type with the preview on, toggle
    it rapidly, scroll it."""
    min_chars = PARAMS["min_chars"]
    ok = yield from wait_until(lambda: doc_loaded(win, min_chars), 60000)
    result["doc_loaded"] = ok
    yield 2000
    phases = {}

    mark = stall_mark()
    t0 = time.monotonic()
    win.set_property("preview", True)
    ok = yield from wait_until(lambda: preview_rendered(win), 120000)
    result["first_render_s"] = time.monotonic() - t0
    result["rendered"] = ok
    yield 1000
    phases["open_preview"] = stalls_since(mark)

    mark = stall_mark()
    buf = win.textview.get_buffer()
    buf.place_cursor(buf.get_iter_at_offset(buf.get_char_count() // 2))
    yield from type_text(win, "Typing with the preview on. " * 4, 60)
    yield 3000
    phases["typing"] = stalls_since(mark)

    mark = stall_mark()
    for _ in range(PARAMS.get("toggles", 20)):
        win.set_property("preview", not win.get_property("preview"))
        yield 100
    win.set_property("preview", True)
    ok = yield from wait_until(lambda: preview_rendered(win), 120000)
    result["rendered_after_toggles"] = ok
    yield 2000
    phases["toggling"] = stalls_since(mark)

    mark = stall_mark()
    for i in range(40):
        win.preview_handler.web_view.set_property("scroll-scale", (i % 20) / 20)
        yield 50
    for i in range(40):
        win.textview.set_property("scroll-scale", (i % 20) / 20)
        yield 50
    yield 1000
    phases["scrolling"] = stalls_since(mark)

    result["phases"] = phases
    result["live_children"] = child_processes.live_children()


@scenario
def export_big(app, win, result):
    from enye import export_dialog
    min_chars = PARAMS["min_chars"]
    ok = yield from wait_until(lambda: doc_loaded(win, min_chars), 60000)
    result["doc_loaded"] = ok
    yield 2000
    text = win.textview.get_text()
    done = {}
    out = Gio.File.new_for_path(PARAMS["output"])
    mark = stall_mark()
    t0 = time.monotonic()
    export_dialog.export_async(
        text, out, PARAMS.get("to", "html5"), PARAMS.get("args", ["--standalone"]),
        on_error=lambda m: done.setdefault("error", m),
        on_done=lambda: done.setdefault("ok", True))
    result["export_call_s"] = time.monotonic() - t0
    # Keep typing while pandoc works.
    typed = 0
    while not done and time.monotonic() - t0 < 300:
        yield from type_text(win, "x", 50)
        typed += 1
    result["export_s"] = time.monotonic() - t0
    result["typed_during_export"] = typed
    result["done"] = done
    yield 500
    result["events"] = stalls_since(mark)


@scenario
def hold_children(app, win, result):
    """Get pandoc (preview + a long export), WebKit and the workers running,
    then report ready and wait to be killed (or quit, per params)."""
    from enye import export_dialog
    min_chars = PARAMS["min_chars"]
    yield from wait_until(lambda: doc_loaded(win, min_chars), 60000)
    win.set_property("preview", True)
    yield from wait_until(lambda: preview_rendered(win), 120000)
    text = win.textview.get_text()
    # A pandoc that runs for a long time: export of a very large document.
    export_dialog.export_async(text * PARAMS.get("repeat", 8),
                               Gio.File.new_for_path(PARAMS["output"]), "html5",
                               ["--standalone", "--toc"])
    buf = win.textview.get_buffer()
    buf.insert(buf.get_end_iter(), "\nmore text\n")   # triggers a preview conversion
    yield from wait_until(lambda: len(child_processes.live_children()) >= 1, 20000)
    result["live_children"] = child_processes.live_children()
    write_ready(children=child_processes.live_children(), mode=PARAMS.get("mode"))
    if PARAMS.get("mode") == "quit":
        yield 500
        return          # driver quits the application normally
    yield 600000        # wait to be killed


# ---- runner ----------------------------------------------------------------

def main():
    name = sys.argv[1]
    files = sys.argv[2:]
    fn = SCENARIOS[name]
    app = Application(config.APP_ID)
    result = {"scenario": name}
    state = {}

    def finish():
        result["recorder_events_total"] = len(watchdog.get_recorder().events) \
            if watchdog.get_recorder() else None
        with open(os.environ["ENYE_TEST_RESULT"], "w") as f:
            json.dump(result, f, indent=1, default=str)
        for window in app.get_windows():
            window.destroy()
        app.quit()
        return GLib.SOURCE_REMOVE

    def step():
        try:
            delay = next(state["gen"])
        except StopIteration:
            GLib.idle_add(finish)
            return GLib.SOURCE_REMOVE
        except Exception:  # pylint: disable=broad-except
            result["error"] = traceback.format_exc()
            GLib.idle_add(finish)
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(max(1, int(delay)), step)
        return GLib.SOURCE_REMOVE

    def start(*_args):
        if "gen" in state:
            return
        win = app.get_active_window() or app.get_windows()[0]
        state["gen"] = fn(app, win, result)
        GLib.timeout_add(500, step)

    app.connect_after("activate", start)
    app.connect_after("open", lambda *a: start())
    return app.run([sys.argv[0]] + files)


if __name__ == "__main__":
    sys.exit(main())
