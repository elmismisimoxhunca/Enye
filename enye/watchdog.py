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
"""Main-loop stall recorder.

Design
------
* Heartbeat: a GLib timeout on the main context (every ``HEARTBEAT_MS``) that
  stores ``time.monotonic()`` in an attribute. That is all the main thread
  does, plus one comparison: when the gap since the previous beat exceeds the
  threshold, it appends an "end" record (exact duration) to a deque.
* Watcher: a daemon thread that wakes every ``WATCH_MS``. When the last
  beat is older than the threshold it records a "start" event with the main
  thread's Python stack (``sys._current_frames()``) and cheap native info from
  /proc (thread state, wchan, current syscall), and keeps sampling every
  ``RESAMPLE_S`` while the stall lasts (up to ``MAX_SAMPLES``).
* All file I/O happens in the watcher thread, never in the main thread.
  The log is ``$XDG_STATE_HOME/enye/stalls.log`` (``ENYE_STALL_LOG``
  overrides), capped at ``MAX_LOG_BYTES`` and rotated to ``stalls.log.1``.
  At most ``RATE_LIMIT`` stalls are written per minute; the rest are counted
  and the count is written with the next record.

Limits
------
The watcher needs the GIL to read the Python stack. PyGObject releases the GIL
around every C call and CPython switches threads every 5 ms in pure Python,
so in practice it gets it, but a C extension that holds the GIL for the whole
stall (for example one huge ``regex`` match) delays detection until it returns;
the end record (written by the main thread's heartbeat) still has the exact
duration.

Environment
-----------
``ENYE_WATCHDOG=0``           disable the recorder.
``ENYE_STALL_LOG=/path``      log to this file instead.
``ENYE_STALL_THRESHOLD_MS=N`` threshold (default 250).
``ENYE_STALL_PY_SPY=/path/to/py-spy`` (debugging, off by default) also
                              record the main thread's native stack with
                              ``py-spy dump --native`` at the start of
                              each stall (needs ptrace permission; costs
                              ~0.5 s of the watcher thread, never the main
                              thread's time).

Tests use ``get_recorder().events`` (in-process) or the log file.
"""

import collections
import datetime
import json
import logging
import os
import subprocess
import sys
import threading
import time
import traceback

from gi.repository import GLib

LOGGER = logging.getLogger('enye')

HEARTBEAT_MS = 50
WATCH_MS = 100           # watcher thread period (detection granularity)
DEFAULT_THRESHOLD_MS = 250
RESAMPLE_S = 1.0
MAX_SAMPLES = 5
MAX_LOG_BYTES = 512 * 1024
RATE_LIMIT = 10          # stall records per minute written to the log
MAX_EVENTS = 200         # kept in memory for get_recorder().events

_recorder = None


def default_log_path():
    if os.environ.get("ENYE_STALL_LOG"):
        return os.environ["ENYE_STALL_LOG"]
    return os.path.join(GLib.get_user_state_dir(), "enye", "stalls.log")


