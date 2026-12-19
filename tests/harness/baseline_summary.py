#!/usr/bin/env python3
"""Markdown tables from baseline JSON files (see baseline.py).

    python3 tests/harness/baseline_summary.py tests/baselines/*.json > tests/baselines/SUMMARY.md
"""

import json
import sys
from pathlib import Path


def fmt(v, nd=1):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def scenario_stall(run):
    """Longest stall during the scenario (startup/settle excluded)."""
    hb = run.get("heartbeat") or {}
    return max([hb.get("max_gap_ms", 0)] + [s["duration_ms"] for s in run["stalls"]
                                             if s.get("phase") == "scenario"])


def stat(a, key, q):
    return (a.get(key) or {}).get(q)


def main(paths):
    reports = [json.loads(Path(p).read_text()) for p in paths]
    out = []
    names = [f"{r['target']['name']} ({r['target']['revision']})" for r in reports]
    out.append("Targets: " + "; ".join(f"**{n}**, {r['target']['description']}, "
                                         f"{r['date']}, load at start "
                                         f"{r['machine']['load_at_start'][0]:.1f} on "
                                         f"{r['machine']['cpus']} CPUs"
                                         for n, r in zip(names, reports)))
    out.append("")

    out.append("### Per-keystroke main-thread CPU (ms), typing 100 chars at 15 keys/s")
    out.append("")
    out.append("p50 / p95 / max over all four positions (start, longest paragraph, end, "
               "inside a table). Limit: p95 < 8, max < 50.")
    out.append("")
    docs = []
    for r in reports:
        for run in r["runs"]:
            if run["doc"] not in docs:
                docs.append(run["doc"])
    out.append("| document | " + " | ".join(names) + " |")
    out.append("|---|" + "---|" * len(names))
    for doc in docs:
        row = [doc]
        for r in reports:
            run = next((x for x in r["runs"] if x["suite"] == "perf/keystroke"
                        and x["doc"] == doc), None)
            if run is None:
                row.append("-")
                continue
            if run["hang"]:
                row.append(f"HANG ({fmt(run['max_stall_ms'] / 1000)} s)")
                continue
            p50 = [stat(a, "cpu_ms", "p50") for a in run["actions"].values()]
            p95 = [stat(a, "cpu_ms", "p95") for a in run["actions"].values()]
            mx = [stat(a, "cpu_ms", "max") for a in run["actions"].values()]
            p50 = [x for x in p50 if x is not None]
            p95 = [x for x in p95 if x is not None]
            mx = [x for x in mx if x is not None]
            row.append(f"{fmt(sorted(p50)[len(p50) // 2])} / {fmt(max(p95))} / {fmt(max(mx))}"
                       if p95 else "-")
        out.append("| " + " | ".join(row) + " |")
    out.append("")

    for suite, title in (("stress/typing40", "Sustained typing, 40 keys/s for 60 s (middle of the document)"),
                         ("stress/backspace", "Key-repeat backspace, 300 at 33/s"),
                         ("stress/jumps", "Cursor storm: 300 jumps, 200 arrows, 200 wheel steps"),
                         ("paste/paste500k", "Paste 500 KB + undo/redo/undo (on mixed-35k)")):
        out.append(f"### {title}")
        out.append("")
        out.append("Cell: longest main-loop stall (ms) / per-action main-thread CPU p95 (ms) / "
                   "max key lateness (ms; how late a key could be handled because the loop "
                   "was busy) / idle backlog p95 (ms; time until idle-priority work such as "
                   "re-styling caught up) / process CPU % incl. workers. "
                   "HANG = main loop blocked until the 30 s hang detector fired.")
        out.append("")
        out.append("| document | " + " | ".join(names) + " |")
        out.append("|---|" + "---|" * len(names))
        for doc in docs:
            row = [doc]
            any_run = False
            for r in reports:
                run = next((x for x in r["runs"] if x["suite"] == suite and x["doc"] == doc), None)
                if run is None:
                    row.append("-")
                    continue
                any_run = True
                if run["hang"]:
                    st = run["stalls"][0] if run["stalls"] else {}
                    kind = "deadlock" if sum("sock_alloc_send" in v for v in
                                             st.get("wchan", {}).values()) >= 2 else "hang"
                    n = sum(a.get("count", 0) for a in run["actions"].values())
                    row.append(f"**HANG ({kind})** after {n} actions")
                    continue
                a = next(iter(run["actions"].values()), {}) if suite != "paste/paste500k" \
                    else run["actions"].get("paste", {})
                tr = run.get("trend") or {}
                row.append(f"{fmt(scenario_stall(run), 0)} / {fmt(stat(a, 'cpu_ms', 'p95'))} / "
                           f"{fmt(stat(a, 'late_ms', 'max'), 0)} / "
                           f"{fmt(stat(a, 'settle_ms', 'p95'), 0)} / {fmt(tr.get('cpu_pct_mean'), 0)}")
            if any_run:
                out.append("| " + " | ".join(row) + " |")
        out.append("")
    print("\n".join(out))


if __name__ == "__main__":
    main(sys.argv[1:])
