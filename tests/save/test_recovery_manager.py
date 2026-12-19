"""Scheduling of recovery copies with a fake clock (RecoveryManager)."""
import concurrent.futures
import time


from enye.recovery import RecoveryManager, RecoveryStore


class SyncExecutor(concurrent.futures.Executor):
    def submit(self, fn, *args, **kwargs):
        future = concurrent.futures.Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except BaseException as error:
            future.set_exception(error)
        return future


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Doc:
    def __init__(self, tmp_path, **kw):
        self.text = ""
        self.clock = Clock()
        self.store = RecoveryStore(str(tmp_path / "rec"))
        self.timers = []
        self.manager = RecoveryManager(
            lambda: self.text, self.store, interval=30, snapshot_interval=600,
            clock=self.clock, wallclock=lambda: 1_700_000_000 + self.clock.now,
            executor=SyncExecutor(), timer=self._timer,
            cancel_timer=lambda h: None, **kw)

    def _timer(self, seconds, func):
        self.timers.append((self.clock.now + seconds, func))
        return len(self.timers)

    def type(self, text):
        self.text += text
        self.manager.notify_changed()

    def advance(self, seconds):
        """Move the fake clock, firing due timers like the main loop."""
        end = self.clock.now + seconds
        while True:
            due = [t for t in self.timers if t[0] <= end]
            if not due:
                break
            first = min(due, key=lambda t: t[0])
            self.timers.remove(first)
            self.clock.now = max(self.clock.now, first[0])
            first[1]()
        self.clock.now = end

    def copy(self):
        entry = self.store.read(self.manager.doc_id)
        return None if entry is None else self.store.load_text(entry)


def test_written_after_30s_equal_to_buffer(tmp_path):
    doc = Doc(tmp_path)
    doc.type("Érase una vez")
    doc.advance(29)
    assert doc.copy() is None
    doc.advance(1.5)
    assert doc.copy() == "Érase una vez"
    entry = doc.store.read(doc.manager.doc_id)
    assert entry.original_path is None and entry.doc_id.startswith("untitled-")


def test_no_write_without_changes_or_after_recovery(tmp_path):
    doc = Doc(tmp_path)
    doc.advance(120)
    assert doc.copy() is None
    doc.type("a")
    doc.advance(31)
    first = doc.store.read(doc.manager.doc_id).saved_at
    doc.advance(300)   # nothing new: no rewrite
    assert doc.store.read(doc.manager.doc_id).saved_at == first


def test_continuous_typing_written_every_30s(tmp_path):
    doc = Doc(tmp_path)
    written = []
    doc.manager.on_written = lambda doc_id, serial: written.append(doc.clock.now)
    for _ in range(200):              # 100 s of typing, 2 keys/s
        doc.type("x")
        doc.advance(0.5)
    # typing never pauses: each copy waits the 10 s grace for a pause
    assert len(written) == 2          # at ~40 and ~80 seconds
    assert doc.copy().startswith("x")
    assert all(b - a <= 41 for a, b in zip([1000] + written, written))


def test_copy_taken_at_typing_pause(tmp_path):
    doc = Doc(tmp_path)
    written = []
    doc.manager.on_written = lambda doc_id, serial: written.append(doc.clock.now)
    for _ in range(66):               # type for 33 s, then stop
        doc.type("x")
        doc.advance(0.5)
    doc.advance(5)
    assert len(written) == 1
    assert 1033 <= written[0] <= 1035  # right after the pause, not at 30 s
    assert doc.copy() == "x" * 66


def test_saved_document_not_copied_and_copy_removed(tmp_path):
    doc = Doc(tmp_path)
    doc.manager.reset("/x/novel.md")
    doc.type("one")
    doc.advance(31)
    assert doc.copy() == "one"
    doc.manager.mark_saved(doc.manager.serial, "/x/novel.md")
    assert doc.copy() is None
    doc.advance(100)
    assert doc.copy() is None


