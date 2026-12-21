# Keystroke performance gate

`tests/perf/test_keystroke.py` types into three positions (start, inside a
paragraph, end) of the test documents, in Enye and in a bare GtkSourceView
with the same styling (the "styled floor"), in 3 interleaved rounds.

## Absolute checks (every run)

Median of the rounds, same session:

* Enye p50 <= floor p50 + 2.5 ms, Enye p95 <= floor p95 + 6 ms;
* max < 50 ms in every round; no main-loop stall > 250 ms.

## Regression check: same-session A/B against the previous release

A stored baseline did not work: the same commit measured +4.9 ms and
+8.1 ms p95 overhead at the 1 MB paragraph position 90 minutes apart (CPU
frequency under schedutil, the user's own editor, other load). So a release
is compared with the previous release commit **in the same session**:

1. Check the previous release out into a scratch worktree.
2. Run the gate alternately on HEAD and on the base, at least 5 pairs
   (each run is itself 3 interleaved rounds against the floor). Keep each
   run's output.
3. `python3 tests/perf/ab_ci.py paragraph HEAD_1.log BASE_1.log ...`
   reports the median per-round p95 difference with a paired bootstrap 95%
   confidence interval (run pairs resampled 10 000 times):
   * **PASS:** the CI upper bound is <= +1.0 ms, or the CI includes 0 and
     the estimate is <= +1.0 ms; and HEAD's median p50 is within +0.5 ms;
   * **BISECT:** the estimate is > +1.0 ms and the CI excludes 0;
   * otherwise **INCONCLUSIVE**: run more pairs.

Every result also prints the machine state (`tests/perf/machine.py`: load,
governor, CPU frequencies, temperature, the user's editors running).

`keystroke_baseline.json` stays as a record of earlier numbers; its growth
check will be replaced by this A/B in the next cycle.

## Known overrun (release of 2026-12-21)

At one position, the paragraph inside the 1 MB mixed document, Enye's p95
exceeds the absolute margin (styled floor + 6 ms) on this machine, both in
this release and in the commit the baseline came from (44188f3). Measured
in the same session, 5 interleaved run pairs, 2026-12-20 22:50–23:25 (data
from 22:46–22:48 is excluded: another test run overlapped it):

| run | HEAD p95 / floor p95 (ms) | 44188f3 p95 / floor p95 (ms) |
|---|---|---|
| 4 | 14.8 / 8.8 | 15.7 / 10.5 |
| 5 | 17.2 / 10.4 | 17.8 / 10.5 |
| 6 | 17.9 / 10.7 | 17.6 / 10.5 |
| 7 | 16.9 / 10.7 | 13.8 / 10.1 |
| 8 | 16.8 / 10.3 | 14.2 / 10.4 |

Over floor + 6 ms: 4 of 5 runs for HEAD, 2 of 5 for 44188f3. Per-round p95,
HEAD − base: −0.40 ms, 95% CI [−0.90, +2.70] (PASS under the rule above);
p50 7.9 vs 7.9 ms; max 21–26 ms; no stalls. The same commit measured +4.9
and +8.1 ms overhead at this position 90 minutes apart, so the overrun
depends on the machine's state; it was accepted for this release. Next
cycle the absolute margin is also computed same-session (median of rounds).
