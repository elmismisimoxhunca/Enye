# libspelling: ISSUE draft

Ready to paste into https://gitlab.gnome.org/GNOME/libspelling/-/issues/new.
Attach `stale-job.c` and `libspelling-0-4-ignore-stale-job-results.diff`.

---

**Title:** 0.4: results of a job dropped by spelling_engine_invalidate_all() are still applied (abort in _cjh_text_region_remove)

### Affected versions

- 0.4.8, the version Debian 13 (trixie) ships (`libspelling-1-2` 0.4.8-1): reproduced with the Debian package and with a build of the `0.4.8` tag.
- The `libspelling-0-4` branch at 475bfe91 (0.4.11 plus the version bump): reproduced.
- `main` at 00b5c192: **not affected**. The engine there was rewritten on libdex, and the reproducer below does not abort. So this is a request to fix it on the 0.4 branch.

### Symptom

If a check job is running when the engine is invalidated (`spelling_text_buffer_adapter_set_enabled()` going FALSE then TRUE, or a language change), the job's results are applied anyway when it finishes. Its offsets refer to the text as it was when the job started. If the text got shorter in the meantime, the process aborts:

```
ERROR:../lib/cjhtextregion.c:1111:_cjh_text_region_remove: assertion failed: (offset < region->length)
```

I first hit this in a text editor (Apostrophe 3.2 on Debian 13) that toggled spell checking while the user was editing.

### Reproduction

`stale-job.c` (attached) needs a display and the `en_US` dictionary. It is deterministic. A `G_PRIORITY_LOW` 0 ms timeout added right after the engine queues its own tick runs in the same main loop dispatch: after the tick has started a job, but before the job's completion callback can run. In that callback the reproducer toggles `set_enabled` off and on, then deletes all but 10 characters.

```
cc stale-job.c $(pkg-config --cflags --libs libspelling-1) -o stale-job
xvfb-run -a ./stale-job
```

Expected (and what `main` prints):

```
checker language: en_US
done: 10 characters left, 4 underlined, no crash
```

Actual on 0.4.8 and on the 0-4 branch (3 out of 3 runs each, exit status 134):

```
checker language: en_US
**
ERROR:../lib/cjhtextregion.c:1111:_cjh_text_region_remove: assertion failed: (offset < region->length)
Bail out! ERROR:../lib/cjhtextregion.c:1111:_cjh_text_region_remove: assertion failed: (offset < region->length)
Aborted
```

### Root cause (libspelling-0-4 branch, 475bfe91)

- `spelling_engine_invalidate_all()` (lib/spelling-engine.c:557) drops the running job with `g_clear_object (&self->active)` (:564). Then it marks the whole region as needing a check and queues a new tick.
- The dropped job is still running in its thread. When it finishes, `spelling_engine_job_finished()` (:240) does not check whether it is still the active job. It clears `self->active` (:256), which may already be a newer job, and applies its fragments with `_cjh_text_region_replace()` (:269).
- Edits made after the job was dropped were not reported to it: `spelling_job_notify_insert/delete()` is only called on `self->active` (:494, :523). So its offsets are stale. If the text shrank, `_cjh_text_region_remove()` asserts (lib/cjhtextregion.c:1111).

`main` (00b5c192) avoids this: `spelling_engine_job_finished()` returns early when `self->active != job` (lib/spelling-engine.c:345). The results are also checked against the job revision before being applied (:291-293).

### Suggested fix

In `spelling_engine_job_finished()` on the 0.4 branch (lib/spelling-engine.c:240), return early when the finished job is no longer `self->active`, before touching `self->active`. That is the same guard `main` has. A job that was dropped by `spelling_engine_invalidate_all()`, or replaced by a newer one, then has its results ignored. The newer job is left alone, and the region that `invalidate_all()` marked as needing a check is re-checked by the new job.

A regression test could do what the reproducer does: start a job, invalidate the engine and shrink the buffer before the job's callback runs, and assert that the engine still converges.

### Illustrative patch

This is a minimal sketch showing the idea. It was used to confirm that the approach fixes the reproducer, not as a submission to apply. It applies to both the `libspelling-0-4` branch and the `0.4.8` tag:

```diff
--- a/lib/spelling-engine.c
+++ b/lib/spelling-engine.c
@@ -253,6 +253,13 @@ spelling_engine_job_finished (GObject      *object,
   g_assert (G_IS_ASYNC_RESULT (result));
   g_assert (SPELLING_IS_ENGINE (self));
 
+  /* The job was dropped by spelling_engine_invalidate_all() (or a newer job
+   * replaced it) while it was running. Its offsets do not account for edits
+   * made since, so ignore its results and leave the active job alone.
+   */
+  if (job != self->active)
+    return;
+
   g_clear_object (&self->active);
 
   if (!(instance = g_weak_ref_get (&self->instance_wr)))
```

### What I tested

All runs were under `xvfb-run` with temporary XDG directories, on Debian 13 (GTK 4.18.6, GtkSourceView 5.16.0, GLib 2.84.4):

| Build | Reproducer |
|---|---|
| Debian package 0.4.8-1 | aborts, 3/3 |
| `0.4.8` tag, unpatched | aborts, 3/3 |
| `0.4.8` tag + patch | passes, 3/3 |
| `libspelling-0-4` 475bfe91, unpatched | aborts, 3/3 |
| `libspelling-0-4` 475bfe91 + patch | passes, 3/3 |
| `main` 00b5c192 (libdex 1.2.1, GLib 2.90.3) | passes, 3/3 |

With the patch, the shortened text is checked again afterwards ("4 underlined", the same result as `main`). `meson test` passes 4/4 (test-cursor, test-engine, test-job, test-region) on 0.4.8 and on the 0-4 branch, both before and after the patch.

The analysis, reproducer and illustrative patch were prepared with an AI assistant (Claude) and tested as described. I'm not a libspelling developer: the patch only shows where the problem is and one way to address it. Please implement the fix as you see fit.
