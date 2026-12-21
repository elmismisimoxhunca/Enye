# Upstream material

Bugs and limitations in Enye's dependencies, found while building Enye.
Each one was fixed or worked around in Enye; none has been reported upstream
yet. This directory keeps the evidence so that whoever reports them has a
reproducer and a description.

- `dependency-log.md`: one entry per case (symptom, cause, Enye workaround, commit).
- `REVIEW.md`: review of the dependencies (GTK, Pango, GtkSourceView,
  PyGObject, WebKitGTK, libspelling, pandoc, GLib), how GtkTextView handles
  tag changes, and a ranked list of possible contributions with each
  project's AI-contribution policy (section 3).
- `repro/`: standalone reproducers. More are in `tests/leak/`.
- `patches/`: patches against upstream sources, not applied in Enye.

Versions are those of Debian 13 (trixie) unless stated. "Fixed upstream"
was last checked on 2026-12-19.

## Candidates

| # | Project | Version | Symptom | Reproducer | Enye workaround | Fixed upstream? |
|---|---|---|---|---|---|---|
| 1 | GTK | 4.18.6 | `apply_tag`/`remove_tag` invalidate and re-shape the range even when no tag toggle changes; whole-buffer re-tagging costs O(document) per keystroke | REVIEW.md §2.1–2.2 (code path in `gtktextbtree.c`) | Per-line span cache, zero buffer calls for unchanged lines (c816959) | No (main, 2026-12-19) |
| 2 | GTK | 4.18.6 | Text view validation has no time budget; DEFAULT_IDLE callbacks starve on 1 MB buffers | dependency-log.md | Recovery at PRIORITY_DEFAULT, styling at HIGH_IDLE+10 (b8444b5, d8cc583, 627d064) | Yes, 4.25.0 (!10651); not in Debian 13 |
| 3 | GTK | 4.18.6 | A lone CR left after deleting "\n" keeps two lines merged; a fresh buffer with the same text splits them | `repro/gtk_textbuffer_lone_cr.py` | Engine works on GTK's actual lines (627d064, c816959) | No issue found |
| 4 | GTK | 4.18.6 | Setting `gtk-recent-files-enabled` (even to the same value; max-age is not affected) makes GtkRecentManager rewrite recently-used.xbel from a possibly stale in-memory list, losing newer entries | `repro/gtk_recent_settings_rewrite.py` | Set only on change; create the manager after startup (11f4615) | No issue found |
| 5 | GTK | 4.18.6 | IM surrounding text is the whole paragraph (O(paragraph) per keystroke with IBus); with the layout work, keystroke cost grows with paragraph length (about 8.5 ms at 300 characters, 23 ms at 3k, 46 ms at 20k) | GTK #8529; tests/perf | None possible in Enye; normal prose paragraphs are fine | Open (#8529) |
| 6 | libspelling | 0.4.8 | Clear and re-apply of a size-affecting underline tag over every checked range; ~1 s stalls on 1 MB documents (language change, toggling, many misspellings) | REVIEW.md §1.6 | Own checker without buffer tags, dictionary work on a worker (0616d24) | No |
| 7 | libspelling | 0.4.8 | A check job invalidated while running (set_enabled, language change) applies stale offsets when it finishes: abort in `_cjh_text_region_remove` if the text shrank. Crash reproduced in Apostrophe 3.2 with libspelling 0.4.8 by toggling spellcheck during edits, and standalone | `repro/libspelling_stale_job.py`; fix: `patches/libspelling-0001-engine-ignore-results-of-stale-jobs.patch` (written from code reading; the same change, in `reports/libspelling/`, was built and tested on 0.4.8 and the 0-4 branch) | Not affected (libspelling's adapter no longer used) | main: not affected (engine rewritten); the 0.4 branch head still aborts, see `reports/libspelling/` |
| 8 | WebKitGTK | 2.54.3 | First `load_html` opens the DRM nodes on the main thread: 1.0–1.2 s freeze while a runtime-suspended dGPU resumes | dependency-log.md (stack evidence) | Open the nodes in a worker first, only when a GPU is suspended (c73ac8d, 61b9f19) | No |
| 9 | WebKitGTK | 2.54 | Web process grows about 1 MB per `load_html` and only frees under system memory pressure | `repro/webkit_load_html_growth.py` | Own WebContext with MemoryPressureSettings (d58ed33) | No (by design?) |
| 10 | Mesa Vulkan loader / GDK | 25.0.7 / 4.18.6 | Vulkan probing at startup wakes a suspended dGPU: 1.2–1.5 s startup stall | dependency-log.md | `VK_LOADER_DRIVERS_DISABLE` for the suspended GPU only (6be1d1f, 61b9f19) | No |
| 11 | PyGObject | 3.50.0 | 48 bytes leaked per empty list returned with transfer container | `tests/leak/repro_pygobject_empty_list.py` | `has_tag()` instead of `get_tags()` (dc4c33b) | Not checked |
| 12 | PyGObject | 3.50.0 | `Gtk.Template.Callback` makes its widget immortal (closure never freed) | `tests/leak/repro_template_callback.py` | Weak builder scope, `repro/pygobject_template_scope.py` (branch enye-leak2) | Not checked |
| 13 | pandoc | 3.1.11 | No `--math-method` (added in 3.11); not a bug, a version gap | — | `adapt_pandoc_args` (b078b6a) | n/a |
| 14 | pandoc (Debian package) | 3.1.11 | **Security.** The default HTML template adds `<script src="https://polyfill.io/v3/polyfill.min.js?features=es6">` to every standalone page with MathJax. polyfill.io was taken over in 2024 and served malicious JavaScript. Upstream pandoc removed it from its templates in 2024; Debian 13's package still has it. With `--embed-resources`, pandoc downloads the script into the output file. Check: `echo 'x $E=mc^2$' \| pandoc -s --mathjax -t html5 \| grep polyfill` | `tests/preview/test_export_html.py` | Enye's own template without it (`data/pandoc_templates/enye.html5`, used for all standalone HTML); the preview's web view also has no network at all (closed local proxy). | Upstream yes; Debian: ask for a backport (bug against `pandoc-data`) |
| 15 | PyGObject | 3.50.0 | Python's cyclic GC runs in whichever thread crosses the allocation threshold; a collection in a worker that never touches GTK frees cycles holding closed windows, so GTK widgets are disposed and finalized off the main thread: rare SIGABRT in the statistics worker ("Garbage-collecting") | `reports/pygobject/pygobject_gc_offthread_finalize.py` (off-thread finalization 3/3 deterministic; crash within seconds) | Automatic GC off, collected on the main loop (`enye/gc_policy.py`, 3b10caf, ac9d1f6) | No (main 18f8d692 reproduces; no issue or docs found) |

WebKit bug 325185 (web process spinning in fontconfig) and the other open
WebKit, Pango and GtkSourceView items in REVIEW.md §3 are existing upstream
reports that Enye's data could support.

## Upstream reports (drafts, not filed)

Ready-to-file issue drafts, each with a reproducer, an illustrative patch (a plain diff that shows the idea, not a submission) and verification notes. Nothing has been filed. `ISSUE.md` is the text to paste; `VERIFY.md` is for us only.

| Project | Report | Reproduces on main? | Patch tested |
|---|---|---|---|
| libspelling | `reports/libspelling/`: a job dropped by `spelling_engine_invalidate_all()` still applies its results (abort in `_cjh_text_region_remove`); asks for a fix on the 0.4 branch | No: main was rewritten and isn't affected. 0.4.8 (Debian) and the 0-4 branch head abort | 0.4.8 and 0-4: reproducer passes, meson test 4/4 before and after |
| GTK | `reports/gtk/`: setting `gtk-recent-files-enabled` to its current value rewrites the recent list and drops entries other apps just added (candidate #4 above; max-age is not affected) | Yes (main d16ea381) | main: reproducer passes, 4 related tests OK before and after |
| GtkSourceView | `reports/gtksourceview/`: a search context with no search text removes its tag after every insertion, one extra paragraph layout per keystroke | Yes (master 743bb9b7) | master: 2 -> 1 layouts per keystroke, meson test 38/38 before and after |
| PyGObject | `reports/pygobject/`: Python's cyclic GC, run in a worker that never touches GTK, finalizes closed GTK widgets in that worker (candidate #15 above); asks to defer the last unref to the main context, opt-in | Yes (main 18f8d692): off-thread finalization 3/3, crash 3/3 | main, opt-in enabled: reproducer passes 3/3 (deterministic and 30 s natural); PyGObject test suite not run |

Policies for all four: disclose AI use in the issue (the drafts do); no Co-authored-by/Assisted-by trailers; the reporter answers review comments personally.

## Apostrophe

Enye is a fork of Apostrophe. Findings that apply to Apostrophe itself:
- the parser's pipe deadlock and orphaned multiprocessing workers;
- whole-buffer `remove_tag` on every keystroke;
- closed windows that are never destroyed and keep their WebKit process;
- the preview spinner animating off-screen while the preview is closed;
- `--math-method` needing pandoc ≥ 3.11 (#694);
- the link between #693 and WebKit 325185.
- **security:** the preview (and HTML export) loads `https://polyfill.io/...`
  from pandoc's default template on Debian 13 whenever the document has
  math, in a web view with script message handlers into the app.

**Apostrophe bans AI-generated issues and code.** These items must be
written by the user personally, in their own words, after reading this
material. Do not paste text from these files into an Apostrophe report.

## Policies

Most projects above accept AI-assisted contributions with disclosure; see the
"Policy" column in REVIEW.md §3. In short: disclose AI use, keep changes
narrow, the human submitting must understand and test the change, and review
replies are written by the human. libadwaita and Apostrophe ban AI-generated
contributions.
