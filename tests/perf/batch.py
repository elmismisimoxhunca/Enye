"""Interleaved A/B runs of tests/perf/harness.py; prints median-of-runs
tables of the per-keystroke cost.

    python3 tests/perf/batch.py OUT.json DOCDIR --docs es-140k \
        --configs '{"base": {}, "plain": {"mode": "plain"}}' --repeat 3 \
        [--display real] [--wheres paragraph,end,table,start] [--chars 60]
"""

import argparse
import json
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import harness  # noqa: E402
import importlib.util  # noqa: E402

_HARNESSES = {}


def harness_for(src):
    """tests/perf/harness.py of another source tree (builds that tree)."""
    if not src:
        return harness
    if src not in _HARNESSES:
        spec = importlib.util.spec_from_file_location(
            "harness_%d" % len(_HARNESSES), os.path.join(src, "tests", "perf", "harness.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _HARNESSES[src] = mod
    return _HARNESSES[src]

KEYS = ("latency", "total", "insert", "markup", "update", "layout", "paint", "rest",
        "pango_total", "pango_idle", "long_layouts_per_key")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("docdir")
    ap.add_argument("--docs", default="es-140k")
    ap.add_argument("--configs", required=True)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--display", default="xvfb")
    ap.add_argument("--renderer")
    ap.add_argument("--wheres", default="paragraph,end,table,start")
    ap.add_argument("--chars", type=int, default=60)
    ap.add_argument("--extra", default="{}")
    a = ap.parse_args()
    configs = json.loads(a.configs)
    runs = []
    if os.path.exists(a.out):
        with open(a.out) as f:
            runs = json.load(f)
    for rep in range(a.repeat):
        for doc in a.docs.split(","):
            for name, cfg in configs.items():
                params = {"chars": a.chars, "wheres": a.wheres.split(","),
                          "settings": {"spellcheck": False}}
                params.update(json.loads(a.extra))
                params.update(cfg)
                src = params.pop("src", None)
                t0 = time.time()
                try:
                    res = harness_for(src).run("breakdown", [os.path.join(a.docdir, doc + ".md")],
                                      params, display=a.display, renderer=a.renderer)
                except Exception as e:  # noqa: BLE001
                    print("FAILED", name, doc, e, file=sys.stderr)
                    continue
                if res.get("error"):
                    print("ERROR", name, doc, res["error"][-800:], file=sys.stderr)
                    continue
                load = os.getloadavg()[0]
                entry = {"config": name, "doc": doc, "rep": rep, "load": load,
                         "display": a.display, "renderer": res.get("renderer"),
                         "positions": {w: {k: p[k] for k in KEYS if k in p}
                                       for w, p in res.get("positions", {}).items()
                                       if not p.get("skipped")}}
                runs.append(entry)
                with open(a.out, "w") as f:
                    json.dump(runs, f)
                tot = {w: p["total"]["p50"] for w, p in entry["positions"].items()}
                print("%-22s %-8s rep%d load %.1f %4.0fs p50 %s" % (
                    name, doc, rep, load, time.time() - t0, tot), flush=True)
    table(runs)


def table(runs, stat_keys=("total",)):
    groups = {}
    for r in runs:
        for w, p in r["positions"].items():
            groups.setdefault((r["doc"], w, r["config"]), []).append(p)
    print("\nmedian over runs of per-run p50 / p95 / max (ms)")
    print("%-8s %-10s %-24s %3s %7s %18s %8s %8s %8s %8s %8s %8s %8s %6s" % (
        "doc", "where", "config", "n", "lat p50", "total p50/p95/max", "insert", "markup",
        "update", "layout", "paint", "rest", "pango", "lays"))
    for (doc, w, cfg), ps in sorted(groups.items()):
        def med(k, s="p50"):
            vals = [p[k][s] for p in ps if k in p and p[k].get("n")]
            return statistics.median(vals) if vals else float("nan")
        print("%-8s %-10s %-24s %3d %7.1f %6.1f/%5.1f/%5.1f %8.2f %8.2f %8.2f %8.2f %8.2f %8.2f %8.2f %6.1f" % (
            doc, w, cfg, len(ps), med("latency"), med("total"), med("total", "p95"), med("total", "max"),
            med("insert"), med("markup"), med("update"), med("layout"), med("paint"),
            med("rest"), med("pango_total"), med("long_layouts_per_key")))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--table":
        for path in sys.argv[2:]:
            with open(path) as f:
                table(json.load(f))
    else:
        main()
