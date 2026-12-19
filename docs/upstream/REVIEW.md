# Enye: review of upstream dependencies (2026-12-19)

This is research only. Nothing was posted or filed anywhere.

Method:
- Read the source of GTK 4.18.6, GtkSourceView 5.16.0 and libspelling 0.4.8, cloned into this folder.
- Compared them with GTK `main`, GtkSourceView `master` and libspelling `main`.
- Queried the GNOME GitLab API, WebKit Bugzilla and the projects' NEWS/CONTRIBUTING files.
- Two parallel research agents collected the issue and policy data. Their results are folded in below.
- Points marked **(inference)** are my reasoning and weren't confirmed upstream.

## TL;DR

- **The freeze is self-inflicted and avoidable on GTK 4.18.** Apostrophe calls `remove_tag()` over the whole buffer with *size-affecting* tags: weight, style, justification, indent and wrap-mode all count, even when set to the default values. Each such call invalidates every paragraph. GtkTextView then re-shapes the whole document with Pango in idle validation, on every keystroke. GTK has no "nothing changed" early exit, so the call costs this even when the markup is identical. Details and engine guidance are in §2.
- **GTK 4.25.x (development; stable 4.26 expected around March 2027) and GtkSourceView 5.23 contain large TextView/tag performance work by Christian Hergert** (Oct–Dec 2026). None of it reaches Debian 13. Enye has to work around these problems itself.
- **The best upstream patch candidate** (GTK, which accepts disclosed AI-assisted work): add a no-op early exit in `_gtk_text_btree_tag()`, so `apply_tag`/`remove_tag` invalidate nothing when no toggle changes. It still isn't on `main`.
- **GLib and GTK explicitly forbid `Co-authored-by:`/`Assisted-by:` trailers.** The session's default "Co-Authored-By: Claude …" line must NOT be used for commits sent to them. Pandoc instead *requires* disclosure in the commit message. Apostrophe and libadwaita ban AI-generated contributions entirely.
- **Preview freezes (#693/#687)**: the strongest lead is WebKit bug 325185. The web process spins at 100% when fontconfig's cache holds entries without a family name, which Chrome/Brave write. Separately, Apostrophe 3.5 passes `--math-method`, which needs pandoc ≥ 3.11, while Debian has 3.1.11. Keep `--mathjax`.

---

## 1. Per-dependency review

Version columns: "Debian 13" is what is installed here (dpkg). "Latest" is as of 2026-12-19.

| Dependency | Debian 13 | Latest stable | Latest dev |
|---|---|---|---|
| GTK 4 | 4.18.6 | 4.24.2 (2026-11-22) | 4.25.1 (2026-11-20) |
| libadwaita | 1.7.6 | 1.10.0 (2026-09-14) | — |
| Pango | 1.56.3 | 1.58.3 (2026-12-04) / 1.59.0 (2026-12-05; I couldn't confirm whether 1.59.0 counts as stable) | — |
| GtkSourceView | 5.16.0 | 5.22.1 (2026-12-14) | 5.23.0 unreleased |
| PyGObject | 3.50.0 | 3.58.2 (2026-12-13) | 3.59.0 (2026-11-27) |
| WebKitGTK | 2.54.3 | 2.54.5 (2026-12-14) | 2.55.2 (2026-12-18) |
| libspelling | 0.4.8 | 0.4.11 (2026-11-07) | main (moving toward a 1.0 ABI, uses libdex) |
| pandoc | 3.1.11.1 | 3.15 (2026-12-16) | — |
| GLib | 2.84.4 | 2.90.3 (2026-12-18) | 2.91.1 |
| Python | 3.13.5 | — | — |

### 1.1 GTK 4: TextView, TextBuffer, TextTag

**Known issues and merge requests relevant to Enye**

Text performance:

| Item | Status / fixed in | Relevance |
|---|---|---|
| [!10591](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10591) "textview: avoid work for large paragraphs" | merged; 4.25.0 | Renders only the visible part of a huge paragraph; shapes the cursor line once instead of twice. |
| [!10631](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10631) "textbuffer: speed up tag removal" | merged; 4.25.0 | Tag removal on long lines was quadratic. This is exactly Apostrophe's pattern. |
| [!10642](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10642) "Avoid layout invalidation for unused tags" | merged; 4.25.0 | Changing a property of a tag nobody uses no longer clears the whole display cache. |
| [!10646](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10646) word-boundary cache stamp | merged; 4.25.0 | Fewer Pango attribute recomputations. |
| [!10651](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10651) "Reduce chances GtkTextView will cause long stalls…" | merged; 4.25.0 | Incremental validation gets a ~2 ms deadline. Adds `gtk_text_iter_forward_to_tag_toggle_with_limit()`. |
| [!10648](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10648) linecache cleanup capped at 1 ms | merged; 4.25.0 | |
| [!10778](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10778) linecache invalidation correctness | merged 2026-12-04; not yet tagged | |
| [#6057](https://gitlab.gnome.org/GNOME/gtk/-/issues/6057) / [!6334](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/6334) queue_allocate during snapshot | fixed in 4.25.1 | |
| [#8529](https://gitlab.gnome.org/GNOME/gtk/-/issues/8529) IM surrounding text is the whole paragraph, so typing in long paragraphs is slow | **open**; maintainers said "fixes would be welcome" | Directly hits Enye's ~1000-char paragraphs with IBus. |
| [#8528](https://gitlab.gnome.org/GNOME/gtk/-/issues/8528) `get_iter_at_location` slow with much invisible text | open | |
| [#8572](https://gitlab.gnome.org/GNOME/gtk/-/issues/8572) invisible-tag redraw artifacts | open | |
| [#8346](https://gitlab.gnome.org/GNOME/gtk/-/issues/8346) visible line index abort with invisible text | closed; fix [!10228](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10228) still open | |
| [pango#763](https://gitlab.gnome.org/GNOME/pango/-/issues/763) cursor movement in long paragraphs (was gtk#5764) | open | |
| [#2519](https://gitlab.gnome.org/GNOME/gtk/-/issues/2519) WRAP_WORD_CHAR shrink slow | open | |

Not filed anywhere yet (found by reading the source):
- `_gtk_text_btree_tag()` has **no no-op early exit**.
- The `seen_invisible` slow path is **sticky**.
- `size_only` line displays aren't cached, so a line is shaped twice: once to size it, once to draw it.

See §2 for all three.

Scrolling:
- [#7507](https://gitlab.gnome.org/GNOME/gtk/-/issues/7507) scroll-to-mark sometimes fails (open).
- #7822 no scroll when the preedit wraps (open).
- #7989 fixed in 4.25.1.
- #2613 jump on Enter with top-margin, fixed in 4.19.3.
- Apostrophe [#631](https://gitlab.gnome.org/World/apostrophe/-/issues/631) panes shift while typing (open). Likely related to the height changes from re-validating paragraphs above the viewport (`changed_handler()` adjusts `yoffset`) **(inference)**.

Dead keys and IME on X11:
- [#7205](https://gitlab.gnome.org/GNOME/gtk/-/issues/7205) closed as intended. In GTK 4, a non-composing dead-key sequence beeps and keeps the preedit. The `invalid-composition` signal arrived in 4.21.0.
- Open: #7289, #7285, #7201.
- [!10540](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10540) "reset the IM context on any text change" is open. It matters because Enye changes text programmatically.
- #7160 slow entries on X11 + NVIDIA (open), attributed to the IM.

NVIDIA and X11 rendering:
- On X11, GTK 4.18 uses the `ngl` renderer. Vulkan is the default only on Wayland, since 4.16.
- [#6772](https://gitlab.gnome.org/GNOME/gtk/-/issues/6772) NVIDIA needs `GDK_DEBUG=gl-glx` (open).
- #8582 file chooser freezes on X11 + NVIDIA (open; maintainers call it an NVIDIA bug). This affects Enye's Open/Save dialogs.
- #8550 the GL renderer wakes the discrete NVIDIA GPU. The reporter has the same GTX 1650 Ti hybrid setup.
- #7117 Vulkan idle CPU on NVIDIA, closed as an NVIDIA issue.

**AI policy** ([CONTRIBUTING.md § AI Contribution Policy](https://gitlab.gnome.org/GNOME/gtk/-/blob/main/CONTRIBUTING.md#ai-contribution-policy)): AI assistance is allowed with disclosure.
- "Always disclose the use of LLM/GenAI tools when creating an issue or a merge request. Do not include trailers like "Co-authored-by:" or "Assisted-by:" in commit messages, since they serve as free advertising for AI companies."
- "Do **NOT** feed the review feedback to an LLM/GenAI tool."
- Changes must be narrow, understood and tested.

**Process**: issues and MRs go to gitlab.gnome.org/GNOME/gtk, which has issue templates. There's no CLA and no DCO.

### 1.2 Pango

- **Issues**:
  - [#884](https://gitlab.gnome.org/GNOME/pango/-/issues/884) and #762 were closed. The maintainer's position is that PangoLayout is meant for normal-sized paragraphs.
  - 1.57.x has no layout performance changes.
  - **1.59.0** adds "avoid repeated work when wrapping large layouts" (!933) and "allow shaping parts of large paragraphs" (!937).
  - GTK 4.23.2 and later require Pango ≥ 1.58.
- **AI policy**: none found. There's no CONTRIBUTING file; I checked README, NEWS and docs/.
- **Process**: [GitLab issues](https://gitlab.gnome.org/GNOME/pango/-/issues) and MRs. No CLA or DCO.

### 1.3 GtkSourceView 5

- **Releases**:
  - 5.16 to 5.20 have no highlighting performance work.
  - 5.22.0 cut per-line timer allocations and UTF-8 rescans.
  - **5.23 (unreleased, needs GTK 4.25)** includes:
    - diff-based tag updates ([!463](https://gitlab.gnome.org/GNOME/gtksourceview/-/merge_requests/463), `gtksourcetagplan.c`);
    - deadline-bounded parsing and tagging ([!468](https://gitlab.gnome.org/GNOME/gtksourceview/-/merge_requests/468));
    - highlighting moved out of snapshot (!444);
    - async language preparation (!472);
    - a large-file and long-line policy for the file loader (!474, #208);
    - a fix for long-line search, #415;
    - Markdown task lists and the `1)` list form (#329).
- **Maintenance risk**: the 5.22 NEWS says maintenance is "ad hoc" and depends on funding.
- **AI policy**: none found (CONTRIBUTING.md, README). CONTRIBUTING points to the [GNOME handbook](https://handbook.gnome.org/development/commit-messages.html).
- **Process**: [GitLab issues](https://gitlab.gnome.org/GNOME/gtksourceview/-/issues) and MRs. No CLA or DCO.

### 1.4 PyGObject

- **Issues**:
  - Python 3.14 support arrived in **3.54.0** (!433). Debian's 3.50 predates it.
  - 3.53.0 fixed the asyncio selector on 3.13.
  - 3.59.0 adds free-threading support.
  - Open: #773 (SIGSEGV at Python 3.14 shutdown from a GDBus worker), #697 (3.14 asyncio deprecations).
- **Multiprocessing / fork**:
  - [Apostrophe #669](https://gitlab.gnome.org/World/apostrophe/-/issues/669): Python 3.14 defaults to `forkserver` on Linux. The worker target was a bound method on a GObject (`ApostropheTextView`), which can't be pickled.
  - Fixed upstream in Apostrophe 3.5 (commit 079cfd78) by moving the targets into standalone modules.
  - Separately, since Python 3.12, `os.fork()` in a multi-threaded process (any GLib app: GDBus, dconf, gvfs threads) emits a DeprecationWarning about possible deadlocks (general Python knowledge; not looked up today). Forking a GTK process isn't safe in general.
  - **Recommendation**: Enye should not use `multiprocessing` with `fork`. Use a thread for pure-string parsing, or an incremental main-loop parser.
- **AI policy**: none found (README.rst, docs/, .gitlab/).
- **Process**: [GitLab issues](https://gitlab.gnome.org/GNOME/pygobject/-/issues). No CLA or DCO.

### 1.5 WebKitGTK (6.0 API)

- **Debian**:
  - Debian ships `disable-nvidia-dmabuf.patch`, which turns off the DMA-BUF renderer when the main GPU is NVIDIA. Upstream rejected it as WONTFIX ([bug 262607](https://bugs.webkit.org/show_bug.cgi?id=262607)).
  - On this hybrid AMD+NVIDIA laptop the main device is probably the AMD GPU, so the patch probably doesn't trigger **(inference)**.
- **Open bugs in the 2.54 series**:

  | Bug | Problem |
  |---|---|
  | [325185](https://bugs.webkit.org/show_bug.cgi?id=325185) | Web process at 100% in `SkFontMgr_fontconfig GetFamilyNames()` when the fontconfig cache has family-less entries (Chrome/Brave write these); workaround: `rm -rf ~/.cache/fontconfig` |
  | [327035](https://bugs.webkit.org/show_bug.cgi?id=327035) | NVIDIA compositor thread spins at 100% on 2.54.1 |
  | [335752](https://bugs.webkit.org/show_bug.cgi?id=335752) | `WEBKIT_DISABLE_DMABUF_RENDERER=1` loses content after first paint (2.54 regression), which breaks the usual NVIDIA workaround |
  | [329288](https://bugs.webkit.org/show_bug.cgi?id=329288) | `WEBKIT_DISABLE_COMPOSITING_MODE=1` gives a black view on NVIDIA; fix in [PR #78687](https://github.com/WebKit/WebKit/pull/78687) |
  | 336732 | NVIDIA + Xwayland: requestAnimationFrame stops |
  | 327542 | NVIDIA EGL teardown crash |
  | 289886 | WebKitGTK wakes the discrete GPU |

  2.54.2 fixed the backdrop-filter CPU/memory blow-up (328366/327701). 2.54.4 added a workaround for the NVIDIA fence fd leak. 2.54 replaced the TextureMapper compositor with a Skia-based one.
- **Apostrophe preview issues**:
  - [#693](https://gitlab.gnome.org/World/apostrophe/-/issues/693): Flatpak, GNOME 51 runtime, AMD/Intel, endless spinner, WebKitWebProcess at 100%. No root cause confirmed; likely WebKit 325185 **(inference)**.
  - [#687](https://gitlab.gnome.org/World/apostrophe/-/issues/687) was triggered by starting Brave and fixed by clearing the fontconfig cache, which matches 325185 **(inference)**.
  - [#694](https://gitlab.gnome.org/World/apostrophe/-/issues/694): `--math-method` passed to an older pandoc. Confirmed.
  - [#638](https://gitlab.gnome.org/World/apostrophe/-/issues/638): preview scroll freezes on GTK 4.18.6/GL. Open, cause unknown.
- **Mitigations for Enye**:
  - Detect a WebKitWebProcess stall with a load timeout and show an error instead of spinning forever.
  - Document the fontconfig-cache workaround.
  - Don't rely on `WEBKIT_DISABLE_DMABUF_RENDERER` on 2.54 (bug 335752).
  - Update the preview incrementally, e.g. replace the body over the JS bridge instead of calling `load_html` per update **(inference; not measured)**.
- **AI policy** ([webkit.org/webkit-ai-tool-use-policy](https://webkit.org/webkit-ai-tool-use-policy/)):
  - "AI tools are allowed and encouraged in WebKit development… The policy for AI tool use in WebKit is centered around human understanding."
  - "There must be a contributor in the development loop for every pull request."
  - Regression tests must fail without the change and pass with it.
- **Process**:
  - Every change needs a bug on [bugs.webkit.org](https://bugs.webkit.org) (security bugs go in the Security component).
  - Submit a GitHub PR to WebKit/WebKit using `Tools/Scripts/git-webkit pr`, following the commit template (title, bug URL, "Reviewed by NOBODY (OOPS!).", per-file changelog).
  - No CLA or DCO was found.

### 1.6 libspelling

- **Behaviour (0.4.8, `lib/spelling-engine.c: spelling_engine_job_finished()`)**:
  - Checking runs in a thread (`g_task_run_in_thread`).
  - On completion, for each checked fragment it calls `clear_tag` (= `gtk_text_buffer_remove_tag`) and then re-applies mistakes.
  - The misspelling tag sets `underline=PANGO_UNDERLINE_ERROR`, which GTK classifies as *size-affecting*. So every checked fragment's paragraphs are re-wrapped each pass, even when the results didn't change.
  - `spelling_engine_invalidate_all()` (language change, enable) clears the tag over the whole buffer, which means a full-document relayout.
  - `main` (be42cb17, "try harder to avoid long spelling stalls") batches the result application under a deadline but **still does clear-then-apply** (`spelling-engine.c` on main, around lines 305–311).
- **Releases**:
  - 0.4.9: better discovery of the no-spell-check tag; text-region fixes.
  - 0.4.11: words invalidated after deletion; false-positive fix (#28); crash fix (#30).
  - Still open: #29 straight-apostrophe contractions are split into two words (relevant for English Markdown), #31 multilingual checking.
- **AI policy**: none found.
- **Process**: [GitLab issues](https://gitlab.gnome.org/GNOME/libspelling/-/issues), maintained by Christian Hergert, the same person doing the GTK and GtkSourceView text performance work. No CLA or DCO.

### 1.7 pandoc

- **Version gap**: 3.1.11 vs 3.15.
  - `--math-method` exists only from 3.11, and MathML became the default math output in 3.11 ([#11751](https://github.com/jgm/pandoc/issues/11751)).
  - `--syntax-highlighting` was added in 3.8, and `--highlight-style` is deprecated.
  - The commonmark/markdown reader is much faster in 3.12 (quadratic inline-HTML parsing fixed); 3.15 fixed quadratic void-element parsing.
  - **Enye guidance**: keep `--mathjax`; feature-detect the pandoc version; surface pandoc errors (Apostrophe #615).
- **AI policy** ([PR template](https://github.com/jgm/pandoc/blob/main/.github/pull_request_template.md)): "If you have used AI in the production of this PR, this should be disclosed in the commit message. We expect that you have carefully inspected and understood any code changes. We do not accept PRs from autonomous AI agents."
- **Process**:
  - Issues go to [GitHub](https://github.com/jgm/pandoc/issues); discuss larger changes in Discussions first.
  - One commit per PR; run `cabal test --ghc-option=-Werror`.
  - No CLA or DCO.

### 1.8 GLib / GIO

- **Relevant**:
  - Forking a process that has GLib worker threads, as `multiprocessing` does, is unsafe (see 1.4).
  - `GSubprocess`, or Python threads plus `GLib.idle_add` to return to the main thread, is the supported pattern.
  - I found no specific open GLib bug for Enye.
- **AI policy** ([CONTRIBUTING.md § AI contribution policy](https://gitlab.gnome.org/GNOME/glib/-/blob/main/CONTRIBUTING.md#ai-contribution-policy)):
  - "GLib is a project by humans for humans. We prefer contributions that are produced by human creativity, we expect a human to take full responsibility for each contribution…"
  - "Always disclose the use of LLM/GenAI tools when creating an issue or a merge request. Do not include trailers like "Co-authored-by:" or "Assisted-by:" in commit messages…"
  - "Do **not** feed review comments to an LLM/GenAI tool to get it to update your merge request for you unattended."
  - Maintainers "Reject changes that appear to be unverified LLM/GenAI output."
- **Process**: GitLab issues and MRs. No CLA or DCO.

### 1.9 Other policies, for completeness

- **libadwaita** ([CONTRIBUTING.md](https://gitlab.gnome.org/GNOME/libadwaita/-/blob/main/CONTRIBUTING.md#use-of-generative-ai)): "This project does not allow contributions generated by large languages models (LLMs) and chatbots… applies to all parts of the projects, including… code, documentation, issues, and artworks." Translating text into English is the only exception.
- **Apostrophe**: README "Use of Generative AI" bans LLM-generated contributions, including issues. The maintainer enforced it in #674.
- **GNOME-wide**: there is no project-wide policy ([Discourse thread](https://discourse.gnome.org/t/does-gnome-has-an-official-stance-on-llm-usage/34364): "individual project's policies are all we have").
- **Flathub** ([requirements § Generative AI policy](https://docs.flathub.org/docs/for-app-authors/requirements)):
  - AI-generated material in an app must be disclosed.
  - "Flathub manifests must not contain AI-generated or AI-assisted content."
  - "AI tools or agents must not open or automate Flathub submission pull requests, or generate their commit messages, descriptions, review comments, or replies."

## 2. Deep dive: how GtkTextView / GtkTextLayout handle tag changes

Sources read:
- GTK tag `4.18.6` (cloned to `upstream-review/gtk/`)
- GtkSourceView tag `5.16.0` (`upstream-review/gtksourceview/`)
- libspelling tag `0.4.8` (`upstream-review/libspelling/`)
- GTK `main` and GtkSourceView `master` as of 2026-12-19, for comparison

File:function references are for GTK 4.18.6 unless stated otherwise.

### 2.1 Call path of `gtk_text_buffer_apply_tag()` / `remove_tag()`

1. `gtk/gtktextbuffer.c: gtk_text_buffer_apply_tag()` → `gtk_text_buffer_emit_tag()` emits `::apply-tag` / `::remove-tag`. That is one GObject signal emission per call, plus PyGObject marshalling from Python.
2. The default handlers `gtk_text_buffer_real_apply_tag()` / `gtk_text_buffer_real_remove_tag()` call `gtk/gtktextbtree.c: _gtk_text_btree_tag (start, end, tag, add)`.
3. `_gtk_text_btree_tag()` does the following:
   - It calls `queue_tag_redisplay (tree, tag, &start, &end)` **before** modifying anything.
   - It collects every toggle of the tag inside `[start, end)` with `gtk_text_iter_forward_to_tag_toggle()`, which is a B-tree walk. It then unlinks the toggles one by one.
     - Each unlink calls `segments_changed()` and rescans the line from its start. An in-code FIXME admits this.
     - With many toggles on one long line, this becomes quadratic.
     - GTK `main` fixed this in commit cc15fa6d, "textbuffer: speed up tag removal" ([MR !10631](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10631)). It first ships in **4.25.0**.
   - It inserts at most two new toggle segments and runs `cleanup_line()`.
   - It calls `queue_tag_redisplay()` **again** after modifying.
4. **There is no "nothing changed" early exit.** Suppose the range already has the requested state, for example `remove_tag` over text that doesn't carry the tag. Nothing is modified, but both `queue_tag_redisplay()` calls still run over the whole `[start, end)`.
   - This is still true on GTK `main` as of 2026-12-19.
   - Commit 68971408 ([MR !10642](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10642), 4.25.0) only added an early exit in `tag_changed_cb()` for tags not present in the tree. That fixes tag *property* changes, not apply/remove.

### 2.2 What gets invalidated: `queue_tag_redisplay()`

`queue_tag_redisplay()` classifies the tag using two functions in `gtk/gtktextattributes.c`:

| Tag sets any of… | Classified by | Effect |
|---|---|---|
| font (family/size/**weight**/**style**/…), scale, justification, left/right margin, indent, rise, pixels-above/below/inside-wrap, line-height, tabs, **underline**, overline, wrap-mode, **invisible**, font-features, letter-spacing, text-transform | `_gtk_text_tag_affects_size()` | `_gtk_text_btree_invalidate_region()` → `gtk_text_layout_invalidate()`. **Every GtkTextLine (paragraph) touched by the range** gets `_gtk_text_line_invalidate_wrap()`: its height and width become unknown and its cached GtkTextLineDisplay (PangoLayout plus render node) is dropped. Emits `::invalidated`. |
| only foreground/background/strikethrough/paragraph-background/fallback/*-rgba/show-spaces | `_gtk_text_tag_affects_nonsize_appearance()` | `redisplay_region()` → `gtk_text_layout_changed (y, h, h)` drops the cached displays in that y-range and queues a redraw. **No re-wrap and no height recomputation**; only lines that are actually drawn get rebuilt. Special case in `gtktextlinedisplaycache.c: gtk_text_line_display_cache_invalidate_y_range()`: when `y == 0 && old == new` (a range starting at line 0), the **whole** cache is dropped. |
| nothing visual | — | nothing |

Consequences:
- **The unit of invalidation is the paragraph (GtkTextLine), never a sub-range.**
  - Any size-affecting tag change inside a 1000-char paragraph means Pango must itemize, shape and wrap that whole paragraph again.
  - Typing already costs one such relayout per keystroke. Every extra size-affecting tag change on the paragraph adds about one more.
- **A size-affecting tag applied to or removed from the whole buffer invalidates every paragraph.** The view must then re-wrap the entire document (see 2.3), even if nothing visually changed.
- Tags that set `weight` or `style` are size-affecting even when the values are the defaults, e.g. `foreground='gray', weight=NORMAL, style=NORMAL`. `underline`, which libspelling's misspelling tag uses, is also size-affecting.
- Changing a tag *property* emits `GtkTextTagTable::changed` → `gtktextbtree.c: tag_changed_cb()`.
  - Size-affecting tag: everything from the tag's first toggle to its last toggle is invalidated.
  - Color-only tag: GTK 4.18 calls `gtk_text_layout_changed (layout, 0, height, height)`, which drops the whole display cache, **even if the tag is unused**. Fixed by !10642 in 4.25.0.

### 2.3 How invalidation becomes work: validation in GtkTextView

See `gtk/gtktextview.c`: the long comment near the top, then `gtk_text_view_invalidate()`, `first_validate_callback()`, `incremental_validate_callback()` and `changed_handler()`.

- `::invalidated` → `gtk_text_view_invalidate()` installs two idles:
  - `first_validate_callback` at `GTK_PRIORITY_RESIZE - 2`. It calls `gtk_text_view_validate_onscreen()` → `gtk_text_layout_validate_yrange()`, which synchronously re-wraps the invalid paragraphs **on screen**.
  - `incremental_validate_callback` at `GTK_TEXT_VIEW_PRIORITY_VALIDATE` (`GDK_PRIORITY_REDRAW + 5`).
    - It calls `gtk_text_layout_validate (layout, 2000)`, which re-wraps invalid paragraphs **anywhere in the buffer**, about 2000 px of height per idle iteration, until everything is valid.
    - In 4.18 there is **no time limit**, and paragraphs that are invisible (zero height) consume no budget.
    - GTK `main` added a ~2 ms deadline: commit 790f6a8d, [MR !10651](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10651), 4.25.0.
- Re-wrapping one paragraph follows this path: `gtk_text_layout_wrap()` → `gtk_text_layout_get_line_display (…, size_only=TRUE)` → `gtktextlinedisplaycache.c: gtk_text_line_display_cache_get()` → `gtktextlayout.c: gtk_text_layout_create_display()`.
  - `create_display()` walks every segment of the paragraph.
  - For **every char segment** it calls `get_style()`, which allocates a new GtkTextAttributes and merges all active tags (`_gtk_text_attributes_fill_from_tags()`). Every tag toggle splits char segments, so more toggles mean more of these calls.
  - It then builds PangoAttributes and calls `pango_layout_set_text/set_attributes/get_extents`, i.e. a full itemize + shape + line-break of the paragraph.
- **`size_only` displays are not cached.** `cache_get()` only calls `take_display()` when `!size_only`.
  - Off-screen re-wrap builds a PangoLayout per paragraph and throws it away.
  - On-screen lines are built twice: once for size, once for drawing.
  - GTK `main` (0ce5a657, [MR !10591](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10591), "textview: avoid work for large paragraphs") avoids the double shaping for the cursor line and stops building render nodes for invisible parts of huge paragraphs.
- When a paragraph's height changes, `changed_handler()` calls `gtk_widget_queue_resize()` and adjusts `yoffset` to keep the first visible paragraph in place. Off-screen re-validation above the viewport is therefore a plausible cause of scroll jitter.

**Net effect of the inherited Apostrophe engine** (`enye/text_view_markup_handler.py: do_apply()`):
- Each parse result triggers 11+ `remove_tag()` calls over the whole buffer, almost all with size-affecting tags. Nearly every tag sets weight/style; `center` sets justification; `wrap_none` sets wrap-mode/pixels; the margin/indent tags are size-affecting too.
- That is O(document) invalidation, after which the idle validator re-shapes every paragraph of the 35–140 KB document **per keystroke**.
- Worse, `remove_tag(tag_unfocused_text, start, end)` runs on **every** `do_apply()`, even when the text is unchanged and focus mode is off. Because `unfocused_text` sets weight/style, it is size-affecting, so that one call already forces a full-document relayout.
- This matches the measured 42–80% CPU with the time spent inside Pango/GTK C code.

### 2.4 Invisible tags

- `invisible` is size-affecting.
- `create_display()` skips invisible char segments, so Pango does less work, but the segment walk still happens. Fully invisible paragraphs take a cheap path (`totally_invisible_line()`).
- **Global slow path:** `gtk/gtktexttagtable.c: check_visible()` sets a sticky `seen_invisible` bit as soon as any tag with `invisible=TRUE` is *added to the table*.
  - The bit is never cleared.
  - From then on `_gtk_text_btree_char_is_invisible()` no longer short-circuits. Every call walks the line's segments and the B-tree tag counts up to the root.
  - It sits under `gtk_text_iter_*_visible_*`, cursor movement and `line_display_iter_to_index()`.
  - The sticky bit is still present on GTK `main`.
- Under the 4.18 pixel budget, zero-height (hidden) paragraphs don't count, so large hidden regions can make one idle iteration unbounded.
- Advice: create an invisible tag only if and when a feature really needs it.

### 2.5 How GtkSourceView 5.16's context engine avoids full relayout

Source: `gtksourceview/gtksourcecontextengine.c`.

1. **Incremental parse.**
   - `gtk_source_context_engine_text_inserted()/text_deleted()` shift segment offsets and invalidate only around the edit (`invalidate_region()`).
   - `update_syntax()` re-parses from the first invalid line until the state converges.
   - Parsing is time-sliced: `FIRST_UPDATE_TIME_SLICE` is 10 ms at HIGH_IDLE, then `INCREMENTAL_UPDATE_TIME_SLICE` is 30 ms at `G_PRIORITY_LOW`.
2. **Parsed is not the same as tagged.**
   - Parsed ranges are added to `refresh_region`, and `refresh_range()` emits `highlight-updated`.
   - Tags are only applied by `ensure_highlighted()`, called from `gtk_source_context_engine_update_highlight()` with the **visible range only**.
   - Two callers do this: `gtksourceview.c: highlight_updated_cb()` intersects the updated range with the visible area, and `gtk_source_view_ensure_redrawn_rect_is_highlighted()` runs at snapshot.
   - Off-screen text is tagged only when it scrolls into view.
3. **Tag application:** `highlight_region()` calls `unhighlight_region()` (remove each style tag over the subregion) and then `apply_tags()`.
   - In 5.16 this is still "remove all, re-apply".
   - But it only covers a small, visible, actually-reparsed range, so only those paragraphs relayout.
4. **5.23 (master, unreleased) goes further:**
   - Commit fab011c2, "contextengine: only update tags where membership changes" ([MR !463](https://gitlab.gnome.org/GNOME/gtksourceview/-/merge_requests/463)), adds `gtksourceview/gtksourcetagplan.c` (`_gtk_source_tag_plan_*`). It builds the desired spans per tag, diffs them against the toggles already in the buffer, and applies/removes **only the differences** in buffer order.
   - Commits a0134893 and cdc24741 ([MR !468](https://gitlab.gnome.org/GNOME/gtksourceview/-/merge_requests/468)) put parsing and tag updates under a shared per-frame deadline, and abort if a signal handler edits the buffer.
   - This is the model for Enye.

### 2.6 Guidance for Enye's markup engine

Do:
1. **Diff, don't repaint.**
   - Keep the previous result as per-tag sorted span lists.
   - On a new parse, `remove_tag` only the spans that vanished and `apply_tag` only the spans that appeared. Unchanged markup then means zero buffer calls and zero invalidation.
   - Shift stored spans by the edit deltas (insert/delete offsets) that happened since the parse.
2. **Re-parse and re-tag only the affected blocks.**
   - Map an edit to its enclosing Markdown block(s): blank-line delimited, extended for fenced code and lists.
   - Re-parse that slice and diff only inside it. Do a full parse only on structural changes such as fences or front matter.
3. **Visible range first.** Apply diffs for the visible paragraphs plus a margin immediately. Finish the rest in a `GLib.PRIORITY_LOW` idle with a ~2–5 ms budget per slice, aborting if the buffer changes.
4. **Make volatile, color-only tags strictly color-only.**
   - `gray_text`, `link_color_text`, `unfocused_text` and `code_text` should set only foreground/background. They then take the redraw-only path: no re-wrap and no whole-document idle validation.
   - Drop the redundant `weight=NORMAL, style=NORMAL, strikethrough=False, justification=LEFT` "reset" properties, e.g. on `plain_text`. Use tag priority, or omit the tag, instead.
5. **Focus mode.**
   - Remember the previous sentence bounds and move the unfocused tag only across the delta.
   - Never call `remove_tag(unfocused, whole buffer)` when focus mode is off.
6. **Don't set tag properties unless the value changed.** This applies to `on_style_updated()` and `update_margins_indents()`.
7. **Do all tag work for a parse result in one main-loop turn,** so the view validates once.
8. **Merge adjacent identical spans and use fewer, composite tags.** Each toggle adds a segment and a `get_style()` allocation, and each font-changing attribute splits Pango shaping items.
9. **No `multiprocessing` fork from a GTK process.** Parse in pure Python incrementally on the main loop (block-level slices are small), or in a `threading.Thread`/`Gio.Task` that only handles strings. Make all GtkTextBuffer calls on the main thread.
10. **Profile with Sysprof**, which shows GTK/GtkSourceView marks. Do not use `GTK_DEBUG=text`: it runs `_gtk_text_btree_check()` after each tag operation, which is very slow.

Avoid:
- `remove_tag`/`apply_tag` with a size-affecting tag over `start_iter..end_iter`.
- "Just in case" `remove_tag` calls. GTK has no no-op early exit.
- `invisible` tags, because of the sticky slow path.
- Size-affecting properties on frequently changing tags.
- `remove_all_tags()` over large ranges.

Expected result: a keystroke in a long paragraph costs about one Pango relayout of that paragraph, which is unavoidable on GTK 4.18, plus at most one more if markup inside it changed. Today it costs a relayout of the whole document.

Uncertainty:
- The code paths above were read in source; I didn't benchmark them on this machine.
- The claim that Pango font attributes split shaping items while color attributes don't reflects Pango's itemization design. I didn't re-verify it line by line in 1.56.

---

## 3. Ranked candidates for upstream contributions

"Policy" says whether this user may contribute AI-assisted work there.

**Universal rules for GTK and GLib:**
- Disclose AI use in the issue or MR text.
- Put **no** Co-authored-by or Assisted-by trailer in commits.
- Keep the change narrow.
- The human must understand and test the change.
- Review replies must not be generated by an LLM.

For WebKit, a human must review the PR before requesting reviews. Pandoc wants the AI disclosure in the commit message.

| # | Project | Kind | Problem → plausible fix | Evidence | Policy | Effort | Impact |
|---|---|---|---|---|---|---|---|
| 1 | **GTK** | **Patch** (with issue) | `_gtk_text_btree_tag()` invalidates `[start,end)` twice even when no toggle changes. Fix: compute the toggles and the start state first, and return before `queue_tag_redisplay()` when the stack is empty and `has_tag(start) == add`. Also narrow the invalidation to the span between the first and last changed toggle. | `gtk/gtktextbtree.c` in 4.18.6 and in main (2026-12-19); no matching MR found (searched "textbtree", "apply_tag", "remove_tag", "tag toggle"). | Allowed with disclosure | S–M (tiny code; needs a test in `testsuite/gtk/textbuffer.c` and care about the double-redisplay semantics) | **High** for every GtkTextView app that re-applies tags (Apostrophe-style engines, libspelling's clear+apply, GtkSourceView 5.16) |
| 2 | **libspelling** | Patch (or issue first) | Each finished job runs `clear_tag` + `apply_tag` over every checked range, and the underline tag is size-affecting, so unchanged results still relayout paragraphs. Fix: diff the mistakes against the existing tag toggles, as GtkSourceView's tag plan does (or rely on #1 for the "re-apply the same" half). | `lib/spelling-engine.c` in 0.4.8 and main | No policy; disclose anyway | M | Medium–High for long-paragraph documents |
| 3 | **GTK** | Patch | [#8529](https://gitlab.gnome.org/GNOME/gtk/-/issues/8529): IM surrounding text is the whole paragraph, so every keystroke with IBus is O(paragraph). Fix: cap it to a window around the cursor. Maintainers wrote "fixes would be welcome". | Open issue | Allowed with disclosure | M | High for Enye's ~1000-char paragraphs on IBus |
| 4 | **GTK** | Patch or issue | `seen_invisible` in `gtktexttagtable.c: check_visible()` is sticky. Adding or creating any `invisible=TRUE` tag permanently disables the `_gtk_text_btree_char_is_invisible()` fast path. Fix: keep a count of tags with invisible set, updated on property change and tag removal. | 4.18.6 and main source | Allowed | S–M | Medium (apps that hide markup) |
| 5 | **GTK** | Report / bisect support | Ask whether the 4.25 TextView work (!10591, !10631, !10642, !10651) can be backported to 4.24.x or 4.22.x. Debian won't take a 4.26, but trixie-backports or Flatpak could. Provide a reproducer: a long-paragraph Markdown document plus a Python tag-reapply script with Sysprof numbers. | Commit tags show 4.25.0+ only | Allowed | S | Medium (mostly for distros) |
| 6 | **GTK** | Review/test | [!10228](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10228) (#8346, invisible-text abort) and [!10540](https://gitlab.gnome.org/GNOME/gtk/-/merge_requests/10540) (reset the IM context on programmatic text change) are open. Test them on X11 with dead keys and IBus and report the results. | Open MRs | Allowed | S | Medium |
| 7 | **WebKit** | Report data / patch | [325185](https://bugs.webkit.org/show_bug.cgi?id=325185) fontconfig infinite loop. Add a reproducer and confirm 2.54.3 or 2.54.5 is affected (inference: likely). A patch is possible: skip family-less patterns in `SkFontMgr_fontconfig`; it may belong in Skia upstream. | Matches Apostrophe #687 and plausibly #693 | Allowed ("encouraged") | Report S; patch M–L (WebKit build) | High for preview hangs |
| 8 | **WebKit** | Report | Confirm [335752](https://bugs.webkit.org/show_bug.cgi?id=335752) / [329288](https://bugs.webkit.org/show_bug.cgi?id=329288) / [327035](https://bugs.webkit.org/show_bug.cgi?id=327035) on hybrid GTX 1650 Ti + AMD under X11 with Debian's 2.54.3. | Open bugs | Allowed | S | Medium |
| 9 | **Pango** | Report / test | Test 1.59 (!933, !937) on Enye's long-paragraph reproducer and report numbers on [pango#763](https://gitlab.gnome.org/GNOME/pango/-/issues/763). | — | No policy; disclose | S | Low–Medium |
| 10 | **libspelling** | Patch | #29: contractions with a straight apostrophe are split ("don't" → "don" + "t"). Fix in the word-boundary logic. | Open issue | No policy | S–M | Medium for English Markdown |
| 11 | **GtkSourceView** | Report / test | Test 5.23's tag plan and deadlines with a Markdown language file on long paragraphs. Only relevant if Enye moves to GtkSourceBuffer-based highlighting. | — | No policy found; disclose | S | Low–Medium |
| 12 | **pandoc** | Probably nothing | No pandoc bug was found that affects Enye. Enye's problems are version-gap issues (flags), to handle on the Enye side. | — | Disclosure in commit msg | — | — |
| 13 | **PyGObject / GLib** | Nothing concrete | Nothing Enye-specific found. Python 3.14 support is already in 3.54. Possibly document the "don't fork a GLib process" guidance in the PyGObject docs threading page (unverified whether it's already there). | — | GLib: strict; PyGObject: none | S | Low |
| 14 | **Apostrophe** | Only human-written reports | Link #693 to WebKit 325185; note that `--math-method` requires pandoc ≥ 3.11 (#694); mention the whole-buffer `remove_tag` and unconditional `unfocused` tag finding for #438/#672. | Apostrophe bans LLM-generated issues and code | **AI-generated content banned.** The user may write these themselves after reading this report. | S | Medium for Apostrophe users |
| — | **libadwaita** | Nothing | Nothing found, and the policy bans AI-generated contributions. | — | Banned | — | — |

### Suggested order of work

1. **GTK no-op tag early exit (#1)**: the highest leverage, policy-compatible and small.
2. **libspelling diff (#2)**, with the same maintainer as the related GTK work.
3. **GTK #8529 (#3).**
4. **WebKit 325185 data (#7).**

The rest are reports and tests.

### Notes on honesty and limits

- I didn't build or benchmark any GTK patch. "S–M" effort assumes familiarity with the GTK build (meson) and its testsuite.
- I didn't search the GTK issue tracker exhaustively for the no-op tag invalidation; I searched MRs by keyword only. Check open issues again before filing.
- WebKit findings for 2.54.3 come from bug reports and NEWS, not from reproduction on this machine.
- Release dates and versions come from GitLab tags, NEWS files and project homepages on 2026-12-19.
