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
priority: the young generations as soon as Python would have, in the same
proportion; the oldest one (the only collection that walks every object)
when it is due and nobody has typed for QUIET_S seconds. Reference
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
# The oldest generation (a walk over every tracked object, the only one
# that can be long) waits until nobody has typed for this long.
QUIET_S = 2.0
# ... but not longer than this after it became due (endless typing).
MAX_DEFER_S = 60.0

_source = None
_young = 0
_middle = 0
_old_due = False
_old_due_since = 0.0
_last_activity = 0.0
_started = None
# Per generation: [collections, total ms, longest ms].
pauses = {0: [0, 0.0, 0.0], 1: [0, 0.0, 0.0], 2: [0, 0.0, 0.0]}


def note_activity():
    """Typing or editing happened (cheap; called per buffer change)."""
    global _last_activity  # pylint: disable=global-statement
    _last_activity = time.monotonic()


def _on_gc(phase, info):
    global _started  # pylint: disable=global-statement
    if phase == "start":
        _started = time.perf_counter()
    elif _started is not None:
        ms = (time.perf_counter() - _started) * 1000
        _started = None
        entry = pauses[info["generation"]]
        entry[0] += 1
        entry[1] += ms
        entry[2] = max(entry[2], ms)
        if ms > 50:
            LOGGER.debug("garbage collection (generation %d) took %.0f ms",
                         info["generation"], ms)


def pause_stats():
    """{generation: {"count", "total_ms", "max_ms"}} since install()."""
    return {g: {"count": c, "total_ms": round(t, 2), "max_ms": round(m, 2)}
            for g, (c, t, m) in pauses.items()}


def _collect():
    global _young, _middle, _old_due, _old_due_since  # pylint: disable=global-statement
    now = time.monotonic()
    if _old_due and (now - _last_activity >= QUIET_S or now - _old_due_since >= MAX_DEFER_S):
        _old_due = False
        gc.collect(2)
        return GLib.SOURCE_CONTINUE
    t0, t1, t2 = gc.get_threshold()
    if gc.get_count()[0] < max(t0, 1):
        return GLib.SOURCE_CONTINUE
    generation = 0
    _young += 1
    if _young >= t1:
        _young = 0
        _middle += 1
        generation = 1
        if _middle >= max(t2, 1):
            _middle = 0
            if not _old_due:
                _old_due = True
                _old_due_since = now
    gc.collect(generation)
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
