"""Per-keystroke main-thread cost limits.

For each document, ~100 characters are typed at four positions (start,
middle of the longest paragraph, end, inside a table). For every keystroke
the harness measures the main thread's CPU time until the next keystroke
(this includes the edit, re-styling, layout and drawing it caused).

Limits (Enye's design goal "no freezes ever"):
    p95 < 8 ms and max < 50 ms per keystroke, on 35 KB, 140 KB and 1 MB.

On slow or shared CI machines run with --perf-mode=report: the numbers are
then reported, not enforced.
"""

import pytest

from enye_harness import scenarios

pytestmark = [pytest.mark.gui, pytest.mark.perf]

P95_MS = 8.0
MAX_MS = 50.0
DOCS = ["mixed-35k", "tables-140k", "mixed-1m"]
WHERES = ["start", "paragraph", "end", "table"]


@pytest.mark.parametrize("doc", DOCS)
def test_keystroke_cost(doc, editor, corpus, perf, record):
    res = editor.run(scenarios.typing_positions, corpus[doc],
                     params={"chars": 100, "cps": 15, "wheres": WHERES},
                     timeout=900, hang_s=30)
    record(f"perf keystroke {doc}", res)
    assert not res.hang, res.describe()
    assert res.ok, res.describe()
    problems = []
    for where in WHERES:
        cpu = res.action(f"type@{where}").get("cpu_ms", {})
        assert cpu.get("n"), f"no keystrokes measured at {where}"
        if cpu["p95"] >= P95_MS:
            problems.append(f"{where}: p95 {cpu['p95']:.1f} ms >= {P95_MS}")
        if cpu["max"] >= MAX_MS:
            problems.append(f"{where}: max {cpu['max']:.1f} ms >= {MAX_MS}")
    perf.check(not problems, f"{doc}: " + "; ".join(problems) + "\n" + res.describe())
