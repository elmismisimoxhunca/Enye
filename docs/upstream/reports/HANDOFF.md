# Upstream reports: handoff (WIP, interrupted by shutdown 2026-12-19)

Nothing has been filed or pushed. Everything below is local.

## Where things live
- Clones: ~/projects/upstream/{libspelling,gtk,gtksourceview} (blobless, from gitlab.gnome.org).
  Worktrees: ~/projects/upstream/libspelling-0.4.8 (tag 0.4.8), ~/projects/upstream/libspelling-0-4 (origin/libspelling-0-4, 475bfe9, after 0.4.11).
- Local dev sysroot (no sudo): Debian 13 -dev .debs downloaded with `apt-get download` and extracted with `dpkg -x` into
  ~/projects/upstream/sysroot; rewritten .pc files in ~/projects/upstream/pc. Env: `. ~/projects/upstream/env.sh`
  (Debian libs), `. ~/projects/upstream/env-new.sh` (adds ~/projects/upstream/prefix first).
- ~/projects/upstream/prefix: GLib 2.90.3 and Pango 1.59.0 (+ fontconfig subproject) built from source (GTK main needs GLib >= 2.89.3, Pango >= 1.59).
- Isolation helper: `. ~/projects/upstream/run/isolate.sh` (temp XDG dirs, GSETTINGS_BACKEND=memory, no DISPLAY); always run under `xvfb-run -a`.
- Logs and scratch builds: ~/projects/upstream/run/{libspelling,gtk}/.
- This branch is checked out as a worktree at ~/projects/upstream/enye-reports (the main enye checkout was not touched).

## libspelling: VERIFIED, report not written yet
- New deterministic C reproducer: libspelling/stale-job.c (a G_PRIORITY_LOW 0 ms timeout added right after the
  engine's tick runs in the same dispatch; it toggles set_enabled FALSE/TRUE and deletes the text before the stale job
  reports back). The old Python repro did NOT crash in 6/6 runs this time; use the C one.
- Results (each under xvfb-run, isolated):
  - system 0.4.8: abort `cjhtextregion.c:1111:_cjh_text_region_remove: assertion failed: (offset < region->length)`, 3/3.
  - built 0.4.8 and libspelling-0-4 head (475bfe9): abort 3/3 each.
  - patched 0.4.8 and 0-4: 5/5 each pass ("10 characters left, 4 underlined, no crash"; re-check still works).
  - main (00b5c19, built with libdex 1.2.1 subproject + GLib 2.90.3): no abort 3/3, also 4 underlined.
    Main's engine was rewritten on libdex (b4e1fe0) and ignores jobs that are no longer active (spelling-engine.c:345),
    BUT disabling that guard on main still did not abort (revision check at :291-293 also protects). So do not
    credit the single line; just say main is not affected.
  - meson test (4 tests: cursor, engine, job, region): 4/4 OK before and after the patch, on 0.4.8 and 0-4.
- Patch: libspelling/libspelling-0-4-ignore-stale-job-results.diff (`if (job != self->active) return;` at the top of
  spelling_engine_job_finished, before g_clear_object). Applies to 0.4.8 too.
- Report = backport request for the 0.4 branch (Debian 13 ships 0.4.8).
- TODO: ISSUE.md (format per coordinator: "Suggested fix" prose first, then "Illustrative patch" plain diff, new
  disclosure wording, no regression test in patch), VERIFY.md with the raw outputs from ~/projects/upstream/run/libspelling/*.log.

## GTK: reproduced on 4.18.6, main build not finished
- Python repro (docs/upstream/repro/gtk_recent_settings_rewrite.py, temp XDG_DATA_HOME) on system 4.18.6:
  set-then-mgr 4947 -> 4947 bytes (no rewrite); mgr-set-spin and enabled-only 4947 -> 5349 (rewritten).
- Code (identical in 4.18.6 and main): gtk/gtkrecentmanager.c gtk_recent_manager_init connects only
  "notify::gtk-recent-files-enabled" (main :328; max-age is NOT connected, so the "max-age" claim must be dropped or
  verified); gtk_recent_manager_enabled_changed (:418) sets is_dirty and calls gtk_recent_manager_changed; real_changed
  (:425) writes the in-memory list when dirty. GtkSettings pspecs have no G_PARAM_EXPLICIT_NOTIFY and
  gtk_settings_set_property (gtksettings.c:1331) does not compare, so a same-value set notifies.
- Planned fix: remember the enabled value in priv and return early from enabled_changed when unchanged.
- Planned C repro for real data loss: manager loads A; write A+B to the file directly; set enabled=TRUE (same value)
  without iterating; spin 1 s; B should be missing on disk. Optional mode: add_item instead of the setting (to check
  whether the general coalescing-window race exists; mention only if verified).
- TODO: GTK main `meson setup` was configured (X11 only, testsuite on) but NOT built: run
  `. ~/projects/upstream/env-new.sh; ninja -C ~/projects/upstream/gtk/_build`, then the repro before/after, and
  `meson test -C _build --suite gtk` subset (recentmanager, settings) before/after.

## GtkSourceView: not started
- Clone at ~/projects/upstream/gtksourceview (master 743bb9b7). Debian 13 ships 5.16.0.
- Plan: build master against GTK main prefix; test with buffer "remove-tag" emission count on insert with an idle
  search context and no search text (also a GtkTextView layout count if feasible); fix = early return in
  insert_text_after_cb when there is no search text, mirroring insert_text_before_cb.

## Not done anywhere yet
- README.md index section, ISSUE.md/VERIFY.md files, final commits.
