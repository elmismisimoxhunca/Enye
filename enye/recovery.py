# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License version 3, as published
# by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful, but
# WITHOUT ANY WARRANTY; without even the implied warranties of
# MERCHANTABILITY, SATISFACTORY QUALITY, or FITNESS FOR A PARTICULAR
# PURPOSE.  See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Safe saving and crash recovery.

This module has three layers:

* ``atomic_write_bytes`` and the text helpers: how the user's real file is
  written (temporary file in the same directory, fsync, rename, fsync of the
  directory). Pure Python, no GTK.
* ``RecoveryStore``: the on-disk recovery area,
  ``$XDG_DATA_HOME/enye/recovery`` (``~/.local/share/enye/recovery``). Pure
  Python, no GTK.
* ``RecoveryManager``: per-window scheduling. The text is taken on the main
  thread (cheap); hashing and disk I/O happen on a worker thread, and results
  come back to the main thread through ``post`` (``GLib.idle_add`` in the
  app). The main thread never waits for the worker.

Layout of the recovery area::

    recovery/<doc_id>.md             latest recovery copy (UTF-8)
    recovery/<doc_id>.json           sidecar: original path, time, hash
    recovery/snapshots/<doc_id>/<UTC timestamp>.md   history, newest N kept

``doc_id`` is ``<basename>-<12 hex of sha256(real path)>`` for files and
``untitled-<12 hex uuid>`` for documents that were never saved.

Cost on the main thread: only ``GtkTextBuffer.get_text``. It is ~1-2 ms for
1 MB of ordinary prose, but grows with the number of tag toggles: with
libspelling marking every word of 1 MB as misspelled it measured 20-35 ms
(GTK 4.18). So the copy is taken at a pause in the typing (up to
TYPING_GRACE seconds late), where such a hitch cannot be felt.

