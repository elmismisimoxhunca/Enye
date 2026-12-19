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

<!-- TODO(lead): fill in the technical details of each item. -->

- **Incremental styling engine.** TODO: describe how Markdown styling is
  updated per paragraph instead of re-parsing the whole document.
- **No multiprocessing.** TODO: describe what replaced the worker processes
  (for example, for document statistics) and why.
- **Stall recorder.** TODO: describe what is recorded, the threshold, and the
  log file (`~/.local/state/enye/stalls.log`).
- **Atomic save and recovery.** TODO: describe the atomic-write strategy,
  where recovery copies are kept and how the "Recover unsaved changes?"
  dialog works.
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
    python3-regex python3-chardet python3-pypandoc \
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

For example: `meson setup build -Dprofile=development`.

## Running the tests

See [tests/harness/README.md](tests/harness/README.md).
<!-- TODO(tests): confirm the command once the test harness is merged. -->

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

Enye is free software, distributed under the terms of the GNU General Public
License, version 3 ([LICENSE](LICENSE)), the same license as Apostrophe. The
source files keep their original copyright notices. Apostrophe's and UberWriter's
authors are credited in [AUTHORS](AUTHORS) and in the About dialog.

The Enye icons in `data/icons` are original artwork made for Enye.