def test_typing_during_save_keeps_copy(tmp_path):
    doc = Doc(tmp_path)
    doc.manager.reset("/x/novel.md")
    doc.type("one")
    save_serial = doc.manager.serial
    doc.type(" two")                   # typed while the save runs
    doc.advance(31)                    # recovery copy of "one two"
    doc.manager.mark_saved(save_serial, "/x/novel.md")
    assert doc.copy() == "one two"     # newer than the save: kept
    assert doc.manager.has_unprotected_changes is False


def test_save_as_moves_slot(tmp_path):
    doc = Doc(tmp_path)
    doc.type("draft")
    doc.advance(31)
    untitled = doc.manager.doc_id
    doc.manager.mark_saved(doc.manager.serial, "/x/new.md")
    assert doc.store.read(untitled) is None
    assert doc.manager.doc_id == RecoveryStore.doc_id_for_path("/x/new.md")
    doc.type(" more")
    doc.advance(31)
    assert doc.store.entry_for_path("/x/new.md").original_path == "/x/new.md"


def test_snapshots_every_10_minutes(tmp_path):
    doc = Doc(tmp_path)
    for _ in range(60 * 30):          # 30 minutes of typing, 1 char/s
        doc.type("x")
        doc.advance(1)
    snaps = doc.store.list_snapshots(doc.manager.doc_id)
    assert len(snaps) == 3            # at ~40 s, ~10:40, ~20:40


def test_rotation_through_manager(tmp_path):
    doc = Doc(tmp_path)
    doc.manager.snapshot_interval = 1
    doc.store.snapshot_keep = 20
    for i in range(30):
        doc.type(str(i))
        doc.advance(31)
    assert len(doc.store.list_snapshots(doc.manager.doc_id)) == 20


def test_discard_archives_text(tmp_path):
    doc = Doc(tmp_path)
    doc.type("words I might want")
    doc.advance(31)
    doc.type(" and more")
    doc.manager.archive_current()
    assert doc.copy() is None
    snaps = doc.store.list_snapshots(doc.manager.doc_id)
    assert open(snaps[-1]).read() == "words I might want and more"


def test_write_error_reported_once_and_retried(tmp_path, monkeypatch):
    errors = []
    doc = Doc(tmp_path, on_error=errors.append)
    real = doc.store.write

    def fail(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(doc.store, "write", fail)
    doc.type("a")
    doc.advance(31)
    doc.advance(31)
    assert len(errors) == 1 and "No space" in errors[0]
    monkeypatch.setattr(doc.store, "write", real)
    doc.advance(31)
    assert doc.copy() == "a"


def test_never_writes_real_file(tmp_path):
    novel = tmp_path / "novel.md"
    novel.write_text("original")
    doc = Doc(tmp_path)
    doc.manager.reset(str(novel))
    doc.type("changed")
    doc.advance(3600)
    doc.manager.archive_current()
    assert novel.read_text() == "original"


def test_worker_thread_does_not_block(tmp_path):
    """With the real threaded executor, poll() returns before the write."""
    store = RecoveryStore(str(tmp_path / "rec"))
    import threading
    gate = threading.Event()
    real = store.write

    def slow(*a, **k):
        gate.wait(5)
        return real(*a, **k)
    store.write = slow
    clock = Clock()
    posted = []
    mgr = RecoveryManager(lambda: "x" * 1_000_000, store, interval=1,
                          clock=clock, post=lambda f, *a: posted.append((f, a)))
    mgr.notify_changed()
    clock.now += 2
    t = time.perf_counter()
    assert mgr.poll() is True
    assert time.perf_counter() - t < 0.05
    gate.set()
    deadline = time.monotonic() + 5
    while not posted and time.monotonic() < deadline:
        time.sleep(0.01)
    f, a = posted[0]
    f(*a)
    assert mgr.recovered_serial == mgr.serial