Nothing in this module writes the user's real file except
``save_text_atomically``, which is only called by an explicit save.
"""

import concurrent.futures
import datetime
import hashlib
import json
import logging
import os
import re
import stat
import tempfile
import threading
import time
import uuid

LOGGER = logging.getLogger('enye')

RECOVERY_INTERVAL = 30          # seconds; gsettings key autosave-period
SNAPSHOT_INTERVAL = 600         # seconds; gsettings key snapshot-period
SNAPSHOT_KEEP = 20              # gsettings key snapshot-keep
TYPING_PAUSE = 1.0              # seconds without changes counted as a pause
TYPING_GRACE = 10               # longest extra wait for such a pause
FORMAT_VERSION = 1

_TMP_SUFFIX = ".enye-tmp"
HELD_SUFFIX = "~held"


# ---------------------------------------------------------------------------
# Atomic writes of real files
# ---------------------------------------------------------------------------

class SaveError(Exception):
    """Saving failed. The original file was left untouched."""


def _fsync_dir(dirname):
    """fsync a directory so a rename inside it is durable.

    Some filesystems (FUSE, some network filesystems) refuse fsync on a
    directory; that is not an error for the user, the rename already
    happened."""
    try:
        fd = os.open(dirname, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError as error:
        LOGGER.debug("cannot open %s for fsync: %s", dirname, error)
        return
    try:
        os.fsync(fd)
    except OSError as error:
        LOGGER.debug("directory fsync failed on %s: %s", dirname, error)
    finally:
        os.close(fd)


def _current_umask():
    # os.umask can only be read by setting it. Read it from /proc when
    # possible, which is thread safe.
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("Umask:"):
                    return int(line.split()[1], 8)
    except (OSError, ValueError):
        pass
    return 0o022


def resolve_target(path):
    """Return the path that must really be replaced.

    Symlinks are followed (also chains and relative links) so saving through
    a link updates the file it points to and the link itself survives. A
    dangling link resolves to where its target would be."""
    return os.path.realpath(path)


def atomic_write_bytes(path, data, *, fsync=True):
    """Atomically replace ``path`` with ``data``.

    Steps: create a temporary file next to the target, write everything,
    copy the original mode (and owner when allowed), fsync, rename over the
    target and fsync the directory. If anything fails before the rename, the
    temporary file is removed and the original file is untouched; the error
    is raised as SaveError. Returns the path that was written (the symlink
    target if ``path`` is a link).

    Known limits, by design: hard links to the old file keep pointing at the
    old content (this is how every atomic-rename editor behaves), and
    extended attributes and ACLs are not copied.
    """
    target = resolve_target(path)
    dirname = os.path.dirname(target) or "."
    basename = os.path.basename(target)

    try:
        st = os.stat(target)
    except FileNotFoundError:
        st = None
    except OSError as error:
        raise SaveError(str(error)) from error

    if st is not None and not stat.S_ISREG(st.st_mode):
        raise SaveError(f"{target} is not a regular file")

    try:
        fd, tmp_path = tempfile.mkstemp(prefix=f".{basename}.",
                                        suffix=_TMP_SUFFIX, dir=dirname)
    except OSError as error:
        raise SaveError(f"{error.strerror or error}: {dirname}") from error

    try:
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            if st is not None:
                os.fchmod(fd, stat.S_IMODE(st.st_mode))
                if st.st_uid != os.geteuid() or st.st_gid != os.getegid():
                    try:
                        os.fchown(fd, st.st_uid, st.st_gid)
                    except OSError:
                        # Not allowed to give it away: keep our ownership,
                        # the mode is still preserved.
                        pass
            else:
                os.fchmod(fd, 0o666 & ~_current_umask())
            if fsync:
                os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, target)
    except BaseException as error:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        if isinstance(error, OSError):
            raise SaveError(f"{error.strerror or error}: {target}") from error
        raise

    if fsync:
        _fsync_dir(dirname)
    return target


def detect_eol(text):
    """Return the line ending a file uses: '\\r\\n' or '\\n'."""
    crlf = text.count("\r\n")
    if crlf and crlf >= text.count("\n") - crlf:
        return "\r\n"
    return "\n"


def apply_eol(text, eol):
    """Give every line the line ending ``eol``.

    For '\\n' files the text is returned unchanged. For '\\r\\n' files, lines
    typed in the editor (which end in '\\n') are converted, so the file does
    not end up with mixed line endings."""
    if eol != "\r\n":
        return text
    return re.sub(r"\r?\n", "\r\n", text)


def encode_text(text, encoding="UTF-8", eol="\n"):
    """Encode for saving. Returns (bytes, encoding actually used).

    The file's own encoding is kept when the text fits in it; otherwise the
    document is saved as UTF-8 (same policy as Apostrophe)."""
    text = apply_eol(text, eol)
    encoding = encoding or "UTF-8"
    try:
        return text.encode(encoding), encoding
    except (UnicodeEncodeError, LookupError):
        return text.encode("UTF-8"), "UTF-8"


def save_text_atomically(path, text, encoding="UTF-8", eol="\n"):
    """Encode and atomically write a document. Runs on a worker thread.

    Returns (written_path, encoding_used); raises SaveError."""
    data, used = encode_text(text, encoding, eol)
    return atomic_write_bytes(path, data), used


# A single worker for real-file saves keeps saves of the same document in
# order. It is separate from the recovery worker so a slow recovery write
# never delays a save. Threads are daemon=False (ThreadPoolExecutor), so a
# save that is running when the app quits is completed before Python exits.
SAVE_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="enye-save")


# ---------------------------------------------------------------------------
# Recovery store
# ---------------------------------------------------------------------------

def default_recovery_root():
    """$XDG_DATA_HOME/enye/recovery, read from the environment every time
    (GLib caches it, which would make tests leak into the user's dir)."""
    data_home = os.environ.get("XDG_DATA_HOME")
    if not data_home or not os.path.isabs(data_home):
        data_home = os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(data_home, "enye", "recovery")


def text_hash(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _safe_basename(name):
    name = os.path.basename(name or "")
    if name.endswith(".md"):
        name = name[:-3]
    name = re.sub(r"[^\w.\- ]+", "_", name).strip(" .") or "document"
    return name[:60]


def _utc_stamp(wall):
    moment = datetime.datetime.fromtimestamp(wall, tz=datetime.timezone.utc)
    return moment.strftime("%Y%m%dT%H%M%S.") + f"{moment.microsecond:06d}Z"


class RecoveryEntry:
    """What the sidecar json says about a recovery copy."""

    def __init__(self, doc_id, text_path, original_path, saved_at, sha256,
                 length):
        self.doc_id = doc_id
        self.text_path = text_path
        self.original_path = original_path
        self.saved_at = saved_at
        self.sha256 = sha256
        self.length = length

    @property
    def is_untitled(self):
        return self.original_path is None

    def __repr__(self):
        return (f"RecoveryEntry({self.doc_id!r}, path={self.original_path!r},"
                f" saved_at={self.saved_at!r})")


class RecoveryStore:
    """The recovery area on disk. Thread safe for one writer per doc_id
    (all writes of a RecoveryManager go through one worker)."""

    def __init__(self, root=None, snapshot_keep=SNAPSHOT_KEEP):
        self.root = root or default_recovery_root()
        self.snapshot_keep = snapshot_keep
        self._lock = threading.Lock()

    # ids and paths -------------------------------------------------------

    @staticmethod
    def doc_id_for_path(path):
        real = os.path.realpath(path)
        digest = hashlib.sha256(os.fsencode(real)).hexdigest()[:12]
        return f"{_safe_basename(real)}-{digest}"

    @staticmethod
    def new_untitled_id():
        return f"untitled-{uuid.uuid4().hex[:12]}"

    def text_path(self, doc_id):
        return os.path.join(self.root, doc_id + ".md")

    def meta_path(self, doc_id):
        return os.path.join(self.root, doc_id + ".json")

    def snapshot_dir(self, doc_id):
        if doc_id.endswith(HELD_SUFFIX):
            doc_id = doc_id[:-len(HELD_SUFFIX)]
        return os.path.join(self.root, "snapshots", doc_id)

    def _ensure(self, path):
        os.makedirs(path, mode=0o700, exist_ok=True)

    # writing -------------------------------------------------------------

    def write(self, doc_id, text, original_path, wall=None):
        """Write the recovery copy and its sidecar, both atomically. The
        text goes first, so a crash between the two leaves a complete text
        and at worst an older sidecar (detected by the hash)."""
        wall = time.time() if wall is None else wall
        self._ensure(self.root)
        digest = text_hash(text)
        atomic_write_bytes(self.text_path(doc_id),
                           text.encode("utf-8", "surrogatepass"))
        meta = {
            "version": FORMAT_VERSION,
            "doc_id": doc_id,
            "original_path": original_path,
            "saved_at": wall,
            "saved_at_iso": datetime.datetime.fromtimestamp(
                wall, tz=datetime.timezone.utc).isoformat(),
            "sha256": digest,
            "length": len(text),
            "app": "enye",
        }
        atomic_write_bytes(self.meta_path(doc_id),
                           json.dumps(meta, indent=1).encode("utf-8"))
        return digest

    def write_snapshot(self, doc_id, text, wall=None):
        wall = time.time() if wall is None else wall
        data = text.encode("utf-8", "surrogatepass")
        existing = self.list_snapshots(doc_id)
        if existing:
            # Same text as the newest snapshot: nothing new to keep.
            try:
                if os.path.getsize(existing[-1]) == len(data):
                    with open(existing[-1], "rb") as handle:
                        if handle.read() == data:
                            return existing[-1]
            except OSError:
                pass
        directory = self.snapshot_dir(doc_id)
        self._ensure(directory)
        path = os.path.join(directory, _utc_stamp(wall) + ".md")
        atomic_write_bytes(path, data)
        self.rotate(doc_id)
        return path

    def list_snapshots(self, doc_id):
        directory = self.snapshot_dir(doc_id)
        try:
            names = [n for n in os.listdir(directory)
                     if n.endswith(".md") and not n.startswith(".")]
        except FileNotFoundError:
            return []
        return [os.path.join(directory, n) for n in sorted(names)]

    def rotate(self, doc_id):
        snapshots = self.list_snapshots(doc_id)
        for old in snapshots[:max(0, len(snapshots) - self.snapshot_keep)]:
            try:
                os.unlink(old)
            except OSError as error:
                LOGGER.warning("could not rotate snapshot %s: %s", old, error)

    def discard(self, doc_id):
        """Remove the latest recovery copy (after a successful save, its
        content is safe in the real file). Snapshots are kept."""
        for path in (self.meta_path(doc_id), self.text_path(doc_id)):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass

    def archive(self, doc_id, wall=None):
        """Move the latest recovery copy into the snapshot history instead
        of deleting it (used when the user discards it). Returns the new
        path, or None if there was nothing to archive."""
        wall = time.time() if wall is None else wall
        source = self.text_path(doc_id)
        if not os.path.exists(source):
            self.discard(doc_id)
            return None
        directory = self.snapshot_dir(doc_id)
        self._ensure(directory)
        dest = os.path.join(directory, _utc_stamp(wall) + ".md")
        os.replace(source, dest)
        _fsync_dir(directory)
        self.discard(doc_id)
        self.rotate(doc_id)
        return dest

    @staticmethod
    def held_id(doc_id):
        return doc_id + HELD_SUFFIX

    def hold(self, doc_id):
        """"Keep for later": move the latest copy out of the document's slot
        so newer recovery copies or a save of the document cannot replace
        or remove it. It is still offered when the document is opened."""
        if doc_id.endswith(HELD_SUFFIX):
            return doc_id
        held = self.held_id(doc_id)
        if not os.path.exists(self.text_path(doc_id)):
            return held
        if os.path.exists(self.text_path(held)):
            # Only one copy is held; the older one goes to the history.
            self.archive(held)
        if os.path.exists(self.meta_path(doc_id)):
            os.replace(self.meta_path(doc_id), self.meta_path(held))
        if os.path.exists(self.text_path(doc_id)):
            os.replace(self.text_path(doc_id), self.text_path(held))
        _fsync_dir(self.root)
        return held

    # reading -------------------------------------------------------------

    def read(self, doc_id):
        text_path = self.text_path(doc_id)
        if not os.path.exists(text_path):
            return None
        meta = {}
        try:
            with open(self.meta_path(doc_id), encoding="utf-8") as handle:
                meta = json.load(handle)
        except (OSError, ValueError) as error:
            LOGGER.warning("recovery sidecar for %s unreadable: %s",
                           doc_id, error)
        try:
            saved_at = float(meta.get("saved_at"))
        except (TypeError, ValueError):
            saved_at = os.stat(text_path).st_mtime
        original = meta.get("original_path")
        if not isinstance(original, str) or not original:
            original = None
            if not doc_id.startswith("untitled-"):  # also held untitled
                LOGGER.warning("recovery copy %s has no original path",
                               doc_id)
        return RecoveryEntry(doc_id, text_path, original, saved_at,
                             meta.get("sha256"), meta.get("length"))

    def load_text(self, entry):
        with open(entry.text_path, "rb") as handle:
            return handle.read().decode("utf-8", "surrogatepass")

    def entry_for_path(self, path):
        doc_id = self.doc_id_for_path(path)
        return self.read(doc_id) or self.read(self.held_id(doc_id))

    def list_entries(self):
        try:
            names = os.listdir(self.root)
        except FileNotFoundError:
            return []
        entries = []
        for name in sorted(names):
            if name.endswith(".md") and not name.startswith("."):
                entry = self.read(name[:-3])
                if entry is not None:
                    entries.append(entry)
        return entries

    def orphans(self):
        """Recovery copies to offer at startup: documents that were never
        saved, and copies whose original file no longer exists (otherwise
        they could never be offered again)."""
        return [entry for entry in self.list_entries()
                if entry.original_path is None
                or not os.path.exists(entry.original_path)]


def restore_decision(entry, recovered_text, file_text, file_mtime):
    """Decide what to do with a recovery copy found when a file is opened.

    Returns 'prompt' (newer than the file and different: ask the user),
    'archive' (different but older than the file: the file was changed
    after the copy was taken; keep the copy in history, do not nag) or
    'discard' (same text as the file: nothing to recover)."""
    if recovered_text == file_text:
        return "discard"
    if file_mtime is None or entry.saved_at > file_mtime:
        return "prompt"
    return "archive"


# ---------------------------------------------------------------------------
# Per-window scheduling
# ---------------------------------------------------------------------------

def _run_now(func, *args):
    func(*args)
    return False


class RecoveryManager:
    """Writes recovery copies of one window's buffer.

    The window calls ``notify_changed`` on every buffer change and
    ``mark_saved`` after a successful save. ``interval`` seconds after the
    first change that is neither saved nor recovered, the text is taken on
    the main thread and written by the worker. Every ``snapshot_interval``
    seconds a timestamped snapshot is kept as well.

    ``clock``, ``wallclock``, ``executor``, ``post`` and ``timer`` are
    injectable for tests: ``post(func, *args)`` must run ``func`` on the
    main thread (``GLib.idle_add``), ``timer(seconds, func)`` must call
    ``func`` once after ``seconds`` and return a handle for
    ``cancel_timer``.
    """

    _shared_executor = None

    def __init__(self, get_text, store=None, *, interval=RECOVERY_INTERVAL,
                 snapshot_interval=SNAPSHOT_INTERVAL, clock=time.monotonic,
                 wallclock=time.time, executor=None, post=None, timer=None,
                 cancel_timer=None, on_error=None, on_written=None):
        self.get_text = get_text
        self.store = store or RecoveryStore()
        self.interval = max(1, int(interval))
        self.snapshot_interval = max(1, int(snapshot_interval))
        self.clock = clock
        self.wallclock = wallclock
        self.executor = executor or self._default_executor()
        self.post = post or _run_now
        self.timer = timer
        self.cancel_timer = cancel_timer
        self.on_error = on_error
        self.on_written = on_written

        self.doc_id = self.store.new_untitled_id()
        self.path = None
        self.serial = 0               # bumps on every buffer change
        self.saved_serial = 0         # serial of the text that is on disk
        self.recovered_serial = None  # serial of the last recovery copy
        self.pending_since = None     # clock() of first unprotected change
        self.last_change_at = None    # clock() of the latest change
        self.last_snapshot_at = None
        self.in_flight = False
        self.inflight_serial = None
        self.error_reported = False
        self._timer_handle = None
        self._closed = False
        self.last_write_seconds = None   # main-thread time of last write

    @classmethod
    def _default_executor(cls):
        if cls._shared_executor is None:
            cls._shared_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="enye-recovery")
        return cls._shared_executor

    # state ---------------------------------------------------------------

    @property
    def has_unprotected_changes(self):
        return (self.serial != self.saved_serial
                and self.serial != self.recovered_serial)

    def reset(self, path=None, doc_id=None):
        """A new document was loaded in the window (or a new empty one)."""
        self._cancel()
        self.path = path
        if doc_id is not None:
            self.doc_id = doc_id
        elif path is not None:
            self.doc_id = self.store.doc_id_for_path(path)
        else:
            self.doc_id = self.store.new_untitled_id()
        self.saved_serial = self.serial
        self.recovered_serial = None
        self.pending_since = None
        self.last_snapshot_at = None

    def notify_changed(self):
        self.serial += 1
        self.last_change_at = self.clock()
        if self.pending_since is None and not self._closed:
            self.pending_since = self.clock()
            self._schedule(self.interval)

    def mark_recovered_current(self):
        """The recovery copy on disk already equals the buffer (used right
        after restoring it)."""
        self.recovered_serial = self.serial
        self.pending_since = None
        self._cancel()

    def mark_saved(self, serial, path=None):
        """The text of ``serial`` is now safely in the real file."""
        old_id = self.doc_id
        if path is not None and path != self.path:
            # Save As (or first save): from now on the copy is keyed by path.
            self.path = path
            self.doc_id = self.store.doc_id_for_path(path)
        self.saved_serial = serial
        recovered = self.recovered_serial
        if self.in_flight and self.inflight_serial is not None:
            # A copy being written right now counts as the latest copy.
            recovered = max(recovered or 0, self.inflight_serial)
        ids = {old_id, self.doc_id}
        if recovered is None or recovered <= serial:
            for doc_id in ids:
                self._submit(self.store.discard, doc_id)
            self.recovered_serial = None
        elif old_id != self.doc_id:
            # A newer recovery copy exists under the old id: carry the
            # protection over by writing the current text under the new id.
            self.recovered_serial = None
            self._submit(self.store.discard, old_id)
        if self.serial == serial:
            self.pending_since = None
            self._cancel()
        elif self.pending_since is None:
            self.pending_since = self.clock()
            self._schedule(self.interval)

    def archive_current(self):
        """The user discarded the changes: the real file is not touched,
        and the discarded text is still kept in the snapshot history (so a
        wrong click is never a loss). The latest copy is removed so it is
        not offered again."""
        self._cancel()
        self.pending_since = None
        self.recovered_serial = None
        text = self.get_text()
        return self._submit(self._archive_job, self.doc_id, text,
                            self.wallclock())

    def keep_snapshot_now(self):
        """Add the current text to the history right away (e.g. before the
        buffer is replaced by a reload)."""
        text = self.get_text()
        return self._submit(self.store.write_snapshot, self.doc_id, text,
                            self.wallclock())

    def _archive_job(self, doc_id, text, wall):
        if text:
            self.store.write_snapshot(doc_id, text, wall)
        self.store.discard(doc_id)

    # writing -------------------------------------------------------------

    def poll(self):
        """Write a recovery copy if one is due. Returns True if a write was
        started."""
        if self._closed:
            return False
        if not self.has_unprotected_changes:
            self.pending_since = None
            return False
        now = self.clock()
        if self.pending_since is None:
            self.pending_since = now
        due_in = self.pending_since + self.interval - now
        if self.in_flight:
            self._schedule(1)
            return False
        if due_in > 0:
            self._schedule(due_in)
            return False
        # Taking the text can cost tens of ms on a big, heavily tagged
        # buffer (see the module notes); prefer a pause in the typing, but
        # never wait more than TYPING_GRACE extra seconds for one.
        if (self.last_change_at is not None
                and now - self.last_change_at < TYPING_PAUSE
                and due_in > -TYPING_GRACE):
            self._schedule(TYPING_PAUSE)
            return False
        return self._start_write(now)

    def flush(self):
        """Write now if there are unprotected changes (e.g. before a close
        dialog, in case the session dies while it is shown)."""
        if self._closed or not self.has_unprotected_changes:
            return False
        if self.in_flight:
            self._schedule(1)
            return False
        return self._start_write(self.clock())

    def _start_write(self, now):
        started = time.perf_counter()
        text = self.get_text()       # the only main-thread cost
        serial = self.serial
        take_snapshot = (self.last_snapshot_at is None or
                         now - self.last_snapshot_at >= self.snapshot_interval)
        if take_snapshot:
            self.last_snapshot_at = now
        self.in_flight = True
        self.inflight_serial = serial
        self.pending_since = None
        args = (self.doc_id, text, self.path, take_snapshot, self.wallclock())
        self.last_write_seconds = time.perf_counter() - started
        future = self.executor.submit(self._write_job, *args)
        future.add_done_callback(
            lambda fut: self.post(self._write_done, fut, serial, now))
        return True

    def _write_job(self, doc_id, text, path, take_snapshot, wall):
        self.store.write(doc_id, text, path, wall)
        if take_snapshot:
            self.store.write_snapshot(doc_id, text, wall)
        return doc_id

    def _write_done(self, future, serial, started_at):
        self.in_flight = False
        self.inflight_serial = None
        error = future.exception()
        if error is not None:
            LOGGER.warning("recovery copy failed: %s", error)
            if self.pending_since is None:
                self.pending_since = started_at
            if not self._closed:
                self._schedule(self.interval)
            if self.on_error is not None and not self.error_reported:
                self.error_reported = True
                self.on_error(str(error))
            return False
        self.error_reported = False
        written_id = future.result()
        # If a save of a newer text finished meanwhile, mark_saved already
        # queued the removal of this copy (after it, on the same worker).
        if (written_id == self.doc_id and serial > self.saved_serial
                and (self.recovered_serial is None
                     or serial > self.recovered_serial)):
            self.recovered_serial = serial
        if self.has_unprotected_changes and self.pending_since is None:
            # Typing went on while the copy was written.
            self.pending_since = started_at
            if not self._closed:
                self._schedule(max(0, started_at + self.interval
                                   - self.clock()))
        if self.on_written is not None:
            self.on_written(written_id, serial)
        return False

    def submit(self, func, *args):
        """Run a store operation on the recovery worker, after every write
        already queued. Never waits."""
        return self._submit(func, *args)

    def _submit(self, func, *args):
        future = self.executor.submit(func, *args)

        def report(fut):
            if fut.exception() is not None:
                LOGGER.warning("recovery maintenance failed: %s",
                               fut.exception())
        future.add_done_callback(report)
        return future

    # timers --------------------------------------------------------------

    def _schedule(self, seconds):
        if self.timer is None or self._closed:
            return
        self._cancel()
        self._timer_handle = self.timer(max(0, seconds), self._on_timer)

    def _on_timer(self):
        self._timer_handle = None
        self.poll()
        return False

    def _cancel(self):
        if self._timer_handle is not None and self.cancel_timer is not None:
            self.cancel_timer(self._timer_handle)
        self._timer_handle = None

    def shutdown(self):
        """Stop timers. Writes already queued still complete; nothing waits
        for them."""
        self._cancel()
        self._closed = True


def glib_timer(seconds, func):
    """Timer for RecoveryManager using the GLib main loop."""
    from gi.repository import GLib
    if seconds >= 1 and float(seconds).is_integer():
        return GLib.timeout_add_seconds(int(seconds), func)
    return GLib.timeout_add(int(seconds * 1000), func)


def glib_cancel(handle):
    from gi.repository import GLib
    GLib.source_remove(handle)


def glib_post(func, *args):
    """Run ``func`` on the main thread soon.

    Priority DEFAULT, not the usual DEFAULT_IDLE: GtkTextView validates the
    layout of a big buffer in idle callbacks at a higher priority (~125),
    which would starve a DEFAULT_IDLE (200) callback for a long time."""
    from gi.repository import GLib
    GLib.idle_add(func, *args, priority=GLib.PRIORITY_DEFAULT)