def _read_proc(tid, name):
    try:
        with open(f"/proc/self/task/{tid}/{name}", "r", encoding="ascii",
                  errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def native_info(tid):
    """Cheap native state of thread ``tid``: scheduler state, the kernel
    function it sleeps in and the syscall it is in (if any)."""
    info = {}
    stat = _read_proc(tid, "stat")
    if stat:
        # Field 3 (after the parenthesised comm) is the state: R, S, D...
        info["state"] = stat.rsplit(")", 1)[-1].split()[0]
    wchan = _read_proc(tid, "wchan")
    if wchan:
        info["wchan"] = wchan
    syscall = _read_proc(tid, "syscall")
    if syscall:
        info["syscall"] = syscall.split()[0]
    return info


class StallRecorder:

    def __init__(self, threshold_ms=None, log_path=None):
        if threshold_ms is None:
            try:
                threshold_ms = int(os.environ.get("ENYE_STALL_THRESHOLD_MS",
                                                  DEFAULT_THRESHOLD_MS))
            except ValueError:
                threshold_ms = DEFAULT_THRESHOLD_MS
        self.threshold = threshold_ms / 1000
        self.log_path = log_path or default_log_path()

        self.events = collections.deque(maxlen=MAX_EVENTS)
        self._pending = collections.deque()     # appended by the main thread
        self._last_beat = time.monotonic()
        self._source_id = None
        self._thread = None
        self._stop = threading.Event()
        self._main_thread = threading.main_thread()
        self._stall_id = 0
        self._log_times = collections.deque()
        self._suppressed = 0
        self.beats = 0

    # ---- main thread -----------------------------------------------------

    def start(self):
        if self._source_id is not None:
            return
        self._last_beat = time.monotonic()
        self._source_id = GLib.timeout_add(HEARTBEAT_MS, self._beat)
        self._stop.clear()
        self._thread = threading.Thread(target=self._watch, name="enye-watchdog",
                                        daemon=True)
        self._thread.start()

    def stop(self):
        if self._source_id is not None:
            GLib.source_remove(self._source_id)
            self._source_id = None
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            # The watcher wakes every WATCH_MS; this waits at most that.
            self._thread.join(timeout=1)
        self._thread = None

    def _beat(self):
        now = time.monotonic()
        gap = now - self._last_beat
        self._last_beat = now
        self.beats += 1
        if gap > self.threshold + HEARTBEAT_MS / 1000:
            # Exact duration of the stall: the gap minus the expected interval.
            self._pending.append((now, gap - HEARTBEAT_MS / 1000))
        return GLib.SOURCE_CONTINUE

    # ---- watcher thread --------------------------------------------------

    def _watch(self):
        interval = HEARTBEAT_MS / 1000
        period = WATCH_MS / 1000
        in_stall = False
        stall_beat = None
        samples = 0
        next_sample = 0
        while not self._stop.wait(period):
            try:
                now = time.monotonic()
                last = self._last_beat
                # Stall ends reported by the main thread.
                while self._pending:
                    end_time, duration = self._pending.popleft()
                    if in_stall:
                        self._end_stall(duration)
                        in_stall = False
                    else:
                        # Too short for the watcher to catch it in the act.
                        self._stall_id += 1
                        self._record({"event": "stall", "id": self._stall_id,
                                      "duration_ms": round(duration * 1000),
                                      "note": "ended before a stack was sampled"})
                if in_stall and last != stall_beat:
                    # The main loop has moved on but the end record is not
                    # queued yet (it is appended in the same beat); next loop.
                    continue
                late = now - last - interval
                if not in_stall and late > self.threshold:
                    in_stall = True
                    stall_beat = last
                    samples = 1
                    next_sample = now + RESAMPLE_S
                    self._stall_id += 1
                    self._record(self._sample("stall-start", late))
                elif in_stall and samples < MAX_SAMPLES and now >= next_sample:
                    samples += 1
                    next_sample = now + RESAMPLE_S
                    self._record(self._sample("stall-sample", late))
            except Exception:  # pylint: disable=broad-except
                LOGGER.exception("stall recorder")

    def _end_stall(self, duration):
        self._record({"event": "stall-end", "id": self._stall_id,
                      "duration_ms": round(duration * 1000)})

    def _sample(self, kind, late):
        frame = sys._current_frames().get(self._main_thread.ident)
        stack = traceback.format_stack(frame) if frame is not None else []
        del frame
        event = {"event": kind, "id": self._stall_id,
                 "elapsed_ms": round(late * 1000),
                 "stack": [line.rstrip("\n") for line in stack],
                 "native": native_info(self._main_thread.native_id)}
        py_spy = os.environ.get("ENYE_STALL_PY_SPY")
        if py_spy and kind == "stall-start":
            event["native_stack"] = self._native_stack(py_spy)
        return event

    def _native_stack(self, py_spy):
        try:
            out = subprocess.run([py_spy, "dump", "--native", "--pid", str(os.getpid())],
                                 stdin=subprocess.DEVNULL, capture_output=True,
                                 text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError) as e:
            return [str(e)]
        # Keep only the main thread's block.
        lines, keep = [], False
        for line in out.splitlines():
            if line.startswith("Thread "):
                keep = "%d" % self._main_thread.native_id in line or \
                    "0x%x" % self._main_thread.ident in line.lower()
            if keep:
                lines.append(line)
        return lines or out.splitlines()

    def _record(self, event):
        event["time"] = datetime.datetime.now().isoformat(timespec="milliseconds")
        event["pid"] = os.getpid()
        self.events.append(event)
        if event["event"] == "stall-end":
            LOGGER.warning("Main loop stalled for %d ms", event["duration_ms"])
        self._write(event)

    def _write(self, event):
        now = time.monotonic()
        if event["event"] in ("stall-start", "stall"):
            while self._log_times and now - self._log_times[0] > 60:
                self._log_times.popleft()
            if len(self._log_times) >= RATE_LIMIT:
                self._suppressed += 1
                self._skip_id = event["id"]
                return
            self._log_times.append(now)
        elif getattr(self, "_skip_id", None) == event["id"]:
            return      # samples and end of a suppressed stall
        if self._suppressed:
            event = dict(event, suppressed_before=self._suppressed)
            self._suppressed = 0
        line = json.dumps(event, ensure_ascii=False) + "\n"
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            try:
                if os.path.getsize(self.log_path) + len(line) > MAX_LOG_BYTES:
                    os.replace(self.log_path, self.log_path + ".1")
            except FileNotFoundError:
                pass
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError as e:
            LOGGER.debug("Can not write the stall log: %s", e)


def start():
    """Start the process-wide recorder (idempotent). Returns it, or None
    when disabled with ENYE_WATCHDOG=0."""
    global _recorder
    if os.environ.get("ENYE_WATCHDOG", "1") == "0":
        return None
    if _recorder is None:
        _recorder = StallRecorder()
    _recorder.start()
    return _recorder


def stop():
    if _recorder is not None:
        _recorder.stop()


def get_recorder():
    return _recorder
