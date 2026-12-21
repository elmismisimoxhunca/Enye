# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
"""enye.gc_policy: worker threads never run the cyclic garbage collector;
the main loop does, and cycles are still freed."""

import gc
import sys
import threading
import time
import weakref
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gi.repository import GLib  # noqa: E402
from enye import gc_policy  # noqa: E402


class Node:
    pass


def test_collections_happen_on_the_main_loop_only():
    seen = []

    def on_gc(phase, info):
        if phase == "start":
            seen.append(threading.current_thread() is threading.main_thread())
    gc.callbacks.append(on_gc)
    gc_policy.install()
    try:
        assert not gc.isenabled()

        def worker():
            for _ in range(200_000):        # far past the young threshold
                a = Node()
                a.self = a
        t = threading.Thread(target=worker)
        t.start()
        t.join()
        assert seen == [], "a worker thread ran the garbage collector"
        probe = Node()
        probe.self = probe
        ref = weakref.ref(probe)
        del probe
        # The worker left far more than a young generation of cycles: the
        # main loop's pump collects them (and the probe) within a few ticks.
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + 5
        while ref() is not None and time.monotonic() < deadline:
            ctx.iteration(False)
            time.sleep(0.01)
        assert ref() is None, "the cycle was never collected"
        assert seen and all(seen), "collections must run on the main thread"
    finally:
        gc.callbacks.remove(on_gc)
        gc_policy.uninstall()


def test_oldest_generation_waits_for_a_pause_in_typing():
    gc_policy.install()
    try:
        gc_policy._old_due = True
        gc_policy._old_due_since = time.monotonic()
        before = gc_policy.pause_stats()[2]["count"]
        gc_policy.note_activity()
        gc_policy._collect()
        assert gc_policy.pause_stats()[2]["count"] == before, "ran while typing"
        gc_policy._last_activity -= gc_policy.QUIET_S + 0.1
        gc_policy._collect()
        assert gc_policy.pause_stats()[2]["count"] == before + 1
        # Endless typing: it runs anyway once it has waited MAX_DEFER_S.
        gc_policy._old_due = True
        gc_policy._old_due_since = time.monotonic() - gc_policy.MAX_DEFER_S - 1
        gc_policy.note_activity()
        gc_policy._collect()
        assert gc_policy.pause_stats()[2]["count"] == before + 2
        st = gc_policy.pause_stats()
        assert st[2]["max_ms"] > 0 and st[2]["total_ms"] >= st[2]["max_ms"]
    finally:
        gc_policy.uninstall()
