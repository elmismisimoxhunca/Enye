"""Scenarios for test_watchdog.py: they run inside the real Enye application
(started by the shared harness, tests/harness) and yield seconds to wait.

The stall recorder (enye.watchdog) is the oracle: ``stalls_since(mark)``
returns the stall events recorded after ``mark = stall_mark()``. Results go
to ``s.custom`` (``result = s.custom``), read by the test as ``res.custom``.
"""

import os
import time

from enye_harness import inapp
from enye_harness.inapp import (doc_loaded, stall_mark, stalls_since,  # noqa: F401
                                tagged_processes, type_text, wait_until)


def cpu_seconds():
    import resource
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_utime + usage.ru_stime


def preview_rendered(win):
    ph = win.preview_handler
    return bool(ph.web_view) and ph.shown and not ph.loading


def induced_stall_marker(seconds):
    time.sleep(seconds)


def record_preview_errors():
    """Collect every error page the preview converter produces (pandoc
    failures) into the returned list."""
    from enye import preview_converter
    errors = []
    original = preview_converter.error_html

    def recording(message):
        errors.append(message)
        return original(message)
    preview_converter.error_html = recording
    return errors


def _finish(s):
    s.record("recorder_events_total", inapp.recorder_total())


# ---- scenarios -------------------------------------------------------------

def induced_sleep(s):
    from gi.repository import GLib
    result = s.custom
    yield 1.5
    mark = stall_mark()
    GLib.idle_add(lambda: induced_stall_marker(0.5))
    yield 1.5
    result["events"] = stalls_since(mark)
    result["all_events"] = stalls_since(0)
    _finish(s)


def idle_and_typing(s):
    """Overhead and false positives: idle, then normal typing."""
    result, params, win = s.custom, s.params, s.window
    yield 2.0
    mark = stall_mark()
    beats0 = inapp.recorder_beats()
    t0, c0 = time.monotonic(), cpu_seconds()
    yield params.get("idle_s", 10)
    t1, c1 = time.monotonic(), cpu_seconds()
    result["idle_cpu_fraction"] = (c1 - c0) / (t1 - t0)
    result["beats_per_s"] = (inapp.recorder_beats() - beats0) / (t1 - t0)
    text = ("The quick brown fox jumps over the lazy dog. " * 8)[:params.get("chars", 300)]
    t0, c0 = time.monotonic(), cpu_seconds()
    yield from type_text(win, text, params.get("interval_s", 0.06))
    t1, c1 = time.monotonic(), cpu_seconds()
    result["typing_cpu_fraction"] = (c1 - c0) / (t1 - t0)
    yield 1.0
    result["events"] = stalls_since(mark)
    _finish(s)


