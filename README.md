# Enye

![Enye with a Markdown document](screenshots/main.png)

**Enye is a fixed Apostrophe that accepts AI contributions.**

Enye is a distraction-free Markdown editor for long-form writing, such as
novels, theses and documentation, built with GTK 4 and libadwaita. It uses
Pandoc for preview and export.

**Enye is a fork of [Apostrophe](https://gitlab.gnome.org/World/apostrophe)**,
the Markdown editor developed and maintained by Manuel Genovés and contributors,
which in turn grew out of UberWriter by Wolf Vollprecht. Almost everything you
see in Enye was built by them. Enye is not affiliated with or endorsed by the
Apostrophe project. If you are happy with Apostrophe, keep using it and support
its authors.

> **Status: README version 1, December 2026.** Enye is in daily use for writing
> novels on Debian 13. There are no packaged releases yet; build it from source
> (see [Install](#install)).

## Why this fork exists

1. **Freezes.** On long documents Apostrophe 3.2 can stop responding while you
   type. Enye found and fixed the causes, measured them, and guards them with
   tests (see [Results](#results)).
2. **Contribution policy.** Apostrophe bans contributions made with
   generative AI. Enye accepts them under the rules in
   [CONTRIBUTING.md](CONTRIBUTING.md): every commit names the exact model that
   did the work, and every change passes the test suite. Enye itself is built with
   Claude Opus 5.5 under human direction.

   The philosophy: Enye assumes code is written or assisted with AI. It asks
   which model did the work, and it holds the contributor responsible for
   checking, reviewing and testing the change first. The speed of AI allows
   for more thorough testing, not less.

## Results

Measured on a 1 MB Markdown document (Debian 13, GTK 4.18), Apostrophe 3.2
against Enye:

| | Apostrophe 3.2 | Enye |
|---|---|---|
| Hangs while typing | Permanent hang in 10 of 10 runs (parser pipe deadlock) | None; no main-loop stall over 250 ms in any test |
| Time per keystroke | 60–100 ms | 7–12 ms |
| Memory growth, 20-minute editing session | +32.7 MB per minute | +0.83 MB per minute |
| A closed window | Kept alive with its preview process (about 137 MB) | Released |
| Word count on a 1 MB document | 43 % of a CPU core | About 2 % |
| Idle | Hidden spinner animating at 60 frames per second | Nothing runs |
| Helper processes | Could outlive the editor | Die with Enye, even after a crash |
| First preview with a sleeping discrete GPU | About 1 s freeze while the GPU wakes | Avoided |
| Remote scripts in the preview | `polyfill.io` loaded for documents with math | The preview has no network access |

One limit remains, in GTK itself: the cost of a keystroke grows with the
length of the *paragraph* being edited (about 8.5 ms at 300 characters,
11.5 ms at 1,000, 46 ms at 20,000). GTK 4.25 fixes this upstream.

How it was done is in [docs/DESIGN.md](docs/DESIGN.md). The test suite
(`scripts/run-tests`) enforces these limits on every change.

## Features

Enye keeps Apostrophe's features:

- A clean editor with distraction-free mode, focus mode and Hemingway mode
  (no deleting: Backspace and Delete are disabled, so you keep writing forward)
- Markdown syntax highlighting, with inline previews of links, images and formulas
- Light, dark and sepia themes
- Spell checking
- Document statistics (words, characters, sentences, paragraphs, reading time)
- Live preview, in the window or side by side
- Export to HTML, PDF, ODT, DOCX, EPUB, LaTeX and more through Pandoc
- Search and replace, with regular expressions
- A narrow layout for small screens

And adds:

- **Responsive typing** in very long documents
- **Safe saving:** a file is either fully written or left untouched
- **Recovery** of unsaved changes after a crash, with a restore dialog
- **A stall recorder** that logs where any freeze happened
- **Spanish dialogue dashes:** typed hyphens become the em dash (raya) used
  for dialogue in Spanish, as you type (a setting) or through a review
  command for existing text
- **A private preview:** it cannot load anything from the network

### In development

These are built and pass their own tests on the `enye-next` branch. They join
`main` after the full test suite passes with all three together.

- **Crimson Pro** as the default editor font (bundled, SIL Open Font License),
  with an Editor Font setting; code and tables stay monospace
- **Word goals and statistics:** a daily goal in the bottom bar, pasted text
  counted apart from written text, per-heading word counts, a 30-day chart
- **Version history:** automatic versions of every document, a timeline,
  word-level comparison, restore, and search across all versions

Screenshots (synthetic text) are in [docs/demo](docs/demo/README.md).

## Bugs found in other projects

Building Enye uncovered bugs in the libraries it uses: GTK, GtkSourceView,
libspelling, PyGObject, WebKitGTK, the Mesa Vulkan loader and Debian's
pandoc package. Enye works around each of them. The evidence (reproducers,
illustrative patches, test logs) is in [docs/upstream](docs/upstream/README.md),
and their reporting status is tracked in [issue #1](https://github.com/elmismisimoxhunca/Enye/issues/1).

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
- The Fira Sans font, used by the preview styles

### Build and install

Install into your home directory (no root needed):

```bash
git clone https://github.com/elmismisimoxhunca/Enye.git enye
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

Contributions are welcome; we assume they are made with AI and ask which model did the work. Read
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
