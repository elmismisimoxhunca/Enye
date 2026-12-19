#!/usr/bin/env python3
"""Run the perf + stress scenarios against one editor build and save a
compact JSON (no document content) plus a markdown table.

    python3 tests/harness/baseline.py --target apostrophe-debian \\
        --out tests/baselines/apostrophe-debian.json \\
        [--doc private-A=/path/copy.md ...] [--suites perf,stress,deadlock]

Documents given with --doc are copied before opening and reported only by
their label and size. The synthetic corpus is always included.
"""

import argparse
import json
import os
import platform
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("_enye_harness_loader", HERE / "_loader.py")
_ldr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ldr)
_eh = _ldr.load()
Editor, Sandbox, scenarios, targets = _eh.Editor, _eh.Sandbox, _eh.scenarios, _eh.targets
corpus_gen = _eh.corpus


def scrub(text):
    """Remove the local home directory (user name) from paths."""
    return text.replace(str(Path.home()), "~")


def compact(res, suite, doc_label):
    d = res.data
    out = {
        "suite": suite,
        "doc": doc_label,
        "doc_kb": round(d.get("doc", {}).get("bytes", 0) / 1024),
        "ok": res.ok,
        "hang": res.hang,
        "timed_out": res.timed_out,
        "returncode": res.returncode,
        "error": (res.error or "").strip().splitlines()[-1][:300] if res.error else None,
        "startup_ms": d.get("phases", {}).get("startup_ms"),
        "actions": {k: {kk: vv for kk, vv in v.items() if kk != "raw"}
                    for k, v in d.get("actions", {}).items()},
        "heartbeat": d.get("heartbeat_scenario") or d.get("heartbeat"),
        "max_stall_ms": round(res.max_stall_ms(), 1),            # scenario only
        "max_stall_ms_all_phases": round(res.max_stall_ms(phase=None), 1),
        "stalls": [],
        "trend": res.trend(),
        "custom": d.get("custom", {}),
    }
    for st in sorted(res.stalls, key=lambda s: -s.get("duration_ms", 0))[:3]:
        out["stalls"].append({
            "duration_ms": st.get("duration_ms"), "phase": st.get("phase"),
            "label": st.get("label"), "hang": st.get("hang", False),
            "wchan": st.get("wchan", {}),
            "top_stack": (st.get("samples") or [{}])[0].get("stack", "")[-2500:],
        })
    if res.hang or res.timed_out:
        # faulthandler dump of all threads (code locations only)
        err = res.stderr
        i = err.find("*** HANG")
        out["fault_dump"] = (err[i:] if i >= 0 else err[-4000:])[:6000]
    return out


SUITES = {
    # name: (scenario, params, docs filter, timeout)
    "perf": [
        ("keystroke", scenarios.typing_positions,
         {"chars": 100, "cps": 15, "wheres": ["start", "paragraph", "end", "table"]}),
    ],
    "stress": [
        ("typing40", scenarios.stress_typing, {"cps": 40, "seconds": 60, "where": "middle"}),
        ("backspace", scenarios.backspace_repeat, {"count": 300, "cps": 33}),
        ("jumps", scenarios.cursor_jumps, {"jumps": 300, "rate": 30}),
    ],
    "paste": [
        ("paste500k", scenarios.paste_undo, {"kb": 500}),
    ],
}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--doc", action="append", default=[],
                    help="LABEL=PATH (private documents: only label+size are saved)")
    ap.add_argument("--corpus", default="mixed-35k,tables-140k,mixed-1m")
    ap.add_argument("--suites", default="perf,stress,paste")
    ap.add_argument("--stress-seconds", type=float, default=60)
    ap.add_argument("--hang-s", type=float, default=30)
    args = ap.parse_args(argv)

    guard = _eh.guard.RealDirsGuard()      # before anything runs
    tgt = targets.by_name(args.target)
    docs = [(n, corpus_gen.path_for(n)) for n in args.corpus.split(",") if n]
    for spec in args.doc:
        label, _, path = spec.partition("=")
        docs.append((label, Path(path)))

    report = {
        "target": tgt.__dict__,
        "date": time.strftime("%Y-%m-%d %H:%M"),
        "machine": {"cpus": os.cpu_count(), "load_at_start": os.getloadavg(),
                    "kernel": platform.release()},
        "renderer": os.environ.get("ENYE_TEST_GSK_RENDERER", "cairo"),
        "runs": [],
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with Sandbox() as sb:
        ed = Editor(sb, tgt)
        try:
            for suite in args.suites.split(","):
                for name, scen, params in SUITES[suite]:
                    params = dict(params)
                    if name == "typing40":
                        params["seconds"] = args.stress_seconds
                    run_docs = docs if suite != "paste" else docs[:1]
                    for label, path in run_docs:
                        t0 = time.time()
                        print(f"[{tgt.name}] {suite}/{name} on {label} ...", flush=True)
                        res = ed.run(scen, path, params=params, doc_label=label,
                                     timeout=900, hang_s=args.hang_s)
                        c = compact(res, f"{suite}/{name}", label)
                        c["wall_s"] = round(time.time() - t0, 1)
                        report["runs"].append(c)
                        print("   ", res.describe().splitlines()[0], flush=True)
                        for line in res.describe().splitlines()[1:]:
                            if "wchan" not in line and not line.startswith("      "):
                                print("   ", line, flush=True)
                        out.write_text(scrub(json.dumps(report, indent=1, default=str)))
        finally:
            ed.close()
    report["load_at_end"] = os.getloadavg()
    report["isolation_breach"] = guard.changes()
    if report["isolation_breach"]:
        print("ISOLATION BREACH: " + ", ".join(report["isolation_breach"]), file=sys.stderr)
    out.write_text(scrub(json.dumps(report, indent=1, default=str)))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
