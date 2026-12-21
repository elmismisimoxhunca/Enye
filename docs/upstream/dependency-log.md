# Dependency log

One entry per case where a dependency's behaviour forced a fix or workaround in Enye (Debian 13 versions). Reproducers are in `repro/` or `tests/leak/`; commits are in this repository.

## GTK 4.18.6 — GtkTextBuffer line structure depends on edit history with lone CR
- Repro: repro/gtk_textbuffer_lone_cr.py — set_text("a\r\nb") (2 lines), delete the "\n" -> text "a\rb" with 1 line; a fresh buffer with "a\rb" has 2 lines.
- Cause: GtkTextBTree splits lines (pango_find_paragraph_boundary) only on insertion; deleting text never re-splits, so a CR left behind stays mid-line.
- Enye workaround: the incremental engine works on GTK's actual lines (never re-splits text itself); the tests build their reference from the buffer's lines. Fresh-buffer cross-check skipped when CR/U+2029 present.
- Commits: 627d064 (engine), c816959 (span cache). Not fixed upstream as of 2026-12-19 (no issue found).

## GTK 4.18.6 — apply_tag/remove_tag invalidate layout even when nothing changes
- Repro: any remove_tag of a size-affecting tag over a range with no such tag -> the range is invalidated and re-shaped (gtktextbtree.c _gtk_text_btree_tag has no early exit). Apostrophe's whole-buffer remove_tag per keystroke => whole-document Pango re-shape.
- Workaround in Enye: per-line span cache; lines whose spans are unchanged get zero buffer calls; focus-mode tag made colour-only (not size-affecting). Commit c816959.
- Upstream: not filed; GTK 4.25 has related work (!10631, !10642, !10651) but not this early exit.

## GTK 4.18.6 — incremental validation has no time budget; DEFAULT_IDLE callbacks starve on 1 MB buffers
- Found by the save agent: idle callbacks at DEFAULT_IDLE wait behind GtkTextView validation of large buffers.
- Workaround: recovery delivery at PRIORITY_DEFAULT (b8444b5, d8cc583); styling of edits at HIGH_IDLE+10 (627d064). Verified background styling completes on 1 MB (gaps probe: all actions < 40 ms max gap).
- Upstream: fixed by !10651 in 4.25.0 (2 ms deadline). Not in Debian 13.

## libspelling 0.4.8 — 0.8-1.0 s main-loop stalls on 1 MB documents
- Evidence: watchdog agent, py-spy native stacks (GTask callback, g_object_unref). Also its underline tag is size-affecting.
- Workaround: Enye no longer uses libspelling's TextBufferAdapter: its own checker draws squiggles without buffer tags and does all dictionary work on a worker thread (0616d24, merged in fb86bb4).
- Also: a check job that finishes after spelling_engine_invalidate_all() (set_enabled, language change) applies stale offsets; if the text shrank meanwhile the process aborts in _cjh_text_region_remove ("assertion failed: (offset < region->length)"). Crash reproduced in Apostrophe 3.2 with libspelling 0.4.8 by toggling spellcheck during edits (focus mode toggled the checker; it did not recur in 23 runs once focus mode stopped toggling it), and standalone with repro/libspelling_stale_job.py (2 aborts in 6 runs). Proposed fix: patches/libspelling-0001-engine-ignore-results-of-stale-jobs.patch, written from code reading; the same change in reports/libspelling/ was built and tested on 0.4.8 and the 0-4 branch. libspelling main is not affected (its engine was rewritten); the 0.4 branch head still aborts: see reports/libspelling/.

## WebKitGTK 2.54.3 — first load_html opens DRM nodes synchronously on the main thread
- Evidence: 1.05-1.22 s freeze at first preview while a runtime-suspended nouveau dGPU resumes (state D, wchan msleep). WEBKIT_WEB_RENDER_DEVICE_FILE does not avoid it.
- Workaround: open the DRM nodes in a worker thread before creating the web view, only when a GPU is suspended. Commits c73ac8d, 61b9f19.

## Mesa Vulkan loader / GDK 4.18 — startup and dmabuf probing wake a suspended dGPU
- Evidence: 1.2-1.5 s Vulkan-renderer startup stall (startup agent, real display).
- Workaround: gpu_warmup sets VK_LOADER_DRIVERS_DISABLE for a suspended GPU whose driver drives no awake GPU; launched apps get the original env. Commits 6be1d1f, 61b9f19.

## pandoc 3.1.11 (Debian 13) — no --math-method (needs >= 3.11)
- Upstream Apostrophe 3.5 passes --math-method, so its preview is broken on Debian 13. Not a pandoc bug.
- Workaround: child_processes.adapt_pandoc_args rewrites it to --mathjax/--katex when unsupported. Commit b078b6a.

## Apostrophe (fork base) — parser pipe deadlock and orphaned multiprocessing workers
- Evidence: stall recorder caught both sides blocked in sock_alloc_send_pskb on upstream code; ~36 orphan workers accumulated during this session after kills.
- Fixed by design: no multiprocessing (627d064 engine, 30ff3a5 stats). Strict no-orphan test enabled (8c64511).

