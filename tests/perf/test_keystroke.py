"""Per-keystroke main-thread cost, measured against GTK's own floor.

For each document, characters are typed at four positions (start, middle of
the longest paragraph, end, inside a table). For every keystroke the perf
driver (tests/perf/driver.py) measures the main thread's CPU time until the
next keystroke: the edit, re-styling, layout and drawing it caused.

The same driver, in the same session, also types into a plain
GtkSource.View with Enye's font, CSS, wrap mode, spacing, margins and window
size but no Enye code connected: the floor GTK itself imposes on this
machine. A fixed limit (the original "p95 < 8 ms") is below GTK 4.18's own
floor for 1000-character paragraphs on slow machines and flaky under load,
so the gate is relative:

    max < 50 ms per keystroke (absolute),
    Enye p50 <= floor p50 + 2 ms,
    Enye p95 <= floor p95 + 4 ms.

(No stall > 250 ms anywhere is checked by the stress and long-session
suites, and implied here by the max.)

Runs isolated (private D-Bus, Xvfb, XDG directories, in-memory settings;
see tests/watchdog/harness.py). On slow or shared CI machines run with
--perf-mode=report: the numbers are then reported, not enforced.
"""

import importlib.util
import os

import pytest

pytestmark = [pytest.mark.gui, pytest.mark.perf]

MAX_MS = 50.0
P50_MARGIN_MS = 2.0
P95_MARGIN_MS = 4.0
DOCS = ["mixed-35k", "tables-140k", "mixed-1m"]
WHERES = ["start", "paragraph", "end", "table"]
CHARS = int(os.environ.get("ENYE_PERF_CHARS", "100"))

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("enye_perf_harness",
                                               os.path.join(_HERE, "harness.py"))
perf_harness = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(perf_harness)


def _measure(doc_path, mode):
    params = {"mode": mode, "chars": CHARS, "interval_ms": 66, "wheres": WHERES,
              "settings": {"spellcheck": False}}
    res = perf_harness.run("breakdown", [str(doc_path)], params, shim=False)
    assert res.get("loaded"), f"{mode}: document not loaded: {res}"
    return res


@pytest.mark.parametrize("doc", DOCS)
def test_keystroke_cost_vs_floor(doc, corpus, perf):
    path = corpus[doc]
    floor = _measure(path, "plain")
    enye = _measure(path, "enye")
    problems, rows = [], []
    for where in WHERES:
        e = enye["positions"].get(where, {})
        f = floor["positions"].get(where, {})
        if e.get("skipped") or f.get("skipped"):
            continue
        et, ft = e.get("total", {}), f.get("total", {})
        assert et.get("n") and ft.get("n"), f"no keystrokes measured at {where}"
        rows.append(f"{where}: enye p50/p95/max {et['p50']:.1f}/{et['p95']:.1f}/{et['max']:.1f} ms, "
                    f"floor {ft['p50']:.1f}/{ft['p95']:.1f}/{ft['max']:.1f} ms")
        if et["max"] >= MAX_MS:
            problems.append(f"{where}: max {et['max']:.1f} ms >= {MAX_MS}")
        if et["p50"] > ft["p50"] + P50_MARGIN_MS:
            problems.append(f"{where}: p50 {et['p50']:.1f} ms > floor {ft['p50']:.1f} + {P50_MARGIN_MS}")
        if et["p95"] > ft["p95"] + P95_MARGIN_MS:
            problems.append(f"{where}: p95 {et['p95']:.1f} ms > floor {ft['p95']:.1f} + {P95_MARGIN_MS}")
    summary = f"{doc}:\n  " + "\n  ".join(rows)
    print(summary)
    perf.report.notes.append(summary)
    perf.check(not problems, summary + "\n" + "; ".join(problems))
