# GtkSourceView: ISSUE draft

Ready to paste into https://gitlab.gnome.org/GNOME/gtksourceview/-/issues/new.
Attach `search-idle-relayout.c` and `gtksourceview-search-no-text.diff`.

---

**Title:** SearchContext without search text still rescans each insertion and removes its tag, costing an extra paragraph layout per keystroke

### Affected versions

- GtkSourceView 5.16.0 with GTK 4.18.6 (the Debian 13 packages): reproduced.
- GtkSourceView `master` at 743bb9b7 (2026-12-18, reports 5.23.0) with GTK `main` at d16ea381: reproduced.

### Symptom and impact

An application can keep a `GtkSourceSearchContext` attached to its buffer while no search is active, with the search text NULL. Each typed character still schedules an idle scan of the edited text. That scan calls `gtk_text_buffer_remove_tag()` with the context's match tag over the edited range, although the tag isn't there and nothing can match. GtkTextView then lays out the edited paragraph once more for every keystroke.

With a 900-character wrapped paragraph, I counted paragraph layouts per typed character (`pango_layout_set_text()` calls of 200 bytes or more):

| | no search context | search context, no search text |
|---|---|---|
| 5.16.0 + GTK 4.18.6 | 2 | 3 |
| master + GTK main | 1 | 2 |

So on master the context doubles the layout work per keystroke in long paragraphs, even though it does nothing visible. Deleting characters (backspace) is not affected.

### Reproduction

`search-idle-relayout.c` (attached) creates a GtkSourceView with 20 paragraphs of 900 characters and word wrapping. It types 30 characters in the middle of the second paragraph, one every 50 ms, and counts `remove-tag` emissions and paragraph layouts. It interposes `pango_layout_set_text()` to count layouts, so it must be linked with `-rdynamic`.

```
cc -rdynamic search-idle-relayout.c $(pkg-config --cflags --libs gtksourceview-5) -ldl -o search-idle-relayout
xvfb-run -a ./search-idle-relayout none       # no search context
xvfb-run -a ./search-idle-relayout context    # context with default settings (search text NULL)
xvfb-run -a ./search-idle-relayout context backspace
```

Actual output on master (3 runs each, identical):

```
gtk 4.25.2 gtksourceview 5.23.0, none: 30 keystrokes, type, 0,00 remove-tag per keystroke, 1,00 paragraph layouts per keystroke
gtk 4.25.2 gtksourceview 5.23.0, context: 30 keystrokes, type, 1,00 remove-tag per keystroke, 2,00 paragraph layouts per keystroke
gtk 4.25.2 gtksourceview 5.23.0, context: 30 keystrokes, backspace, 0,00 remove-tag per keystroke, 1,00 paragraph layouts per keystroke
```

(The decimal comma comes from my locale.) Expected: with no search text, the `context` line should match the `none` line, which is 0 `remove-tag` and 1 layout per keystroke.

### Root cause (master, 743bb9b7, gtksourceview/gtksourcesearchcontext.c)

- `insert_text_before_cb()` (:2485) only removes occurrences and adds a subregion to scan when the search text is not NULL.
- `insert_text_after_cb()` (:2506) has no such check. Outside edit batches it always calls `add_subregion_to_scan()` (:2340), which installs the idle scan (:2137).
- The idle scan, through `idle_scan_normal_search()` (:1783), `scan_region_forward()` (:1673) and `scan_subregion()` (:1563), calls `remove_occurrences_in_range()` (:1579). That ends with `gtk_text_buffer_remove_tag (search->buffer, search->found_tag, start, end)` (:1556), whether or not the tag is present in the range.
- That `remove_tag` is what costs the layout: with the change below, both the `remove-tag` emission and the extra layout go away.

`delete_range_after_cb()` (:2569) also adds a subregion unconditionally. After a deletion that subregion is empty, though, and I measured no `remove-tag` or extra layout for backspace.

### Suggested fix

In `insert_text_after_cb()` (gtksourcesearchcontext.c:2506), only add the inserted text to the scan region when the search text is not NULL, mirroring the check that `insert_text_before_cb()` already has. With no search text there is nothing to find, and setting a search text later rescans the buffer anyway. Batched edits (`invalidate_on_edit()`) stay as they are.

A related improvement would help when a search text is set but there are no matches near the edit: skip the `remove_tag` in `remove_occurrences_in_range()` when the range contains no `found_tag` toggle. I did not test that.

A test could connect to the buffer's `remove-tag` signal, insert text with a context whose search text is NULL, run the idle scan, and assert that no emission happened.

### Illustrative patch

This is a minimal sketch showing the idea. It was used to confirm that the approach fixes the reproducer, not as a submission to apply. It is against `master` 743bb9b7. (It doesn't apply to 5.16.0, where this function treats regex searches differently.)

```diff
--- a/gtksourceview/gtksourcesearchcontext.c
+++ b/gtksourceview/gtksourcesearchcontext.c
@@ -2508,11 +2508,13 @@ insert_text_after_cb (GtkSourceSearchContext *search,
                       gchar                  *text,
                       gint                    length)
 {
+	const gchar *search_text = gtk_source_search_settings_get_search_text (search->settings);
+
 	if (invalidate_on_edit (search))
 	{
 		invalidate (search);
 	}
-	else
+	else if (search_text != NULL)
 	{
 		GtkTextIter start;
 		GtkTextIter end;
```

### What I tested

All runs used `xvfb-run` with temporary XDG directories and `GSETTINGS_BACKEND=memory`, 3 runs per line, and every run gave the same numbers.

| Build | none, type | context, type | context, backspace |
|---|---|---|---|
| 5.16.0 + GTK 4.18.6 (Debian) | 0 remove-tag, 2 layouts | 1 remove-tag, 3 layouts | 0 remove-tag, 2 layouts |
| master + GTK main | 0, 1 | 1, 2 | 0, 1 |
| master + patch + GTK main | 0, 1 | **0, 1** | 0, 1 |

With the patch:

- Search still finds text that was typed while the search text was NULL: a small program typed "fox" with no search text, then set the search text to "fox", and got the expected occurrence counts (3, 4, 5) in three orderings.
- The full `meson test` suite passes 38/38 before and after the patch. That run used `LC_ALL=C.UTF-8` with `LANGUAGE` unset, because `test-language` compares translated section names and fails under my Spanish locale whether or not the patch is applied.

The analysis, reproducer and illustrative patch were prepared with an AI assistant (Claude) and tested as described. I'm not a GtkSourceView developer: the patch only shows where the problem is and one way to address it. Please implement the fix as you see fit.
