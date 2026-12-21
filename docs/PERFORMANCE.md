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
