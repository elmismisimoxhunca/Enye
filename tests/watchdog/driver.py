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

# Every error page the preview converter produces (pandoc failures).
from enye import preview_converter  # noqa: E402
PREVIEW_ERRORS = []
_error_html = preview_converter.error_html


def _record_error_html(message):
    PREVIEW_ERRORS.append(message)
    return _error_html(message)


preview_converter.error_html = _record_error_html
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
    result["preview_errors"] = list(PREVIEW_ERRORS)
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


def write_recents(n, tmpdir):
    """A recently-used.xbel with ``n`` markdown entries, every other one
    pointing to a file that does not exist (only in the test's XDG_DATA_HOME)."""
    data_home = os.environ["XDG_DATA_HOME"]
    os.makedirs(tmpdir, exist_ok=True)
    entries = []
    for i in range(n):
        path = os.path.join(tmpdir, "doc-%04d.md" % i)
        if i % 2 == 0:
            with open(path, "w") as f:
                f.write("# doc %d\n" % i)
        # Recent stamps: GTK drops entries older than gtk-recent-files-max-age.
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000000Z",
                              time.gmtime(time.time() - 3600 - i))
        entries.append(
            '<bookmark href="file://%s" added="%s" modified="%s" visited="%s">'
            '<info><metadata owner="http://freedesktop.org">'
            '<mime:mime-type type="text/markdown"/>'
            '<bookmark:applications><bookmark:application name="enye" '
            'exec="&apos;enye %%u&apos;" modified="%s" count="1"/>'
            '</bookmark:applications></metadata></info></bookmark>'
            % (path, stamp, stamp, stamp, stamp))
    with open(os.path.join(data_home, "recently-used.xbel"), "w") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<xbel version="1.0" '
                'xmlns:bookmark="http://www.freedesktop.org/standards/desktop-bookmarks" '
                'xmlns:mime="http://www.freedesktop.org/standards/shared-mime-info">\n'
                + "\n".join(entries) + "\n</xbel>\n")


@scenario
def recents(app, win, result):
    """Upstream #592: opening the recent files popover is very slow."""
    from gi.repository import Gtk
    yield 2000
    manager = Gtk.RecentManager.get_default()
    result["items_before"] = len(manager.get_items())
    popover = win.headerbar.open_menu
    mark = stall_mark()
    t0 = time.monotonic()
    popover.popup()
    yield 3000
    result["popup_events"] = stalls_since(mark)
    result["rows"] = popover.model.get_n_items() if hasattr(popover, "model") else None
    popover.popdown()
    # Another application touching the recent list must not stall us either.
    mark = stall_mark()
    for i in range(5):
        manager.add_item("file://" + os.path.join(PARAMS["docs"], "doc-%04d.md" % (2 * i)))
        yield 300
    yield 1000
    result["changed_events"] = stalls_since(mark)
    result["items_after"] = len(manager.get_items())
    result["elapsed"] = time.monotonic() - t0


@scenario
def preview_hang(app, win, result):
    """A web process that stops responding (WebKit bug 325185 makes it spin
    forever) must give an error page with Retry, never an endless spinner,
    and must never stall the editor."""
    import signal
    from enye import preview_handler
    preview_handler.LOAD_TIMEOUT_S = PARAMS.get("load_timeout", 3)
    yield from wait_until(lambda: doc_loaded(win, PARAMS["min_chars"]), 60000)
    win.set_property("preview", True)
    result["rendered"] = yield from wait_until(lambda: preview_rendered(win), 60000)
    pids = [pid for pid, name in tagged_processes() if name.startswith("WebKitWebProc")]
    result["web_processes"] = pids
    mark = stall_mark()
    for pid in pids:
        os.kill(pid, signal.SIGSTOP)
    try:
        yield from type_text(win, "hang ", 60)
        stack = win.preview_stack
        result["error_page_shown"] = yield from wait_until(
            lambda: stack.get_visible_child_name() == "preview-error", 30000)
        yield from type_text(win, "still typing ", 60)
    finally:
        for pid in pids:
            try:
                os.kill(pid, signal.SIGCONT)
            except ProcessLookupError:
                pass
    result["hang_events"] = stalls_since(mark)
    mark = stall_mark()
    win.preview_handler._on_retry()
    result["rendered_after_retry"] = yield from wait_until(
        lambda: preview_rendered(win) and
        win.preview_stack.get_visible_child() is win.preview_handler.web_view, 60000)
    result["retry_events"] = stalls_since(mark)


def tagged_processes():
    tag = ("ENYE_TEST_TAG=" + os.environ["ENYE_TEST_TAG"]).encode()
    found = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/environ" % pid, "rb") as f:
                if tag not in f.read().split(b"\0"):
                    continue
            with open("/proc/%s/comm" % pid) as f:
                found.append((int(pid), f.read().strip()))
        except OSError:
            continue
    return found


# ---- runner ----------------------------------------------------------------

def main():
    name = sys.argv[1]
    files = sys.argv[2:]
    fn = SCENARIOS[name]
    # Settings live in memory (GSETTINGS_BACKEND=memory), never the user's.
    from enye.settings import Settings
    for key, value in PARAMS.get("settings", {}).items():
        Settings.new().set_value(key, GLib.Variant("b" if isinstance(value, bool) else "s", value))
    if PARAMS.get("recents"):
        write_recents(PARAMS["recents"], PARAMS["docs"])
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
