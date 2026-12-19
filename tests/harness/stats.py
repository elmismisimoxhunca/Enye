"""Tiny statistics helpers (no numpy)."""


def percentile(sorted_vals, q):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def summarize(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return {"n": 0}
    r = lambda x: round(x, 3)  # noqa: E731
    return {
        "n": len(vals),
        "mean": r(sum(vals) / len(vals)),
        "p50": r(percentile(vals, 0.50)),
        "p95": r(percentile(vals, 0.95)),
        "p99": r(percentile(vals, 0.99)),
        "max": r(vals[-1]),
    }


def slope(xs, ys):
    """Least-squares slope of ys over xs (0 if undefined)."""
    n = len(xs)
    if n < 2:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
