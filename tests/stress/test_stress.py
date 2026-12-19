"""Stress: sustained load must never freeze the editor.

Pass criteria for every test: no main-loop stall longer than 250 ms (as
seen by the 10 ms heartbeat), no hang/deadlock, the scenario completes.
A stall report includes the main thread's stack samples and the kernel
wait channels (e.g. pipe_write in both processes = pipe deadlock).
"""

import pytest

from enye_harness import scenarios

pytestmark = [pytest.mark.gui, pytest.mark.stress]

STALL_MS = 250


def check(res, name, record):
    record(name, res)
    assert not res.hang, f"HANG/DEADLOCK\n{res.describe()}"
    assert res.ok, res.describe()
    worst = res.max_stall_ms()
    assert worst <= STALL_MS, (f"main loop stalled {worst:.0f} ms (> {STALL_MS})\n"
                               + res.describe())


@pytest.mark.parametrize("doc", ["tables-140k", "mixed-1m"])
def test_fast_typing_40_keys_per_second(doc, editor, corpus, record, stress_seconds):
    res = editor.run(scenarios.stress_typing, corpus[doc],
                     params={"cps": 40, "seconds": stress_seconds, "where": "middle"},
                     timeout=stress_seconds * 4 + 240, hang_s=30)
    check(res, f"stress typing 40/s {doc}", record)
    late = res.action("stress_key").get("late_ms", {})
    assert late.get("max", 0) <= STALL_MS, res.describe()


@pytest.mark.parametrize("doc", ["tables-140k", "mixed-1m"])
def test_key_repeat_backspace(doc, editor, corpus, record):
    res = editor.run(scenarios.backspace_repeat, corpus[doc],
                     params={"count": 300, "cps": 33}, timeout=300, hang_s=30)
    check(res, f"stress backspace repeat {doc}", record)


def test_paste_500k_and_undo(editor, corpus, record):
    res = editor.run(scenarios.paste_undo, corpus["mixed-35k"],
                     params={"kb": 500}, timeout=600, hang_s=60)
    record("stress paste 500KB + undo", res)
    assert not res.hang, f"HANG/DEADLOCK\n{res.describe()}"
    assert res.ok, res.describe()
    assert res.custom.get("undo_restored"), res.describe()
    assert res.custom.get("redo_restored"), res.describe()
    worst = res.max_stall_ms()
    assert worst <= STALL_MS, (f"main loop stalled {worst:.0f} ms (> {STALL_MS})\n"
                               + res.describe())


@pytest.mark.parametrize("doc", ["tables-140k", "mixed-1m"])
def test_rapid_cursor_jumps(doc, editor, corpus, record):
    res = editor.run(scenarios.cursor_jumps, corpus[doc],
                     params={"jumps": 300, "rate": 30}, timeout=300, hang_s=30)
    check(res, f"stress cursor jumps {doc}", record)
