"""Helpers for scenarios: they run *inside* the editor process.

    from enye_harness import inapp

    mark = inapp.stall_mark()
    ...                                   # do something
    s.record("events", inapp.stalls_since(mark))

``stall_mark``/``stalls_since`` read Enye's own stall recorder
(``enye.watchdog``, the oracle of the watchdog and spell tests); on a target
without one they return 0 / []. Use ``result.app_stalls`` from the test
side for the whole run.

Nothing here imports pytest or Gtk at import time.
"""

import os
import sys

from . import procfs


def _recorder():
    for name, mod in list(sys.modules.items()):
        if name.endswith(".watchdog") and hasattr(mod, "get_recorder") \
                and name.split(".")[0] in ("enye", "apostrophe"):
            return mod.get_recorder()
    return None


def stall_mark():
    """Position in the stall recorder's event list (see ``stalls_since``)."""
    rec = _recorder()
    return len(rec.events) if rec else 0


def stalls_since(mark):
    """Stall recorder events (stall-start / stall-sample / stall-end ...)
    recorded after ``mark = stall_mark()``."""
    rec = _recorder()
    return list(rec.events)[mark:] if rec else []


def recorder_total():
    """Number of events the stall recorder has seen (None: no recorder)."""
    rec = _recorder()
    return len(rec.events) if rec else None


def recorder_beats():
    rec = _recorder()
    return rec.beats if rec else 0


def stall_durations(events, min_ms=0):
    """Durations (ms) of the finished stalls in *events* longer than *min_ms*."""
    return [e["duration_ms"] for e in events
            if e.get("event") in ("stall-end", "stall") and "duration_ms" in e
            and e["duration_ms"] > min_ms]


def wait_until(cond, timeout, step=0.05):
    """``ok = yield from wait_until(cond, timeout_s)``: poll *cond* every
    *step* seconds; True if it became true, False on timeout (no exception,
    unlike ``s.until``)."""
    waited = 0.0
    while not cond():
        if waited >= timeout:
            return False
        yield step
        waited += step
    return True


def type_text(window, text, interval):
    """Insert *text* at the cursor one character per user action, waiting
    *interval* seconds between characters (no pacing correction: use
    ``s.type`` for measured typing)."""
    buf = window.textview.get_buffer()
    for ch in text:
        buf.begin_user_action()
        buf.insert_at_cursor(ch)
        buf.end_user_action()
        yield interval


def doc_loaded(window, min_chars):
    return window.textview.get_buffer().get_char_count() >= min_chars


def tagged_processes():
    """(pid, comm) of every live process of this run (the editor and
    everything it spawned, wherever it was reparented), found by the
    run's ENYE_TEST_TAG."""
    out = []
    for pid in procfs.tagged(os.environ.get("ENYE_TEST_TAG")):
        try:
            st = procfs.stat(pid)
        except (OSError, ValueError, IndexError):
            continue
        if st["state"] != "Z":
            out.append((pid, st["comm"]))
    return out
