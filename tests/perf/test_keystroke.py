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
is relative. Each document is measured in ROUNDS (3) interleaved rounds
(floor, Enye, floor, Enye...), and the per-round p50 and p95 are reduced to
their median:

    max < 50 ms per keystroke in every round (absolute),
    median Enye p50 <= median styled floor p50 + 2.5 ms,
    median Enye p95 <= median styled floor p95 + 6 ms,
    and, per document and position, Enye's overhead over the floor may not
    grow by more than 1 ms (p50) or 3 ms (p95) over the recorded baseline
    (keystroke_baseline.json), so a ~1 ms regression is caught even where
    the overhead is far below the margins.

Why these margins (2026-12-20): Enye costs about 1.5-2 ms p50 more than a
bare styled GtkSourceView, at 9-11 ms per keystroke in total: about
0.35 ms in the Python insert-text override (Hemingway, auto-pairs, dialogue
dashes) and about 1.2 ms in painting, still under investigation (the two
views may not sit at the same scroll position). At p95 the overhead is
about 5 ms on the 1 MB document. The earlier margins (+2/+5 on one run)
sat on top of that overhead, so the gate passed or failed by chance. When
the paint difference is explained, tighten these margins again.

Refresh the baseline (quiet machine only) with
ENYE_PERF_WRITE_BASELINE=1 scripts/run-tests perf tests/perf/test_keystroke.py.

(No stall > 250 ms anywhere is checked by the stress and long-session
suites, and implied here by the max.)

Runs isolated (private D-Bus, Xvfb, XDG directories, in-memory settings;
see tests/perf/harness.py and tests/harness). On slow or shared CI machines run with
--perf-mode=report: the numbers are then reported, not enforced.
"""

import importlib.util
import json
import os
import statistics

import pytest

import sys  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import machine  # noqa: E402

pytestmark = [pytest.mark.gui, pytest.mark.perf]

MAX_MS = 50.0
P50_MARGIN_MS = 2.5
P95_MARGIN_MS = 6.0
BASELINE_GROWTH_MS = {"p50": 1.0, "p95": 3.0}
ROUNDS = int(os.environ.get("ENYE_PERF_ROUNDS", "3"))
MAX_LOAD = float(os.environ.get("ENYE_PERF_MAX_LOAD", "3"))
DOCS = ["mixed-35k", "tables-140k", "mixed-1m"]
WHERES = ["start", "paragraph", "end", "table"]
CHARS = int(os.environ.get("ENYE_PERF_CHARS", "100"))
BASELINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "keystroke_baseline.json")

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


def _totals(runs, where):
    out = []
    for r in runs:
        pos = r["positions"].get(where, {})
        if pos.get("skipped") or not pos.get("total", {}).get("n"):
            return None
        out.append(pos["total"])
    return out


def _median(values):
    return statistics.median(values)


def _fmt(ts):
    return (f"{_median([t['p50'] for t in ts]):.1f}/{_median([t['p95'] for t in ts]):.1f}/"
            f"{max(t['max'] for t in ts):.1f}")


def _load_baseline():
    try:
        with open(BASELINE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


@pytest.mark.parametrize("doc", DOCS)
def test_keystroke_cost_vs_floor(doc, corpus, perf):
    path = corpus[doc]
    load_before = os.getloadavg()[0]
    floors, enyes = [], []
    for _ in range(ROUNDS):
        floors.append(_measure(path, "plain_styled"))
        enyes.append(_measure(path, "enye"))
    load_after = os.getloadavg()[0]
    baseline = _load_baseline()
    problems, rows, overheads = [], [], {}
    for where in WHERES:
        et, ft = _totals(enyes, where), _totals(floors, where)
        if et is None or ft is None:
            continue
        e50, e95 = _median([t["p50"] for t in et]), _median([t["p95"] for t in et])
        f50, f95 = _median([t["p50"] for t in ft]), _median([t["p95"] for t in ft])
        emax = max(t["max"] for t in et)
        overheads[where] = {"p50": round(e50 - f50, 2), "p95": round(e95 - f95, 2)}
        per_round = " ".join(f"{e['p95']:.1f}/{f['p95']:.1f}" for e, f in zip(et, ft))
        rows.append(f"{where}: enye p50/p95/max {_fmt(et)} ms, styled floor {_fmt(ft)} ms "
                    f"(median of {ROUNDS}; overhead p50 {e50 - f50:+.1f}, p95 {e95 - f95:+.1f}; "
                    f"p95 per round enye/floor {per_round})")
        if emax >= MAX_MS:
            problems.append(f"{where}: max {emax:.1f} ms >= {MAX_MS}")
        if e50 > f50 + P50_MARGIN_MS:
            problems.append(f"{where}: p50 {e50:.1f} ms > styled floor {f50:.1f} + {P50_MARGIN_MS}")
        if e95 > f95 + P95_MARGIN_MS:
            problems.append(f"{where}: p95 {e95:.1f} ms > styled floor {f95:.1f} + {P95_MARGIN_MS}")
        base = baseline.get(doc, {}).get(where)
        if base:
            for q, grow in BASELINE_GROWTH_MS.items():
                if overheads[where][q] > base[q] + grow:
                    problems.append(
                        f"{where}: {q} overhead {overheads[where][q]:+.1f} ms grew more than "
                        f"{grow} ms over the baseline {base[q]:+.1f} ms (keystroke_baseline.json)")
    summary = (f"{doc} (load average {load_before:.1f} -> {load_after:.1f}):\n  "
               + "\n  ".join(rows) + "\n  " + machine.describe())
    print(summary)
    perf.report.notes.append(summary)
    if max(load_before, load_after) > MAX_LOAD:
        pytest.xfail(f"inconclusive: load average {max(load_before, load_after):.1f} "
                     f"> {MAX_LOAD} (other work running)\n" + summary
                     + ("\n" + "; ".join(problems) if problems else ""))
    if os.environ.get("ENYE_PERF_WRITE_BASELINE") == "1":
        data = _load_baseline()
        data[doc] = overheads
        data.setdefault("_note", "Enye overhead over the styled floor (ms), median of "
                        "3 interleaved rounds; written by ENYE_PERF_WRITE_BASELINE=1")
        with open(BASELINE, "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write("\n")
    perf.check(not problems, summary + "\n" + "; ".join(problems))
