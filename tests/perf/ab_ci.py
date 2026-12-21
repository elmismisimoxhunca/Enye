# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
"""Same-session A/B verdict for the keystroke gate (see docs/PERFORMANCE.md).

    python3 tests/perf/ab_ci.py WHERE HEAD_1.log BASE_1.log [HEAD_2.log BASE_2.log ...]

Each pair is one interleaved run of test_keystroke.py on each side (output
of scripts/run-tests). Prints the per-round Enye p95 at WHERE (start,
paragraph or end), the median difference HEAD - base with a paired bootstrap
95% CI (run pairs resampled, 10 000 times) and the verdict:

  PASS     CI upper bound <= +1.0 ms, or CI includes 0 and estimate <= +1.0
  BISECT   estimate > +1.0 ms and CI excludes 0
  INCONCLUSIVE otherwise (run more pairs)
"""

import random
import statistics
import sys

LIMIT_MS = 1.0


def per_round_p95(path, where):
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith(f"  {where}:") and "per round" in line:
                cells = line.split("enye/floor")[1].strip(" )\n").split()
                return [float(c.split("/")[0]) for c in cells]
    return None


def verdict(pairs, resamples=10000, seed=1):
    head = [x for h, _ in pairs for x in h]
    base = [x for _, b in pairs for x in b]
    est = statistics.median(head) - statistics.median(base)
    rng = random.Random(seed)
    diffs = []
    for _ in range(resamples):
        s = [pairs[rng.randrange(len(pairs))] for _ in pairs]
        diffs.append(statistics.median([x for h, _ in s for x in h])
                     - statistics.median([x for _, b in s for x in b]))
    diffs.sort()
    lo, hi = diffs[int(0.025 * resamples)], diffs[int(0.975 * resamples) - 1]
    if hi <= LIMIT_MS or (lo <= 0 <= hi and est <= LIMIT_MS):
        word = "PASS"
    elif est > LIMIT_MS and lo > 0:
        word = "BISECT"
    else:
        word = "INCONCLUSIVE"
    return est, lo, hi, word


def main(argv):
    where, logs = argv[0], argv[1:]
    pairs = []
    for h, b in zip(logs[::2], logs[1::2]):
        ph, pb = per_round_p95(h, where), per_round_p95(b, where)
        if ph and pb:
            pairs.append((ph, pb))
    if len(pairs) < 2:
        sys.exit("need at least two complete run pairs")
    est, lo, hi, word = verdict(pairs)
    print(f"{len(pairs)} run pairs; HEAD rounds {sorted(x for h, _ in pairs for x in h)}")
    print(f"base rounds {sorted(x for _, b in pairs for x in b)}")
    print(f"{where} p95, median HEAD - base: {est:+.2f} ms, 95% CI [{lo:+.2f}, {hi:+.2f}]: {word}")


if __name__ == "__main__":
    main(sys.argv[1:])
