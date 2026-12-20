# Enye

![](screenshots/main.png)

Enye is a distraction-free Markdown editor for long-form writing, such as
novels, theses and documentation, built with GTK 4 and libadwaita. It uses
Pandoc for preview and export.

**Enye is a fork of [Apostrophe](https://gitlab.gnome.org/World/apostrophe)**,
the Markdown editor developed and maintained by Manuel Genovés and contributors,
which in turn grew out of UberWriter by Wolf Vollprecht. Almost everything you
see in Enye was built by them. Enye is not affiliated with or endorsed by the
Apostrophe project. If you are happy with Apostrophe, keep using it and support
its authors.

## Why this fork exists

Enye exists for two reasons:

1. **Freezes.** On long documents, Apostrophe can pause for noticeable periods
   while you type, because some work is repeated over the whole document
   instead of only the part that changed. Enye reworks those parts so that
   typing doesn't depend on the length of the document, and it records any
   stall that still happens so it can be diagnosed and fixed.
2. **Contribution policy.** Apostrophe does not accept contributions made with
   generative AI tools. That is the upstream maintainers' decision to make, and
   this fork does not criticize it. Enye takes a different approach and welcomes
   both human and AI-assisted contributions, under the clear rules described in
   [CONTRIBUTING.md](CONTRIBUTING.md): disclosure, human accountability and
   verified results.

Fixes made in Enye that apply to Apostrophe may be offered upstream, where they
comply with Apostrophe's own contribution rules.

## Features

Enye keeps Apostrophe's features:

- A clean editor with distraction-free mode, focus mode and Hemingway mode
- Markdown syntax highlighting, with inline previews of links, images and formulas
- Light, dark and sepia themes
- Spell checking
- Document statistics (words, characters, sentences, paragraphs, reading time)
- Live preview, in the window or side by side
- Export to HTML, PDF, ODT, DOCX, EPUB, LaTeX and more through Pandoc
- Search and replace, with regular expressions
- A narrow layout for small screens

And adds:

- Typing stays responsive in very long documents
- Recovery of unsaved changes after a crash
- Safe saving: a file is either fully written or left untouched
- A stall recorder that logs any freeze, to help diagnose it

## Differences from Apostrophe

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

## Install

Enye has no packaged releases yet. A Flathub release is planned. Until then,
build it from source as described below.

## Building from source

Enye targets GTK 4.18 and libadwaita 1.7 (Debian 13 or newer, or an
equivalent distribution).

### Dependencies

On Debian or Ubuntu:

```bash
sudo apt install meson ninja-build gettext desktop-file-utils appstream \
    libglib2.0-bin python3 python3-gi python3-gi-cairo python3-cairo \
    python3-regex python3-chardet \
    gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gtksource-5 gir1.2-webkit-6.0 \
    gir1.2-spelling-1 pandoc
```


Optional:

- `typst` (default PDF engine) or `texlive texlive-latex-extra` for PDF export
- A copy of reveal.js in `<prefix>/share/enye/libs/reveal.js` for
  reveal.js slideshow export
- The Fira Sans and Fira Mono fonts, used by the preview styles

### Build and install

Install into your home directory (no root needed):

```bash
git clone <repository-url> enye   # TODO: the public repository URL
cd enye
meson setup build --prefix="$HOME/.local"
meson compile -C build
meson install -C build
```

Then run it with `enye` (make sure `~/.local/bin` is in your `PATH`).

The GSettings schema is installed into `<prefix>/share/glib-2.0/schemas`. If
GLib does not find it when Enye starts, add `~/.local/share` to
`XDG_DATA_DIRS` or set `GSETTINGS_SCHEMA_DIR=$HOME/.local/share/glib-2.0/schemas`.

### Build options

| Option    | Default         | Meaning                                              |
|-----------|-----------------|------------------------------------------------------|
| `profile` | `default`       | `development` adds a `.Devel` suffix to the app ID, so a development build can be installed next to a stable one |
| `app_id`  | `app.enye.Enye` | Application ID (placeholder until publication). Settings, desktop file, D-Bus name and icon names all derive from it |
| `app_name`| `Enye`          | The name shown to users                              |
| `register_mime_types` | `true` | Declare Markdown and plain-text MIME types in the desktop file. A user-local install that declares them can become the default application for `.md` files when none is configured; use `false` to leave file associations alone |

For example: `meson setup build -Dprofile=development`.

### Environment variables

| Variable | Meaning |
|----------|---------|
| `ENYE_WATCHDOG=0` | Disable the stall recorder |
| `ENYE_STALL_LOG=/path` | Write the stall log to this file instead of `~/.local/state/enye/stalls.log` |
| `ENYE_STALL_THRESHOLD_MS=N` | Log main-loop stalls longer than N ms (default 250) |
| `ENYE_STALL_PY_SPY=/path/to/py-spy` | Debugging: also record the main thread's native stack with `py-spy dump --native` (needs ptrace permission) |
| `ENYE_GPU_STARTUP=auto\|warm\|off` | How Enye avoids waking a runtime-suspended discrete GPU at startup. `auto` (default) hides a suspended GPU from the Vulkan loader when another GPU is awake, unless you set GPU-related variables yourself; `warm` wakes the GPUs in a background thread instead; `off` does nothing. Applications opened from Enye (links, file manager) get your original environment |

## Running the tests

```bash
scripts/run-tests          # quick tier: unit tests and smoke tests (a few minutes)
scripts/run-tests full     # adds performance limits, stress, hygiene
scripts/run-tests long     # adds a 20-minute mixed editing session
scripts/run-tests perf tests/perf/test_keystroke.py   # only that file (tier markers apply)
```

Results go to `build/test-results/`. Every test runs in a sandbox (private
Xvfb, D-Bus, XDG directories and in-memory settings) and fails if it
changes your real recent files, Enye data or settings. See
[tests/harness/README.md](tests/harness/README.md).

`meson test -C build` validates the desktop file. GTK tests run without a
display under `xvfb-run -a`, so no window opens on your desktop.

## Reporting bugs, especially freezes

Please include the output of the About dialog's "Troubleshooting" section and,
if Enye froze, the stall log at `~/.local/state/enye/stalls.log`. See
[CONTRIBUTING.md](CONTRIBUTING.md#reporting-bugs).

## Contributing

Contributions are welcome, from humans and with AI assistance alike. Please read
[CONTRIBUTING.md](CONTRIBUTING.md) first.

## Translations

Translations live in `po/`. Most translations come from Apostrophe's
translators. Strings added by Enye may be untranslated in some languages, and
Enye then shows them in English. To update a translation, see
[CONTRIBUTING.md](CONTRIBUTING.md#translations).

The application name is "Enye" in every language.

## License

Copyright © 2026 Sebastián Rodrigo <srodrigo@3clics.lat>, and the Apostrophe
and UberWriter authors for the code Enye inherits from them.

Enye is free software, distributed under the terms of the GNU General Public
License, version 3 ([LICENSE](LICENSE)), the same license as Apostrophe. The
source files keep their original copyright notices. Apostrophe's and UberWriter's
authors are credited in [AUTHORS](AUTHORS) and in the About dialog.

The Enye icons in `data/icons` are original artwork made for Enye.
