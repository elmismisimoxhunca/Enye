"""Long mixed session: resource use must stay flat.

About 20 minutes (--long-minutes) of typing bursts, pauses, backspaces,
jumps, scrolling, paste+undo and preview toggles on a 75 KB prose
document. A 3-minute variant runs in the 'full' tier and in CI.

Pass criteria:
  * no hang, no stall > 1 s;
  * RSS growth < 2 MB/min over the second half of the session (after
    warm-up of caches; a leak keeps growing);
  * CPU % of the last quarter <= CPU % of the first quarter * 1.5 + 5
    (work per minute doesn't grow as the session goes on).
"""

import pytest

from enye_harness import scenarios

RSS_MB_PER_MIN = 2.0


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
    assert tr["rss_mb_per_min_second_half"] < RSS_MB_PER_MIN, (
        f"RSS grows: {tr}\n{res.describe()}")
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
