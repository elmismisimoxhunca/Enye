"""Per-keystroke main-thread cost, measured against GTK's own floor.

For each document, characters are typed at four positions (start, middle of
the longest paragraph, end, inside a table). For every keystroke the perf
driver (tests/perf/driver.py) measures the main thread's CPU time until the
next keystroke: the edit, re-styling, layout and drawing it caused.

The same driver, in the same session, also types into two floors:

- "plain_styled": a GtkSource.View with Enye's font, CSS, wrap mode,
  spacing, margins, window size and Enye's styling engine and tags, but no
  other Enye code. Painting styled text costs more than plain text; that
  cost is inherent to a styled editor, so this is the floor gated against.
- "plain": the same view without styling; reported for information only.

A fixed limit (the original "p95 < 8 ms") is below GTK 4.18's own floor for
1000-character paragraphs on slow machines and flaky under load, so the gate
is relative:

    max < 50 ms per keystroke (absolute),
    Enye p50 <= styled floor p50 + 2 ms,
    Enye p95 <= styled floor p95 + 5 ms.

Numbers taken while the machine is busy are noise: if the 1-minute load
average is above ENYE_PERF_MAX_LOAD (default 3) before or after a document's
runs, the test is marked xfail as inconclusive instead of passing or
failing.

(No stall > 250 ms anywhere is checked by the stress and long-session
suites, and implied here by the max.)

Runs isolated (private D-Bus, Xvfb, XDG directories, in-memory settings;
see tests/perf/harness.py and tests/harness). On slow or shared CI machines run with
--perf-mode=report: the numbers are then reported, not enforced.
"""

import importlib.util
import os

import pytest

pytestmark = [pytest.mark.gui, pytest.mark.perf]

MAX_MS = 50.0
P50_MARGIN_MS = 2.0
P95_MARGIN_MS = 5.0
MAX_LOAD = float(os.environ.get("ENYE_PERF_MAX_LOAD", "3"))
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


def _fmt(t):
    return f"{t['p50']:.1f}/{t['p95']:.1f}/{t['max']:.1f}"


@pytest.mark.parametrize("doc", DOCS)
def test_keystroke_cost_vs_floor(doc, corpus, perf):
    path = corpus[doc]
    load_before = os.getloadavg()[0]
    plain = _measure(path, "plain")
    floor = _measure(path, "plain_styled")
    enye = _measure(path, "enye")
    load_after = os.getloadavg()[0]
    problems, rows = [], []
    for where in WHERES:
        e = enye["positions"].get(where, {})
        f = floor["positions"].get(where, {})
        p = plain["positions"].get(where, {})
        if e.get("skipped") or f.get("skipped"):
            continue
        et, ft, pt = e.get("total", {}), f.get("total", {}), p.get("total", {})
        assert et.get("n") and ft.get("n"), f"no keystrokes measured at {where}"
        rows.append(f"{where}: enye p50/p95/max {_fmt(et)} ms, "
                    f"styled floor {_fmt(ft)} ms"
                    + (f", plain floor {_fmt(pt)} ms" if pt.get("n") else ""))
        if et["max"] >= MAX_MS:
            problems.append(f"{where}: max {et['max']:.1f} ms >= {MAX_MS}")
        if et["p50"] > ft["p50"] + P50_MARGIN_MS:
            problems.append(f"{where}: p50 {et['p50']:.1f} ms > styled floor {ft['p50']:.1f} + {P50_MARGIN_MS}")
        if et["p95"] > ft["p95"] + P95_MARGIN_MS:
            problems.append(f"{where}: p95 {et['p95']:.1f} ms > styled floor {ft['p95']:.1f} + {P95_MARGIN_MS}")
    summary = (f"{doc} (load average {load_before:.1f} -> {load_after:.1f}):\n  "
               + "\n  ".join(rows))
    print(summary)
    perf.report.notes.append(summary)
    if max(load_before, load_after) > MAX_LOAD:
        pytest.xfail(f"inconclusive: load average {max(load_before, load_after):.1f} "
                     f"> {MAX_LOAD} (other work running)\n" + summary
                     + ("\n" + "; ".join(problems) if problems else ""))
    perf.check(not problems, summary + "\n" + "; ".join(problems))