## GTK 4.18: setting gtk-recent-files-enabled rewrites recently-used.xbel from a stale in-memory list
- Dependency: GTK 4.18.6 (GtkRecentManager / GtkSettings)
- Reproducer: repro/gtk_recent_settings_rewrite.py (modes mgr-set-spin, enabled-only): create Gtk.RecentManager, then set
  Gtk.Settings gtk-recent-files-enabled to its current value -> the file is rewritten (4817 -> 5219 bytes).
  If the file changed on disk after the manager loaded it (another app, or the test writing it), the newer
  entries are overwritten with the manager's older list (watchdog recents test: 3000 entries -> 0).
- Cause: the manager listens to notify::gtk-recent-files-enabled (not max-age), marks itself dirty and writes its list;
  GObject notifies even for a same-value set; the write does not reload/merge the on-disk file first.
- Workaround: set only on real change, and create the RecentManager lazily after do_startup applied them.
- Commit: 11f4615
- Upstream candidate: yes (GTK: ignore same-value notify / reload before writing).

## PyGObject 3.50 — 48 bytes leaked per empty list returned with transfer container
- Repro: tests/leak/repro_pygobject_empty_list.py (TextIter.get_marks(), Widget.list_mnemonic_labels() on empty results: "malloc 48.0 B/call"; strv returns don't leak).
- Effect in Enye: TextIter.get_tags() once per keystroke in untagged text, about 14 MB over a day of typing.
- Workaround: ask has_tag() for the ten styling tags instead. Commit dc4c33b.

## PyGObject 3.50 + GTK 4 — Gtk.Template.Callback makes its widget immortal
- Repro: tests/leak/repro_template_callback.py ("WithCallback: 200/200 still alive").
- Cause: the closure PyGObject's builder scope gives GTK is never freed and holds the handler bound to the instance.
- Effect in Enye: about 2.5 MB per closed document stays in memory.
- Workaround: a builder scope whose closures hold the instance weakly (repro/pygobject_template_scope.py); being finished in the enye-leak2 branch.

## WebKitGTK 2.54 — web process grows about 1 MB per load_html and gives nothing back
- Repro: repro/webkit_load_html_growth.py [limit_mb] (prints the web process RSS every 20 loads).
- Effect in Enye: preview shown for 10 minutes, web process 150 -> 350 MB.
- Workaround: own WebContext with MemoryPressureSettings (300 MB limit, polled every 5 s): stays at about 140-215 MB. Commit d58ed33.

## pandoc 3.1.11 (Debian 13): default HTML template loads polyfill.io

- Symptom: every standalone HTML page with MathJax (Enye's preview, HTML
  export) contains `<script src="https://polyfill.io/v3/polyfill.min.js?features=es6">`.
  polyfill.io was taken over in 2024 and served malicious JavaScript to the
  sites that used it. In the preview this script would run in a web view
  that has script message handlers into Enye; in a self-contained export
  pandoc downloads it into the user's file. A load waiting on it also kept
  the preview spinning for 30 s when the network stalled (two stress runs
  failed this way at the same minute, during a network outage).
- Check: `echo 'x $E=mc^2$' | pandoc --standalone --mathjax -t html5 | grep polyfill`.
- Upstream: pandoc removed polyfill.io from its templates in 2024 (newer
  than 3.1.11). Debian: worth a bug against pandoc-data asking for the
  template fix in stable.
- Enye: `data/pandoc_templates/enye.html5` (pandoc's template without the
  line) for every standalone HTML conversion (`child_processes.add_html_template`);
  the preview's web view uses an ephemeral network session whose proxy is a
  closed local port, so no page can reach the network at all. Tests:
  `tests/preview/` (a local server referenced by the document sees no
  request; exports made with no network contain no polyfill).

## Python 3.13 + PyGObject 3.50 + GTK 4: the cyclic GC finalizes GTK objects in worker threads

- Symptom: rare SIGABRT. Captured once with faulthandler in the statistics GTK
  test (2026-12-20, about 1 in 50 runs): the crashing thread is Enye's
  statistics worker, in state "Garbage-collecting", while the main thread
  iterates the main loop. Core kept (no gdb on this machine to read it).
- Cause: Python runs a cyclic collection in whichever thread allocates past
  the threshold. Closed windows are freed through reference cycles, so a
  collection in a worker can drop the last reference to GTK widgets and
  finalize them off the main thread, which GTK does not support.
- Upstream candidate: PyGObject could defer finalization of GTK objects to
  the main context when the last reference goes away in another thread
  (the same problem has been discussed for GStreamer/GLib objects). Not
  filed. Draft report, standalone reproducer (crashes in seconds) and an
  illustrative opt-in patch: `reports/pygobject/`.
- Enye: `enye/gc_policy.py`: automatic collection off, the main loop
  collects on a low-priority timer in Python's own proportions. Test:
  `tests/test_gc_policy.py` (no collection in a worker; cycles still freed).
