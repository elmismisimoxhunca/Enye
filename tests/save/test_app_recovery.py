"""End-to-end tests that run the real app under xvfb-run.

Each test runs Enye in its own process with private XDG dirs and
GSETTINGS_BACKEND=memory; nothing touches the user's files or settings.
"""
import json
import os
import signal
import stat
import time

import pytest

from enye.recovery import RecoveryStore

COMMON = r'''
import os, time, json
from gi.repository import GLib, Adw
from enye.recovery import RecoveryStore

def win(app):
    return app.get_main_windows()[0]

def dialog_of(window):
    d = window.get_visible_dialog()
    if d is None:
        return None
    return {"heading": d.get_heading(), "body": d.get_body(),
            "responses": [r for r in ("discard", "later", "both", "restore",
                                      "cancel", "close", "save")
                          if d.has_response(r)]}

def type_text(window, text):
    buf = window.textview.get_buffer()
    buf.insert(buf.get_end_iter(), text)

def wait_for(pred, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        yield 0.1
    raise AssertionError("condition not met")
'''


def kill_and_wait_dead(pid):
    os.kill(pid, signal.SIGKILL)
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        # zombie of xvfb-run's shell: check state
        try:
            with open(f"/proc/{pid}/stat") as f:
                if f.read().split()[2] == "Z":
                    return
        except FileNotFoundError:
            return
        time.sleep(0.05)
    raise AssertionError("process did not die")


def store_for(env):
    return RecoveryStore(os.path.join(env["XDG_DATA_HOME"], "enye", "recovery"))


def test_kill_untitled_then_offered_at_startup(start_app, app_env):
    run = start_app(COMMON + r'''
def steps(app, out):
    w = win(app)
    w.recovery.interval = 1
    type_text(w, "Una novela que nunca guardé.\n")
    store = w.recovery.store
    # The text is written first and its .json sidecar right after it (in
    # the writer thread): wait for both before getting killed.
    yield from wait_for(lambda: store.read(w.recovery.doc_id) is not None
                        and os.path.exists(store.meta_path(w.recovery.doc_id)))
    out(event="recovered", pid=os.getpid(), doc_id=w.recovery.doc_id)
    yield None   # keep running until killed
''')
    event = run.read_until(lambda e: e.get("event") == "recovered")
    kill_and_wait_dead(event["pid"])

    store = store_for(app_env)
    entry = store.read(event["doc_id"])
    assert entry is not None and entry.original_path is None
    assert store.load_text(entry) == "Una novela que nunca guardé.\n"
    meta = json.load(open(store.meta_path(event["doc_id"])))
    assert meta["sha256"] and meta["saved_at"]

    run2 = start_app(COMMON + r'''
def steps(app, out):
    yield 1.0
    w = [x for x in app.get_main_windows() if x.get_visible_dialog()][0]
    out(event="dialog", dialog=dialog_of(w), text=w.textview.get_text())
    w.get_visible_dialog().emit("response", "restore")
    w.get_visible_dialog().force_close()
    yield 0.3
    out(event="after", text=w.textview.get_text(), dirty=w.did_change,
        doc_id=w.recovery.doc_id)
''')
    ev = run2.read_until(lambda e: e.get("event") == "dialog")
    assert ev["dialog"]["heading"] == "Recover unsaved changes?"
    assert ev["dialog"]["responses"] == ["discard", "later", "restore"]
    assert "New File" in ev["dialog"]["body"]
    assert ev["text"] == ""        # nothing restored without asking
    after = run2.read_until(lambda e: e.get("event") == "after")
    assert after["text"] == "Una novela que nunca guardé.\n"
    assert after["dirty"] is True
    assert after["doc_id"] == event["doc_id"]   # same slot, no duplicate
    run2.read_until(lambda e: e.get("event") == "done")


