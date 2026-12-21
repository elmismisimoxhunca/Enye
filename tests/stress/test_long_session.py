"""Long mixed session: resource use must stay flat.

About 20 minutes (--long-minutes) of typing bursts, pauses, backspaces,
jumps, scrolling, paste+undo and preview toggles on a 75 KB prose
document. A 3-minute variant runs in the 'full' tier and in CI.

Pass criteria:
  * no hang, no stall > 1 s;
  * memory, the editor process and the preview's web processes apart:
    - editor: slope over the last third < 2 MB/min, and growth after the
      first minute (warm-up of caches) < MAIN_MB_PER_MIN_TYPING per minute
      of session: the document grows while it is typed into (about 15 000
      characters in 20 minutes), and with it the undo history and caches;
    - web processes: they go up and down (WebKit frees memory only under
      pressure; Enye sets its own limit), so they must stay bounded: the
      second half's peak at most 15% + 20 MB over the first half's;
  * CPU % of the last quarter <= CPU % of the first quarter * 1.5 + 5
    (work per minute doesn't grow as the session goes on);
  * garbage collection (on the main loop, enye/gc_policy.py): under 5 ms
    within 2 s of a text change, under 100 ms otherwise.
"""

import sys

import pytest

from enye_harness import scenarios

RSS_MB_PER_MIN = 2.0
MAIN_MB_PER_MIN_TYPING = 1.5


def run_session(editor, corpus, record, minutes, name):
    res = editor.run(scenarios.mixed_session, corpus["prose-75k"],
                     params={"minutes": minutes, "preview": True, "seed": 7},
                     timeout=minutes * 60 * 2 + 300, hang_s=60)
    record(name, res)
    assert not res.hang, res.describe()
    assert res.ok, res.describe()
    tr = res.trend()
    assert tr, "no resource samples"
    assert res.max_stall_ms() <= 1000, res.describe()
    print(f"\n  {name}: gc pauses {res.gc_pauses}", file=sys.stderr)
    print("\n  " + res.gc_pause_summary(), file=sys.stderr)
    assert not res.gc_pause_problems(), res.gc_pause_problems()
    print(f"\n  {name}: memory {tr}", file=sys.stderr)
    assert tr["main_mb_per_min_last_third"] < RSS_MB_PER_MIN, (
        f"editor memory grows: {tr}\n{res.describe()}")
    budget = MAIN_MB_PER_MIN_TYPING * max(minutes - 1, 1)
    assert tr["main_mb_growth_after_warmup"] < budget, (
        f"editor memory grew {tr['main_mb_growth_after_warmup']} MB after warm-up, "
        f"more than {budget:.0f} MB: {tr}\n{res.describe()}")
    assert tr["children_mb_max_second_half"] <= tr["children_mb_max_first_half"] * 1.15 + 20, (
        f"web processes keep growing: {tr}\n{res.describe()}")
    assert tr["cpu_pct_last_quarter"] <= tr["cpu_pct_first_quarter"] * 1.5 + 5, (
        f"CPU per minute grows: {tr}\n{res.describe()}")
    return res


@pytest.mark.gui
@pytest.mark.long
def test_long_session(editor, corpus, record, long_minutes):
    run_session(editor, corpus, record, long_minutes, f"long session {long_minutes} min")


@pytest.mark.gui
@pytest.mark.stress
def test_short_session(editor, corpus, record):
    run_session(editor, corpus, record, 3, "session 3 min (CI variant)")


@pytest.mark.gui
@pytest.mark.stress
def test_gc_pauses_big_document(editor, corpus, record):
    """A 1 MB document, preview on, typing with pauses: the collections the
    main loop runs stay short (gc_policy.py)."""
    res = editor.run(scenarios.mixed_session, corpus["mixed-1m"],
                     params={"minutes": 2, "preview": True, "seed": 11},
                     timeout=900, hang_s=60)
    record("gc pauses, 1 MB document", res)
    assert not res.hang, res.describe()
    assert res.ok, res.describe()
    print(f"\n  1 MB: gc pauses {res.gc_pauses}", file=sys.stderr)
    print("\n  " + res.gc_pause_summary(), file=sys.stderr)
    assert not res.gc_pause_problems(), res.gc_pause_problems()
    counts = {g: st["count"] for g, st in res.gc_pauses.items()}
    assert counts.get("0", 0) > 0, f"the main loop never collected: {res.gc_pauses}"
