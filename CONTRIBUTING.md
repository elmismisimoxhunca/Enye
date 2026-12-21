# Contributing to Enye

## Philosophy

Enye assumes code is written or assisted with AI. It still requires two
things:

- **Name the tool.** Say exactly which model did the work.
- **Take responsibility.** Check, review and test your change before you
  submit it.

The speed of AI allows for more thorough testing, not less. Use it to
measure, to try edge cases and to run the tests again.

**Keep production code simple and tests thorough.** Extra machinery in
tests is welcome. In production code it is a cost: every layer is
something to read, maintain and break.

## Code of conduct

Everyone in Enye's spaces (issues, pull requests, chat) follows the
[Contributor Covenant, version 2.1](https://www.contributor-covenant.org/version/2/1/code_of_conduct/).
Report unacceptable behaviour to srodrigo@3clics.lat.

## Rules

These apply to every contribution: code, documentation, translations, icons,
issues and reviews.

1. **The submitter owns the change.** Whoever opens the pull request has
   checked, reviewed and tested it beforehand, and answers review questions
   about it.
2. **Name the exact model.** Every commit names the model and version that
   did the work in a trailer, or `None` if no model was used (see below).
   "AI", "Claude" or "ChatGPT" alone is not enough.
3. **Prove it works.** Run the test suite and state in the pull request what
   you ran and what you checked.
4. **Real numbers only.** Every benchmark, log, test result or reproducer
   comes from a run you made, with the command and conditions stated.
5. **One change per pull request.** No unrelated reformatting, renames or
   clean-ups mixed into a fix.
6. **GPL-3.0 compatible.** Only contribute work that can be licensed under
   the GNU GPL version 3. Keep existing copyright notices and credits, and
   state the source and license of any code brought in from elsewhere.
7. **No secrets or private data.** No passwords, tokens, keys, personal
   documents, or logs and screenshots containing private text.

### Not sure about your change? Open an issue instead

If you don't feel confident about the security, quality or behaviour of your
code, you can take a shorter step: open an issue with the fix or feature
attached (a patch, a diff or a link to your branch) instead of a pull request,
using the [Proposed fix or feature](https://github.com/elmismisimoxhunca/Enye/issues/new?template=proposed-change.yml)
form.
Say what it does, what you are unsure about, and which model did the work.

### Commit messages

A summary line of at most about 72 characters, a blank line, then a body
that explains why the change is needed.

Every commit ends with one `Assisted-by` trailer per model that did the work,
in the format used by the Linux kernel, OpenSSL and Fedora:
`Assisted-by: PROVIDER:MODEL_VERSION`, where the provider is the company
that makes the model and the model version is its exact identifier.

```
Assisted-by: Anthropic:claude-opus-5-5
Assisted-by: OpenAI:gpt-5.6-sol
Assisted-by: Z-ai:glm-5.3
```

If several models did the work, add one line for each. If no model did the
work (for example a translation you wrote yourself), say so:

```
Assisted-by: None
```

A `Co-Authored-By` trailer that names the exact model, as some tools add by
default (`Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`), is also
accepted.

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

Run `scripts/run-tests` (quick tier) before every pull request, and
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

### Pull request checklist

- [ ] The change does one thing, described in the title.
- [ ] I ran the tests and describe what I verified.
- [ ] Every commit names the exact model and version in a trailer, or `None`.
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
- Translations follow the same rule as code: name the exact model in the
  commit trailer, or `Assisted-by: None` if you translated it yourself.

## License of contributions

By submitting a contribution you agree that it is licensed under the same
terms as Enye (GNU GPL version 3), and that you have the right to submit it
under those terms.