def test_kill_with_file_then_prompt_and_restore(start_app, app_env, tmp_path):
    novel = tmp_path / "novel.md"
    novel.write_text("Capítulo 1\n")
    os.utime(novel, (time.time() - 60, time.time() - 60))
    run = start_app(COMMON + r'''
def steps(app, out):
    yield 0.5
    w = win(app)
    w.recovery.interval = 1
    type_text(w, "Párrafo nuevo sin guardar.\n")
    store = w.recovery.store
    yield from wait_for(lambda: store.read(w.recovery.doc_id) is not None
                        and os.path.exists(store.meta_path(w.recovery.doc_id)))
    out(event="recovered", pid=os.getpid(), doc_id=w.recovery.doc_id)
    yield None
''', novel)
    event = run.read_until(lambda e: e.get("event") == "recovered")
    kill_and_wait_dead(event["pid"])
    assert novel.read_text() == "Capítulo 1\n"      # real file untouched
    entry = store_for(app_env).entry_for_path(str(novel))
    assert entry.original_path == str(novel)
    assert store_for(app_env).load_text(entry) == \
        "Capítulo 1\nPárrafo nuevo sin guardar.\n"

    run2 = start_app(COMMON + r'''
def steps(app, out):
    yield 1.0
    w = win(app)
    out(event="dialog", dialog=dialog_of(w), text=w.textview.get_text(),
        dirty=w.did_change)
    d = w.get_visible_dialog()
    d.emit("response", "restore")
    d.force_close()
    yield 0.3
    out(event="after", text=w.textview.get_text(), dirty=w.did_change)
    # one undo goes back to the file's text
    w.textview.get_buffer().undo()
    out(event="undo", text=w.textview.get_text())
''', novel)
    ev = run2.read_until(lambda e: e.get("event") == "dialog")
    assert ev["dialog"]["heading"] == "Recover unsaved changes?"
    assert "novel.md" in ev["dialog"]["body"]
    assert ev["dialog"]["responses"] == ["discard", "later", "both", "restore"]
    assert ev["text"] == "Capítulo 1\n" and ev["dirty"] is False
    after = run2.read_until(lambda e: e.get("event") == "after")
    assert after["text"] == "Capítulo 1\nPárrafo nuevo sin guardar.\n"
    assert after["dirty"] is True
    undo = run2.read_until(lambda e: e.get("event") == "undo")
    assert undo["text"] == "Capítulo 1\n"
    run2.read_until(lambda e: e.get("event") == "done")
    assert novel.read_text() == "Capítulo 1\n"      # still not written


OPEN_AND_REPORT = COMMON + r'''
def steps(app, out):
    yield 1.0
    w = win(app)
    out(event="state", dialog=dialog_of(w), text=w.textview.get_text())
    yield 0.5
'''


@pytest.mark.parametrize("case,expect_prompt", [
    ("none", False),            # no recovery copy at all
    ("same", False),            # copy equal to the file
    ("older", False),           # copy older than the file (file changed later)
    ("newer", True),            # copy newer and different
])
def test_prompt_only_when_needed(start_app, app_env, tmp_path, case,
                                 expect_prompt):
    novel = tmp_path / "novel.md"
    novel.write_text("file text\n")
    store = store_for(app_env)
    now = time.time()
    os.utime(novel, (now - 100, now - 100))
    if case == "same":
        store.write(store.doc_id_for_path(str(novel)), "file text\n",
                    str(novel), wall=now)
    elif case == "older":
        store.write(store.doc_id_for_path(str(novel)), "old edits\n",
                    str(novel), wall=now - 1000)
    elif case == "newer":
        store.write(store.doc_id_for_path(str(novel)), "newer edits\n",
                    str(novel), wall=now)
    run = start_app(OPEN_AND_REPORT, novel)
    ev = run.read_until(lambda e: e.get("event") == "state")
    run.read_until(lambda e: e.get("event") == "done")
    assert (ev["dialog"] is not None) == expect_prompt
    assert ev["text"] == "file text\n"
    entry = store.entry_for_path(str(novel))
    doc_id = store.doc_id_for_path(str(novel))
    if case == "same":
        assert entry is None                       # nothing to recover
    if case == "older":
        assert entry is None                       # moved to history...
        snaps = store.list_snapshots(doc_id)
        assert [open(p).read() for p in snaps] == ["old edits\n"]  # ...kept
    if case == "newer":
        assert entry is not None                   # untouched until answered


def test_keep_for_later_and_discard(start_app, app_env, tmp_path):
    novel = tmp_path / "novel.md"
    novel.write_text("file text\n")
    os.utime(novel, (time.time() - 100, time.time() - 100))
    store = store_for(app_env)
    doc_id = store.doc_id_for_path(str(novel))
    store.write(doc_id, "crash edits\n", str(novel))
    script = COMMON + r'''
RESPONSE = %r
def steps(app, out):
    yield 1.0
    w = win(app)
    d = w.get_visible_dialog()
    d.emit("response", RESPONSE)
    d.force_close()
    yield 0.5
    out(event="state", text=w.textview.get_text(), dirty=w.did_change)
'''
    run = start_app(script % "later", novel)
    ev = run.read_until(lambda e: e.get("event") == "state")
    run.read_until(lambda e: e.get("event") == "done")
    assert ev["text"] == "file text\n" and ev["dirty"] is False
    entry = store.entry_for_path(str(novel))
    assert store.load_text(entry) == "crash edits\n"     # offered again

    run = start_app(script % "discard", novel)
    run.read_until(lambda e: e.get("event") == "done")
    assert store.entry_for_path(str(novel)) is None       # not offered again
    assert [open(p).read() for p in store.list_snapshots(doc_id)] == \
        ["crash edits\n"]                                 # but kept in history
    assert novel.read_text() == "file text\n"


