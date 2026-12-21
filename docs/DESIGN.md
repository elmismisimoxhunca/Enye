# How Enye differs from Apostrophe internally

Enye exists for two reasons: to make Apostrophe's editor stay responsive
on long documents, with no freezes, and to accept contributions under an
open policy that also welcomes AI-assisted work (see
[CONTRIBUTING.md](CONTRIBUTING.md)).

- **Incremental styling engine.** Apostrophe sent the whole document to a
  worker process on every keystroke *and* every cursor movement, ran about
  fifteen regular expressions over all of it, then removed and re-applied
  every tag over the whole buffer, which made GTK lay out the entire
  document again. Enye styles one line (paragraph) at a time on the main
  thread. The only information that crosses lines is a small state (inside
  a fenced code block, front matter, display math or a grid table; whether
  the previous line was blank). After an edit, Enye restyles from the line
  before it and stops as soon as the state matches what was there before.
  A typical keystroke restyles one paragraph; moving the cursor does no
  styling work at all. Lines whose styling did not change are not touched,
  because any tag call makes GTK re-wrap the paragraph. Long rescans
  (opening a code fence at the top of a long file, loading a file) run in
  small slices between frames. Randomized edit tests check that the result
  always equals styling the document from scratch.
- **No multiprocessing.** Apostrophe used two `multiprocessing` workers
  per window (Markdown parsing and statistics) fed through pipes. With
  several requests in flight, both pipe directions could fill up and the
  user interface blocked forever inside `send()`; Enye's stall recorder
  caught exactly this deadlock on upstream code. The workers also survived
  as orphans when the editor was killed. Enye has no worker processes:
  styling runs incrementally on the main thread, statistics are counted
  incrementally on one worker thread per window (results delivered with
  `GLib.idle_add`), and Pandoc and other external programs run from
  worker threads with timeouts, are cancellable and die with Enye.
- **No scroll animation while typing.** The cursor is kept visible with
  GTK's own deferred scrolling; focus mode centres the line without
  animating.
- **Stall recorder.** A small watchdog thread notices when the main loop
  has not run for more than 250 ms and appends the time and the main
  thread's Python stack (as JSON lines) to
  `~/.local/state/enye/stalls.log`, rate-limited. If Enye ever freezes,
  this file says where. Its cost is negligible (a few microseconds every
  100 ms).
- **Atomic save and recovery.** Saving writes a temporary file next to the
  document, flushes it to disk, then renames it over the original
  (permissions, symlinks, encoding and line endings are preserved), so a
  file is either fully written or left untouched. While a document has
  unsaved changes, Enye writes a recovery copy (never the document itself)
  to `~/.local/share/enye/recovery/` every 30 seconds (taken at a short
  pause in typing, waiting at most 10 seconds more for one), plus
  timestamped snapshots every 10 minutes (the last 20 are kept). If a recovery copy is newer than the file when it is opened,
  Enye asks what to do; it never overwrites anything on its own.
- **Off-thread exports and previews.** Pandoc conversions for the preview,
  export and "Copy as HTML" never run on the main thread.
- **Identity.** Enye uses its own application ID, settings, icon and data
  directories, so it can be installed next to Apostrophe without conflicts.

