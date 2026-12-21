"""Scenarios for test_typical_use.py (run inside the editor process)."""

import gc
import os
import shutil
import time

from enye_harness.scenarios import _text


def _children():
    """{comm: count} of every process this one started (recursively)."""
    out = {}
    todo, seen = [os.getpid()], set()
    while todo:
        pid = todo.pop()
        try:
            for tid in os.listdir(f"/proc/{pid}/task"):
                with open(f"/proc/{pid}/task/{tid}/children") as f:
                    todo += [int(c) for c in f.read().split()]
            with open(f"/proc/{pid}/comm") as f:
                comm = f.read().strip()
        except OSError:
            continue
        if pid != os.getpid() and pid not in seen:
            seen.add(pid)
            out[comm] = out.get(comm, 0) + 1
    return out


def _main_cpu_s():
    tick = os.sysconf("SC_CLK_TCK")
    pid = os.getpid()
    with open(f"/proc/{pid}/task/{pid}/stat") as f:
        st = f.read().rsplit(")", 1)[1].split()
    return (int(st[11]) + int(st[12])) / tick


def _rss_kb():
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return 0


def _point(s, label):
    gc.collect()
    return {"label": label, "rss_kb": _rss_kb(), "children": _children(),
            "threads": len(os.listdir("/proc/self/task"))}


def open_close_documents(s):
    """Open params['n'] documents one after another, each in a new window
    that is closed again; every params['preview_every']-th one shows its
    preview first. Records a point every 5 documents."""
    from gi.repository import Gio
    p = s.params
    n = p.get("n", 20)
    preview_every = p.get("preview_every", 4)
    points = [_point(s, "start")]
    for i in range(n):
        path = os.path.join(s.workdir, f"doc{i:03d}.md")
        shutil.copy(s.doc_path, path)
        before = set(s.app.get_windows())
        s.app.open([Gio.File.new_for_path(path)], "")
        yield from s.until(lambda: len(set(s.app.get_windows()) - before) > 0, timeout=30)
        win = next(iter(set(s.app.get_windows()) - before))
        yield from s.until(lambda: win.textview.get_buffer().get_char_count() > 0, timeout=30)
        yield from s.settle(300, timeout=20)
        buf = win.textview.get_buffer()
        buf.insert(buf.get_end_iter(), "Hola ñandú. ")
        yield 0.3
        if preview_every and i % preview_every == 0:
            win.set_property("preview", True)
            ph = win.preview_handler
            yield from s.until(lambda: ph.preview_visible, timeout=30)
            yield 1
            win.set_property("preview", False)
            yield 0.5
        win.did_change = False
        win.close()
        yield from s.until(lambda: win not in s.app.get_windows(), timeout=30)
        del win, buf
        yield 0.3
        if (i + 1) % 5 == 0:
            yield from s.settle(500, timeout=20)
            yield 1           # helper processes exit asynchronously
            points.append(_point(s, f"doc{i + 1}"))
    s.record("points", points)


def _preview_state(s, ph):
    """What the preview handler was waiting for (for a stuck toggle)."""
    wv = ph.web_view
    stack = s.window.preview_stack
    conv = ph.preview_converter
    return {
        "active": ph.active, "loading": ph.loading, "shown": ph.shown,
        "pending_html": ph.web_view_pending_html is not None,
        "load_timeout_armed": ph._load_timeout_id is not None,
        "panels_revealed": ph.panels().revealed,
        "converter": {"generation": conv._generation, "pending": conv._pending is not None,
                      "running": conv._cancel is not None},
        "web_view": None if wv is None else {
            "is_loading": wv.is_loading(), "progress": wv.get_estimated_load_progress(),
            "uri": wv.get_uri(), "mapped": wv.get_mapped(),
            "responsive": wv.get_is_web_process_responsive()},
        "stack_child": stack.get_visible_child_name(),
    }