def preview_big(s):
    """Preview on a big document: open it, type with the preview on, toggle
    it rapidly, scroll it."""
    from enye import child_processes
    result, params, win = s.custom, s.params, s.window
    errors = record_preview_errors()
    min_chars = params["min_chars"]
    ok = yield from wait_until(lambda: doc_loaded(win, min_chars), 60)
    result["doc_loaded"] = ok
    yield 2.0
    phases = {}

    mark = stall_mark()
    t0 = time.monotonic()
    win.set_property("preview", True)
    ok = yield from wait_until(lambda: preview_rendered(win), 120)
    result["first_render_s"] = time.monotonic() - t0
    result["rendered"] = ok
    yield 1.0
    phases["open_preview"] = stalls_since(mark)

    mark = stall_mark()
    buf = win.textview.get_buffer()
    buf.place_cursor(buf.get_iter_at_offset(buf.get_char_count() // 2))
    yield from type_text(win, "Typing with the preview on. " * 4, 0.06)
    yield 3.0
    phases["typing"] = stalls_since(mark)

    mark = stall_mark()
    for _ in range(params.get("toggles", 20)):
        win.set_property("preview", not win.get_property("preview"))
        yield 0.1
    win.set_property("preview", True)
    ok = yield from wait_until(lambda: preview_rendered(win), 120)
    result["rendered_after_toggles"] = ok
    yield 2.0
    phases["toggling"] = stalls_since(mark)

    mark = stall_mark()
    for i in range(40):
        win.preview_handler.web_view.set_property("scroll-scale", (i % 20) / 20)
        yield 0.05
    for i in range(40):
        win.textview.set_property("scroll-scale", (i % 20) / 20)
        yield 0.05
    yield 1.0
    phases["scrolling"] = stalls_since(mark)

    result["phases"] = phases
    result["preview_errors"] = list(errors)
    result["live_children"] = child_processes.live_children()
    _finish(s)


def export_big(s):
    from gi.repository import Gio
    from enye import export_dialog
    result, params, win = s.custom, s.params, s.window
    min_chars = params["min_chars"]
    ok = yield from wait_until(lambda: doc_loaded(win, min_chars), 60)
    result["doc_loaded"] = ok
    yield 2.0
    text = win.textview.get_text()
    done = {}
    out = Gio.File.new_for_path(params["output"])
    mark = stall_mark()
    t0 = time.monotonic()
    export_dialog.export_async(
        text, out, params.get("to", "html5"), params.get("args", ["--standalone"]),
        on_error=lambda m: done.setdefault("error", m),
        on_done=lambda: done.setdefault("ok", True))
    result["export_call_s"] = time.monotonic() - t0
    # Keep typing while pandoc works.
    typed = 0
    while not done and time.monotonic() - t0 < 300:
        yield from type_text(win, "x", 0.05)
        typed += 1
    result["export_s"] = time.monotonic() - t0
    result["typed_during_export"] = typed
    result["done"] = done
    yield 0.5
    result["events"] = stalls_since(mark)
    _finish(s)


def hold_children(s):
    """Get pandoc (preview + a long export), WebKit and the workers running,
    then emit "ready" and park until killed (or quit, per params)."""
    from gi.repository import Gio
    from enye import child_processes, export_dialog
    result, params, win = s.custom, s.params, s.window
    min_chars = params["min_chars"]
    yield from wait_until(lambda: doc_loaded(win, min_chars), 60)
    win.set_property("preview", True)
    yield from wait_until(lambda: preview_rendered(win), 120)
    text = win.textview.get_text()
    # A pandoc that runs for a long time: export of a very large document.
    export_dialog.export_async(text * params.get("repeat", 8),
                               Gio.File.new_for_path(params["output"]), "html5",
                               ["--standalone", "--toc"])
    buf = win.textview.get_buffer()
    buf.insert(buf.get_end_iter(), "\nmore text\n")   # triggers a preview conversion
    yield from wait_until(lambda: len(child_processes.live_children()) >= 1, 20)
    result["live_children"] = child_processes.live_children()
    s.emit(event="ready", pid=os.getpid(), children=child_processes.live_children(),
           mode=params.get("mode"))
    if params.get("mode") == "quit":
        yield 0.5
        return          # the harness quits the application normally
    yield None          # park: wait to be killed


def write_recents(n, data_home, docs_dir):
    """A recently-used.xbel with *n* markdown entries in *data_home* (the
    run's private XDG_DATA_HOME), every other one pointing to a file in
    *docs_dir* that does not exist. Called by the test before the start."""
    os.makedirs(docs_dir, exist_ok=True)
    os.makedirs(data_home, exist_ok=True)
    entries = []
    for i in range(n):
        path = os.path.join(docs_dir, "doc-%04d.md" % i)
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


def recents(s):
    """Upstream #592: opening the recent files popover is very slow."""
    from gi.repository import Gtk
    result, params, win = s.custom, s.params, s.window
    yield 2.0
    manager = Gtk.RecentManager.get_default()
    result["items_before"] = len(manager.get_items())
    popover = win.headerbar.open_menu
    mark = stall_mark()
    t0 = time.monotonic()
    popover.popup()
    yield 3.0
    result["popup_events"] = stalls_since(mark)
    result["rows"] = popover.model.get_n_items() if hasattr(popover, "model") else None
    popover.popdown()
    # Another application touching the recent list must not stall us either.
    mark = stall_mark()
    for i in range(5):
        manager.add_item("file://" + os.path.join(params["docs"], "doc-%04d.md" % (2 * i)))
        yield 0.3
    yield 1.0
    result["changed_events"] = stalls_since(mark)
    result["items_after"] = len(manager.get_items())
    result["elapsed"] = time.monotonic() - t0
    _finish(s)


def preview_hang(s):
    """A web process that stops responding (WebKit bug 325185 makes it spin
    forever) must give an error page with Retry, never an endless spinner,
    and must never stall the editor."""
    import signal
    from enye import preview_handler
    result, params, win = s.custom, s.params, s.window
    preview_handler.LOAD_TIMEOUT_S = params.get("load_timeout", 3)
    yield from wait_until(lambda: doc_loaded(win, params["min_chars"]), 60)
    win.set_property("preview", True)
    result["rendered"] = yield from wait_until(lambda: preview_rendered(win), 60)
    pids = [pid for pid, name in tagged_processes() if name.startswith("WebKitWebProc")]
    result["web_processes"] = pids
    mark = stall_mark()
    for pid in pids:
        os.kill(pid, signal.SIGSTOP)
    try:
        yield from type_text(win, "hang ", 0.06)
        stack = win.preview_stack
        result["error_page_shown"] = yield from wait_until(
            lambda: stack.get_visible_child_name() == "preview-error", 30)
        yield from type_text(win, "still typing ", 0.06)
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
        win.preview_stack.get_visible_child() is win.preview_handler.web_view, 60)
    result["retry_events"] = stalls_since(mark)
    _finish(s)
