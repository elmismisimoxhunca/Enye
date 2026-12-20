# GtkSourceView: verification notes (not for upstream)

Done on 2026-12-20 on Debian 13. No sudo, nothing installed system-wide.

## Sources and build

- `git clone --filter=blob:none https://gitlab.gnome.org/GNOME/gtksourceview.git ~/projects/upstream/gtksourceview`, master 743bb9b7 (2026-12-18), version 5.23.0. The worktree `~/projects/upstream/gtksourceview-5.16.0` (tag 5.16.0) was built too, but the Debian measurements used the system packages (`libgtksourceview-5-0` 5.16.0-1, GTK 4.18.6).
- master requires GTK >= 4.25, so it was built against unpatched GTK main d16ea381 installed in `~/projects/upstream/prefix` (see ../gtk/VERIFY.md): `meson setup _build --prefix=$P --libdir=lib -Dintrospection=disabled -Dvapi=false -Ddocumentation=false -Dsysprof=false -Dbuild-testsuite=true`.
- `search-idle-relayout.c` was built twice: `sir-system` against the Debian headers, run with LD_LIBRARY_PATH unset, and `sir-master` against master's build tree with rpaths to master and the prefix.
  - Caution: a first attempt accidentally ran `sir-system` with LD_LIBRARY_PATH set to the prefix, which loaded GTK 4.25.2. That output was discarded and re-run; every line in the logs prints the GTK and GtkSourceView versions actually loaded.
- Isolation: `. ~/projects/upstream/run/isolate.sh`, then `xvfb-run -a`.

## Results

`logs/measure-before.log` and `logs/measure-after.log` (3 runs per line, all identical):

```
gtk 4.18.6 gtksourceview 5.16.0, none:    type 0 remove-tag / 2 layouts; backspace 0 / 2
gtk 4.18.6 gtksourceview 5.16.0, context: type 1 remove-tag / 3 layouts; backspace 0 / 2
gtk 4.25.2 gtksourceview 5.23.0, none:    type 0 / 1; backspace 0 / 1
gtk 4.25.2 gtksourceview 5.23.0, context: type 1 / 2; backspace 0 / 1
after patch (master):
gtk 4.25.2 gtksourceview 5.23.0, context: type 0 / 1; backspace 0 / 1   (none: unchanged)
```

The Debian numbers match Enye's earlier measurement in its own app (3 -> 2 layouts per keystroke without the search context, enye-perf commit 05f538d).

`logs/functional-after.log` (`search-after-typing.c`, patched master):

```
typed before setting search text: 3 occurrences (expected 3)
typed with search text set: 4 occurrences (expected 4)
search text cleared, typed, set again: 5 occurrences (expected 5)
```

`meson test` (`logs/test-before.log`, `logs/test-after.log`): 38/38 OK before and after, run with `LC_ALL=C.UTF-8` and `LANGUAGE` unset. With the session's `LANGUAGE=es_CL:es`, `test-language` fails unpatched too ("Otros" == "Others"). That is a locale/environment issue, not related to the patch.

## Patch history

- A first version also guarded `delete_range_after_cb()`. The measurements showed backspace never emits `remove-tag`, even unpatched, so that hunk was removed. The final diff touches only `insert_text_after_cb()`. Tests and measurements were re-run with the final diff.
- The diff does not apply to 5.16.0. There, `insert_text_after_cb()` calls `update()` when regex is enabled; `invalidate_on_edit()` arrived in 4c24a7b6. A backport would need adapting, and the report doesn't ask for one.

## Not verified

- I did not check why `remove_tag` of an absent tag triggers a relayout inside GTK (see REVIEW.md §2.1 for the earlier code reading). The report only states the measured effect, and that the patch removes it.
- Regex mode with a NULL search text was not measured separately. The patched branch is the same for both modes.
- The "skip remove_tag when no toggle is in range" alternative was not implemented or tested.
- No test was added to `testsuite/test-search-context.c`. ISSUE.md describes one.