def toggle_preview_many(s):
    """Show and hide the preview params['n'] times."""
    p = s.params
    n = p.get("n", 100)
    ph = s.window.preview_handler
    points = [_point(s, "start")]
    for i in range(n):
        yield from s.toggle_preview(True, label="toggle_on")
        try:
            yield from s.until(lambda: ph.preview_visible, timeout=30)
        except Exception:
            s.record("stuck_at", {"toggle": i + 1, **_preview_state(s, ph)})
            raise
        yield p.get("on_s", 1.0)
        yield from s.toggle_preview(False, label="toggle_off")
        yield p.get("off_s", 0.5)
        if (i + 1) % 20 == 0:
            yield from s.settle(500, timeout=20)
            pt = _point(s, f"toggle{i + 1}")
            pt["web_views"] = sum(1 for o in gc.get_objects()
                                  if type(o).__name__ == "PreviewWebView")
            points.append(pt)
    s.record("points", points)


def idle_frames(s):
    """Idle with the window shown: frames painted and main-thread CPU over
    params['seconds'] (after the cursor stopped blinking)."""
    p = s.params
    if p.get("preview_once"):
        yield from s.toggle_preview(True)
        yield from s.until(lambda: s.window.preview_handler.preview_visible, timeout=30)
        yield 1
        yield from s.toggle_preview(False)
    yield p.get("quiet_s", 12)        # GTK stops blinking the cursor after 10 s
    frames = {"n": 0}
    clock = s.window.get_frame_clock()
    hid = clock.connect("after-paint", lambda *_: frames.__setitem__("n", frames["n"] + 1))
    c0, t0 = _main_cpu_s(), time.monotonic()
    yield p.get("seconds", 60)
    clock.disconnect(hid)
    s.record("frames", frames["n"])
    s.record("main_cpu_pct", 100.0 * (_main_cpu_s() - c0) / (time.monotonic() - t0))


def _enye_instances(names):
    out = dict.fromkeys(names, 0)
    for o in gc.get_objects():
        n = type(o).__name__
        if n in out:
            out[n] += 1
    return out


def close_frees(s):
    """Open params['n'] documents, each in a new window (typing a little,
    showing the preview first with params['preview']), close each, and
    record which window objects survive and the RSS after each one."""
    import weakref
    from gi.repository import Gio
    p = s.params
    names = ("MainWindow", "EnyeTextView", "EnyeTextBuffer", "Editor", "SpellChecker",
             "PreviewHandler", "PreviewWebView")
    before = _enye_instances(names)
    refs, rss = [], []
    for i in range(p.get("n", 20)):
        path = os.path.join(s.workdir, f"close{i:03d}.md")
        shutil.copy(s.doc_path, path)
        old = set(s.app.get_windows())
        s.app.open([Gio.File.new_for_path(path)], "")
        yield from s.until(lambda: len(set(s.app.get_windows()) - old) > 0, timeout=30)
        win = next(iter(set(s.app.get_windows()) - old))
        yield from s.until(lambda: win.textview.get_buffer().get_char_count() > 0, timeout=30)
        yield from s.settle(300, timeout=20)
        buf = win.textview.get_buffer()
        buf.insert(buf.get_end_iter(), "Hola ñandú, una frase con errorr. ")
        del buf
        yield 0.5
        if p.get("preview"):
            win.set_property("preview", True)
            ph = win.preview_handler
            yield from s.until(lambda: ph.preview_visible, timeout=30)
            del ph
            yield 1
            win.set_property("preview", False)
            yield 0.5
        win.did_change = False
        refs.append(weakref.ref(win))
        win.close()
        yield from s.until(lambda: win not in s.app.get_windows(), timeout=30)
        del win
        for _ in range(4):
            yield 0.25
            gc.collect()
        rss.append(_rss_kb())
    for _ in range(4):
        yield 0.5
        gc.collect()
    after = _enye_instances(names)
    s.record("windows_alive", sum(r() is not None for r in refs))
    s.record("survivors", {n: after[n] - before[n] for n in names})
    s.record("rss_kb", rss)
