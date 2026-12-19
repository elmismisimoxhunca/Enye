"""Human-readable summaries of runs."""


def _fmt(st, key="p95"):
    if not st or not st.get("n"):
        return "-"
    v = st.get(key)
    return f"{v:.1f}" if isinstance(v, (int, float)) else "-"


def describe_run(res, label=None):
    d = res.data
    lines = []
    doc = d.get("doc", {})
    tgt = d.get("target", {})
    lines.append(f"target={tgt.get('name')}@{tgt.get('revision')} "
                 f"doc={doc.get('label')} ({doc.get('bytes', 0) // 1024} KB) "
                 f"ok={res.ok} rc={res.returncode}"
                 + (" TIMED-OUT" if res.timed_out else "")
                 + (" HANG" if d.get("hang") else ""))
    if res.error:
        lines.append("error: " + str(res.error).strip().splitlines()[-1][:300])
    for name, a in sorted(d.get("actions", {}).items()):
        if label and name != label:
            continue
        lines.append(
            f"  {name:<22} n={a.get('count', 0):<5} "
            f"cpu p50/p95/max={_fmt(a.get('cpu_ms'), 'p50')}/{_fmt(a.get('cpu_ms'))}/"
            f"{_fmt(a.get('cpu_ms'), 'max')} ms  "
            f"sync p95/max={_fmt(a.get('sync_ms'))}/{_fmt(a.get('sync_ms'), 'max')}  "
            f"settle p95/max={_fmt(a.get('settle_ms'))}/{_fmt(a.get('settle_ms'), 'max')}"
            + (f"  late max={_fmt(a.get('late_ms'), 'max')}" if a.get("late_ms") else ""))
    hb = d.get("heartbeat_scenario") or d.get("heartbeat")
    if hb:
        lines.append(f"  main loop: max gap {hb['max_gap_ms']} ms, gaps>100ms: "
                     f"{hb['gaps_over_100ms']}, >250ms: {hb['gaps_over_250ms']}, "
                     f">1s: {hb['gaps_over_1s']}")
    if res.stalls:
        lines.append(f"  stalls: {len(res.stalls)}, longest "
                     f"{max(s.get('duration_ms', 0) for s in res.stalls):.0f} ms")
        lines.append(res.stack_evidence(1))
    tr = res.trend()
    if tr:
        lines.append(f"  cpu {tr['cpu_pct_mean']}% (first quarter {tr['cpu_pct_first_quarter']}%,"
                     f" last {tr['cpu_pct_last_quarter']}%), rss {tr['rss_mb_start']}->"
                     f"{tr['rss_mb_end']} MB ({tr['rss_mb_per_min']} MB/min)")
    if res.timed_out or d.get("hang"):
        tail = res.stderr.strip().splitlines()[-25:]
        lines.append("  stderr tail:\n    " + "\n    ".join(tail))
    return "\n".join(lines)