def test_save_in_app_atomic_symlink_mode_crlf(start_app, app_env, tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    real = real_dir / "novel.md"
    real.write_bytes(b"uno\r\ndos\r\n")
    real.chmod(0o640)
    link = tmp_path / "link.md"
    link.symlink_to(real)
    run = start_app(COMMON + r'''
def steps(app, out):
    yield 0.5
    w = win(app)
    w.recovery.interval = 1
    type_text(w, "tres\n")
    store = w.recovery.store
    yield from wait_for(lambda: store.read(w.recovery.doc_id) is not None)
    w.activate_action("win.save", None)
    yield from wait_for(lambda: not w.did_change and not w._saving)
    yield 0.3
    out(event="saved", copy=store.read(w.recovery.doc_id) is not None,
        title=w.get_title())
''', link)
    ev = run.read_until(lambda e: e.get("event") == "saved")
    run.read_until(lambda e: e.get("event") == "done")
    assert real.read_bytes() == b"uno\r\ndos\r\ntres\r\n"
    assert link.is_symlink()
    assert stat.S_IMODE(real.stat().st_mode) == 0o640
    assert ev["copy"] is False                 # recovery copy removed
    assert not ev["title"].startswith("•")
    assert [n for n in os.listdir(real_dir) if n.endswith(".enye-tmp")] == []


def test_save_failure_keeps_original_and_dirty(start_app, app_env, tmp_path):
    sub = tmp_path / "ro"
    sub.mkdir()
    novel = sub / "novel.md"
    novel.write_text("keep me\n")
    run = start_app(COMMON + r'''
def steps(app, out):
    yield 0.5
    w = win(app)
    type_text(w, "more\n")
    os.chmod(os.path.dirname(w.current.gfile.get_path()), 0o555)
    w.activate_action("win.save", None)
    yield from wait_for(lambda: not w._saving)
    yield 0.3
    out(event="state", dirty=w.did_change, dialog=dialog_of(w),
        text=w.textview.get_text())
    os.chmod(os.path.dirname(w.current.gfile.get_path()), 0o755)
''', novel)
    ev = run.read_until(lambda e: e.get("event") == "state")
    run.read_until(lambda e: e.get("event") == "done")
    sub.chmod(0o755)
    assert novel.read_text() == "keep me\n"
    assert ev["dirty"] is True
    assert ev["dialog"]["heading"] == "Error"
    assert "could not be saved" in ev["dialog"]["body"]
    assert "Permission denied" in ev["dialog"]["body"]
    assert ev["text"] == "keep me\nmore\n"


def test_close_with_unsaved_changes_prompts(start_app, app_env, tmp_path):
    novel = tmp_path / "novel.md"
    novel.write_text("file text\n")
    run = start_app(COMMON + r'''
def steps(app, out):
    yield 0.5
    w = win(app)
    type_text(w, "unsaved\n")
    w.close()
    yield 0.5
    yield 0.3
    out(event="prompt", dialog=dialog_of(w), visible=w.get_visible())
    d = w.get_visible_dialog()
    d.emit("response", "close")      # "Discard": the last window closes
    yield None                       # and the app quits by itself
''', novel)
    ev = run.read_until(lambda e: e.get("event") == "prompt")
    assert ev["dialog"]["heading"] == "Save Changes?"
    assert ev["dialog"]["body"].startswith("“novel.md” contains unsaved")
    assert ev["visible"] is True
    assert run.proc.wait(timeout=20) == 0
    store = store_for(app_env)
    assert novel.read_text() == "file text\n"
    assert store.entry_for_path(str(novel)) is None
    snaps = store.list_snapshots(store.doc_id_for_path(str(novel)))
    assert [open(p).read() for p in snaps] == ["file text\nunsaved\n"]


def test_legacy_state_snapshots_ignored(start_app, app_env):
    """Upstream read GLib.get_user_state_dir()/snapshots, shared by all
    native apps, and opened (then deleted) every file there."""
    legacy = os.path.join(app_env["XDG_STATE_HOME"], "snapshots")
    os.makedirs(legacy)
    foreign = os.path.join(legacy, "0123456789abcdef")
    with open(foreign, "w") as handle:
        handle.write("another app's data")
    run = start_app(COMMON + r'''
def steps(app, out):
    yield 1.0
    out(event="state", windows=len(app.get_main_windows()),
        dialog=dialog_of(win(app)), text=win(app).textview.get_text())
''')
    ev = run.read_until(lambda e: e.get("event") == "state")
    run.read_until(lambda e: e.get("event") == "done")
    assert ev["windows"] == 1 and ev["dialog"] is None and ev["text"] == ""
    assert open(foreign).read() == "another app's data"


PARAGRAPHS = {
    # every word unknown to the dictionary: worst case for spell-check tags
    "lorem": "Lorem ipsum dolor sit amet, ñandú camión. " * 20 + "\n\n",
    # ordinary prose
    "prose": ("The old house stood at the end of the road, and nobody "
              "remembered who had built it. ") * 10 + "\n\n",
}


@pytest.mark.parametrize("kind,spellcheck", [
    ("prose", True), ("lorem", True), ("lorem", False)])
def test_recovery_write_timing_1mb(start_app, app_env, kind, spellcheck):
    run = start_app(COMMON + r'''
PARA = %r
SPELLCHECK = %r
def steps(app, out):
    yield 0.5
    w = win(app)
    w.textview.spellcheck = SPELLCHECK
    text = PARA * (1_000_000 // len(PARA.encode()))
    w.textview.get_buffer().set_text(text)
    yield 3.0
    store = w.recovery.store
    main, worker, sync = [], [], []
    for i in range(7):
        type_text(w, "x")
        yield 0.3
        t = time.perf_counter()
        w.recovery.flush()
        main.append(time.perf_counter() - t)
        start = time.perf_counter()
        yield from wait_for(lambda: not w.recovery.in_flight)
        worker.append(time.perf_counter() - start)
        t = time.perf_counter()
        store.write("timing-probe", w.textview.get_text(), None)
        sync.append(time.perf_counter() - t)
    store.discard("timing-probe")
    out(event="timing", size=len(text.encode()), main=main, worker=worker,
        sync=sync)
''' % (PARAGRAPHS[kind], spellcheck))
    ev = run.read_until(lambda e: e.get("event") == "timing", timeout=120)
    run.read_until(lambda e: e.get("event") == "done")
    ms = lambda xs: sorted(round(x * 1000, 1) for x in xs)
    print(f"\n1 MB {kind}, spellcheck={spellcheck} ({ev['size']} bytes): main-thread cost per "
          f"recovery write {ms(ev['main'])} ms; worker write incl. fsync, "
          f"seen through the main loop {ms(ev['worker'])} ms; the same write "
          f"done synchronously {ms(ev['sync'])} ms")
    assert ev["size"] >= 990_000
    if kind == "prose" or not spellcheck:
        assert sorted(ev["main"])[3] < 0.010   # median under 10 ms


def test_open_both(start_app, app_env, tmp_path):
    novel = tmp_path / "novel.md"
    novel.write_text("file text\n")
    os.utime(novel, (time.time() - 100, time.time() - 100))
    store = store_for(app_env)
    doc_id = store.doc_id_for_path(str(novel))
    store.write(doc_id, "crash edits\n", str(novel))
    run = start_app(COMMON + r'''
def steps(app, out):
    yield 1.0
    w = win(app)
    d = w.get_visible_dialog()
    d.emit("response", "both")
    d.force_close()
    yield 0.8
    out(event="state", windows=[
        {"text": x.textview.get_text(), "dirty": x.did_change,
         "file": x.current.gfile.get_path() if x.current.gfile else None}
        for x in app.get_main_windows()])
''', novel)
    ev = run.read_until(lambda e: e.get("event") == "state")
    run.read_until(lambda e: e.get("event") == "done")
    windows = sorted(ev["windows"], key=lambda x: x["text"])
    assert windows == [
        {"text": "crash edits\n", "dirty": True, "file": None},
        {"text": "file text\n", "dirty": False, "file": str(novel)},
    ]
    assert store.entry_for_path(str(novel)) is None
    assert [open(p).read() for p in store.list_snapshots(doc_id)] == \
        ["crash edits\n"]
    # the recovered text is protected again under the new window's slot
    untitled = [e for e in store.list_entries() if e.original_path is None]
    assert [store.load_text(e) for e in untitled] == ["crash edits\n"]
