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


def _count(gen):
    return gc_policy.pause_stats()[gen]["count"]


def test_older_generations_wait_for_a_gap_in_typing():
    gc_policy.install()
    try:
        now = time.monotonic()
        # Generation 1 is due: not while typing, yes after a gap.
        gc_policy._due = {1: now, 2: None}
        before = _count(1)
        gc_policy.note_activity()
        gc_policy._collect()
        assert _count(1) == before, "generation 1 ran between keystrokes"
        gc_policy._last_activity -= gc_policy.GAP_S[1] + 0.05
        gc_policy._collect()
        assert _count(1) == before + 1
        # Generation 2: not in a short gap, yes after GAP_S[2].
        gc_policy._due = {1: None, 2: time.monotonic()}
        before2 = _count(2)
        gc_policy._last_activity = time.monotonic() - 0.3
        gc_policy._collect()
        assert _count(2) == before2, "generation 2 ran in a short gap"
        gc_policy._last_activity = time.monotonic() - gc_policy.GAP_S[2] - 0.05
        gc_policy._collect()
        assert _count(2) == before2 + 1
        # Endless typing: forced after FORCE_AFTER_S, but never right after
        # a keystroke.
        gc_policy._due = {1: None, 2: time.monotonic() - gc_policy.FORCE_AFTER_S[2] - 1}
        gc_policy.note_activity()
        gc_policy._collect()
        assert _count(2) == before2 + 1, "forced right after a keystroke"
        gc_policy._last_activity -= gc_policy.KEY_GUARD_S + 0.01
        gc_policy._collect()
        assert _count(2) == before2 + 2
        st = gc_policy.pause_stats()[2]
        assert st["editing_count"] >= 1 and st["near_key_max_ms"] > 0
        assert st["total_ms"] >= st["max_ms"] > 0
    finally:
        gc_policy.uninstall()


def test_a_large_young_generation_waits_for_a_gap():
    gc_policy.install()
    keep = []
    try:
        before = _count(0)
        keep = [Node() for _ in range(gc_policy.YOUNG_WHILE_TYPING + 5000)]
        gc_policy.note_activity()
        gc_policy._collect()
        assert _count(0) == before, "a large young generation was collected while typing"
        gc_policy._last_activity -= gc_policy.GAP_S[1] + 0.05
        gc_policy._collect()
        assert _count(0) == before + 1
    finally:
        del keep
        gc_policy.uninstall()
