# Contributing to Enye

Thank you for helping. Enye welcomes contributions from people working on
their own and from people working with AI tools. The rules below are the same
for both: the aim is changes that are correct, honest about how they were made,
and easy to review.

Enye is a fork of [Apostrophe](https://gitlab.gnome.org/World/apostrophe).
Apostrophe has its own contribution rules, which do not allow AI-generated
contributions. Please do not send AI-assisted work from Enye to Apostrophe.

## Code of conduct

Everyone taking part in Enye's spaces (issues, merge requests, chat) follows the
[Contributor Covenant, version 2.1](https://www.contributor-covenant.org/version/2/1/code_of_conduct/),
which this project adopts by reference. To report unacceptable behaviour,
contact the maintainers at: TODO(publish): contact address.

## Ground rules

These apply to every contribution: code, documentation, translations, icons,
issues and reviews.

1. **A human is accountable.** The person who submits a contribution is
   responsible for it, whatever tools were used. You must understand the
   change, be able to explain it and answer review questions about it, and
   stand behind it as your own submission.
2. **Disclose AI assistance.** If an AI tool (a chatbot, a coding agent,
   code completion beyond single words, machine translation) helped produce a
   contribution, say so in the merge request description: which tool, and what
   it did (for example "wrote the first draft of the parser, which I then
   reviewed and changed" or "suggested the test cases"). Disclosure is not a
   mark against a contribution; hiding it is.
3. **Verify, and say how.** Run the test suite before submitting (see
   [Running the tests](#running-the-tests)) and describe in the merge request
   what you checked and how: the tests you ran, the documents you tried, the
   steps you followed by hand.
4. **No fabrication.** Do not invent benchmark numbers, test results, bug
   reproducers, log output, citations or quotes. Every figure in a merge request
   must come from a run you actually made, with the command and conditions
   stated. If you did not measure something, say so. "Not tested on X" is
   fine; a made-up result is not.
5. **Keep changes focused.** One logical change per merge request. Don't mix
   reformatting, renames or unrelated clean-ups into a fix. Large changes are
   easier to review as a series of small, self-contained commits.
6. **Respect the license and attribution.** Enye is licensed under the GNU
   GPL version 3 (see [LICENSE](LICENSE)). Only contribute work you have the
   right to contribute under that license. Keep existing copyright notices and
   credits. If you bring in code from elsewhere, say where it came from and
   check that its license is compatible. Don't paste in code that a tool
   reproduced from a source you cannot identify.
7. **No secrets or private data.** Don't commit passwords, tokens, keys,
   personal documents, or logs and screenshots that contain private text.
   Check stall logs and debug output before attaching them (see below).

### Commit messages and trailers

Write a short summary line (about 72 characters at most), a blank line, and a
body that explains *why* the change is needed.

You may credit tools or people in trailers at the end of the message, for
example:

```
Assisted-by: <tool name and version>
Co-Authored-By: <name> <email>
```

Trailers complement the disclosure in the merge request description; they do
not replace it. You remain the author responsible for the commit.

## Reporting bugs

Please open an issue with:

- **What happened and what you expected.**
- **Steps to reproduce**, as precise as possible. A small sample document
  helps a lot (make sure it contains no private text).
- **Version information**: open the main menu, choose *About Enye*, then
  *Troubleshooting* → *Debug Information*, and paste it.
- **How you installed Enye** (Flatpak, built from source, distribution package).

### Freezes and slowness

If Enye stopped responding, even briefly, also attach the **stall log**:

```
~/.local/state/enye/stalls.log
```

(For the Flatpak version: `~/.var/app/<app id>/.local/state/enye/stalls.log`.)

The stall log records when the interface was blocked, for how long and where.
That information makes it possible to find the cause of a freeze. Look through
it before attaching it, and remove anything you don't want to share. Please
also say how long the document was (words or file size) and what you were doing
at the moment of the freeze (typing, pasting, opening the preview, saving).

### Issue template

```markdown
**What happened**

**What I expected**

**Steps to reproduce**
1.
2.

**Debug information** (About Enye → Troubleshooting → Debug Information)

**Installed from** (Flatpak / source / other)

**For freezes:** document size, what I was doing, and the stall log
(~/.local/state/enye/stalls.log)
```

## Development

### Building

See [Building from source](README.md#building-from-source) in the README. For
development, use a separate build directory and the development profile so
your build does not interfere with an installed Enye:

```bash
meson setup build-dev -Dprofile=development --prefix="$HOME/.local"
meson compile -C build-dev
```

### Running the tests

Run `scripts/run-tests` (quick tier) before every merge request, and
`scripts/run-tests full` when you touch the editor, styling, statistics,
preview or saving. See [tests/harness/README.md](tests/harness/README.md)
for the tiers, targets (including Apostrophe baselines) and the harness API.

New tests must never touch the user's real state: start GTK processes
through the harness sandbox, or with `tests/isolation.py`
(`isolated_env()`, `UserStateGuard`).

Tests that create GTK windows must run without a visible display:

```bash
xvfb-run -a <test command>
```

Tests that point `XDG_CACHE_HOME` at a temporary directory should also set
`MESA_SHADER_CACHE_DIR` to a persistent directory. Otherwise Mesa compiles
every shader again on the first frame, which shows up as a false startup
stall of a second or more.

Also run `meson test -C build`, which validates the desktop file, and, if you
changed the metainfo, `appstreamcli validate --no-net build/data/*.metainfo.xml`.

### Performance work

Enye's main promise is that typing never freezes. Changes that touch the text
buffer, styling, statistics, preview or saving must not add work proportional
to the length of the document on the main thread for each keystroke. If you
claim a performance improvement, include the measurement: the document used (or
how to generate it), the command or steps, the machine, and the numbers before
and after.

### Merge request checklist

- [ ] The change does one thing, described in the title.
- [ ] I ran the tests and describe what I verified.
- [ ] I disclosed any AI assistance, with the tool and what it did.
- [ ] I understand every line of the change and can answer questions about it.
- [ ] New user-visible strings are translatable (`_()` in Python,
      `translatable="yes"` in `.ui` files) and listed in `po/POTFILES.in`.
- [ ] No secrets, private documents or personal data are included.

## Translations

Translations are in `po/`. To update the template and a translation after
building:

```bash
meson compile -C build enye-pot          # regenerate po/enye.pot
meson compile -C build enye-update-po    # merge it into every po/*.po
msgfmt -c --check-format -o /dev/null po/<language>.po
```

Notes for translators:

- Do **not** translate the application name: it is "Enye" in every language.
- Translations inherited from Apostrophe refer to strings that Enye still uses.
  Please keep the credits of earlier translators in the file header.
- Machine-assisted translations are welcome under the same rules as code:
  disclose the tool, and have the translation reviewed by someone who reads
  the language.

## License of contributions

By submitting a contribution you agree that it is licensed under the same
terms as Enye (GNU GPL version 3), and that you have the right to submit it
under those terms.
