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
# END LICENSE

"""Python's cyclic garbage collector runs only on the main thread.

Python starts a collection in whichever thread happens to allocate when a
threshold is reached: often one of Enye's workers (statistics, spelling,
preview conversion, saving). Closed windows are freed through reference
cycles (see connections.py), so such a collection can drop the last
reference to GTK objects and finalize them outside the main thread, which
GTK does not support: the test process aborted that way, in the
statistics worker, during "Garbage-collecting".

So automatic collection is off, and the main loop collects instead, at low
priority: the youngest generation as soon as Python would have; the older
ones in the same proportion, but at the next gap in typing (GAP_S), so
the longer collections do not land between keystrokes (FORCE_AFTER_S if
no gap ever comes). Reference
counting still frees everything that is not in a cycle immediately, in
any thread.
"""

import gc
import logging
import os
import time

from gi.repository import GLib

LOGGER = logging.getLogger('enye')

INTERVAL_MS = 250
# The older generations wait for a gap in typing: generation 1 (which can
# finalize closed documents' widgets) for GAP_S[1] without a text change,
# generation 2 (a walk over every tracked object) for GAP_S[2]. A 0.4 s gap
# for generation 1 was tried: on a 1 MB document it took up to 6.4 ms,
# over the 5 ms allowed within 2 s of typing...
GAP_S = {1: 2.0, 2: 2.0}
# ... and run anyway when no gap came this long after they became due,
FORCE_AFTER_S = {0: 10.0, 1: 60.0, 2: 600.0}
# though never right after a keystroke (the next one is likely queued).
KEY_GUARD_S = 0.05
# Within GAP_S[1] of typing, the youngest generation is collected only
# while it is this small (about 2 ms); a larger one (a burst of allocations
# from a preview or a statistics update) waits for the gap too, at most
# FORCE_AFTER_S[0].
YOUNG_WHILE_TYPING = 20000
# Text changes up to this size count as typing (a keystroke, a word
# deleted, a small paste); loading a document does not.
TYPING_CHARS = 1024
# Pause accounting: "editing" = started within this long of a text change;
# "near a keystroke" = within NEAR_S (what a user could feel).
EDITING_S = 2.0
NEAR_S = 0.5

_source = None
_young = 0
_middle = 0
_due = {1: None, 2: None}     # generation -> monotonic time it became due
_young_waiting_since = None
_last_activity = 0.0
_started = None
_started_since_edit = None
# Per generation: [collections, total ms, longest ms, collections while
# editing, longest while editing, longest near a keystroke].
pauses = {g: [0, 0.0, 0.0, 0, 0.0, 0.0] for g in (0, 1, 2)}


def note_activity():
    """Typing or editing happened (cheap; called per buffer change)."""
    global _last_activity  # pylint: disable=global-statement
    _last_activity = time.monotonic()


def _on_gc(phase, info):
    global _started, _started_since_edit  # pylint: disable=global-statement
    if phase == "start":
        _started = time.perf_counter()
        _started_since_edit = time.monotonic() - _last_activity
    elif _started is not None:
        ms = (time.perf_counter() - _started) * 1000
        _started = None
        entry = pauses[info["generation"]]
        entry[0] += 1
        entry[1] += ms
        entry[2] = max(entry[2], ms)
        if _started_since_edit < EDITING_S:
            entry[3] += 1
            entry[4] = max(entry[4], ms)
        if _started_since_edit < NEAR_S:
            entry[5] = max(entry[5], ms)
        if ms > 50:
            LOGGER.debug("garbage collection (generation %d) took %.0f ms",
                         info["generation"], ms)


def pause_stats():
    """{generation: {count, total_ms, max_ms, editing_count, editing_max_ms,
    near_key_max_ms}} since start (see EDITING_S, NEAR_S)."""
    return {g: {"count": e[0], "total_ms": round(e[1], 2), "max_ms": round(e[2], 2),
                "editing_count": e[3], "editing_max_ms": round(e[4], 2),
                "near_key_max_ms": round(e[5], 2)}
            for g, e in pauses.items()}


def _run_due(now):
    """Run the oldest due generation if typing allows; True if one ran."""
    idle = now - _last_activity
    for generation in (2, 1):
        since = _due[generation]
        if since is None:
            continue
        if idle >= GAP_S[generation] or (
                now - since >= FORCE_AFTER_S[generation] and idle >= KEY_GUARD_S):
            _due[generation] = None
            if generation == 2:
                _due[1] = None          # a full collection covers generation 1
            gc.collect(generation)
            return True
    return False


def _collect():
    global _young, _middle, _young_waiting_since  # pylint: disable=global-statement
    now = time.monotonic()
    if _run_due(now):
        return GLib.SOURCE_CONTINUE
    t0, t1, t2 = gc.get_threshold()
    count = gc.get_count()[0]
    if count < max(t0, 1):
        return GLib.SOURCE_CONTINUE
    idle = now - _last_activity
    if count > YOUNG_WHILE_TYPING and idle < GAP_S[1]:
        if _young_waiting_since is None:
            _young_waiting_since = now
        if now - _young_waiting_since < FORCE_AFTER_S[0] or idle < KEY_GUARD_S:
            return GLib.SOURCE_CONTINUE
    _young_waiting_since = None
    _young += 1
    if _young >= max(t1, 1):
        _young = 0
        _middle += 1
        older = 1
        if _middle >= max(t2, 1):
            _middle = 0
            older = 2
        if _due[older] is None:
            _due[older] = now
    gc.collect(0)
    return GLib.SOURCE_CONTINUE


def install():
    """Collect on the main loop only (idempotent). Call on the main thread."""
    global _source  # pylint: disable=global-statement
    if _source is not None:
        return
    if os.environ.get("ENYE_GC_POLICY") == "0":   # A/B measurements only
        return
    gc.disable()
    if _on_gc not in gc.callbacks:
        gc.callbacks.append(_on_gc)
    _source = GLib.timeout_add(INTERVAL_MS, _collect, priority=GLib.PRIORITY_LOW)


def uninstall():
    global _source  # pylint: disable=global-statement
    if _source is not None:
        GLib.source_remove(_source)
        _source = None
    if _on_gc in gc.callbacks:
        gc.callbacks.remove(_on_gc)
    gc.enable()
