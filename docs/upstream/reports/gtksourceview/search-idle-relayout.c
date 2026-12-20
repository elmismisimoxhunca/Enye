/* GtkSourceSearchContext with no search text still removes its tag over the
 * edited text after every insertion, which makes GtkTextView lay out the
 * edited paragraph again.
 *
 * Counts, per simulated keystroke in a long wrapped paragraph:
 *  - "remove-tag" emissions on the buffer;
 *  - paragraph layouts: pango_layout_set_text() calls with >= 200 bytes
 *    (interposed below), i.e. layouts of the 900-character paragraphs.
 *
 * Build: cc -rdynamic search-idle-relayout.c $(pkg-config --cflags --libs gtksourceview-5) -ldl -o search-idle-relayout
 * Run:   xvfb-run -a ./search-idle-relayout none|context [type|backspace]
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <string.h>
#include <gtksourceview/gtksource.h>

static guint n_layouts;
static guint n_remove_tag;

void
pango_layout_set_text (PangoLayout *layout,
                       const char  *text,
                       int          length)
{
  static void (*real) (PangoLayout *, const char *, int);

  if (real == NULL)
    real = dlsym (RTLD_NEXT, "pango_layout_set_text");

  if ((length < 0 ? strlen (text) : (gsize)length) >= 200)
    n_layouts++;

  real (layout, text, length);
}

static void
remove_tag_cb (GtkTextBuffer *buffer,
               GtkTextTag    *tag,
               GtkTextIter   *start,
               GtkTextIter   *end)
{
  n_remove_tag++;
}

static void
spin (guint msec)
{
  gint64 end = g_get_monotonic_time () + msec * 1000;

  while (g_get_monotonic_time () < end)
    g_main_context_iteration (NULL, FALSE);
}

int
main (int   argc,
      char *argv[])
{
  const guint n_keys = 30;
  GtkSourceSearchContext *search = NULL;
  GtkSourceBuffer *buffer;
  GtkWidget *window, *scroller, *view;
  GString *text = g_string_new (NULL);
  GtkTextIter iter;

  const char *op = argc > 2 ? argv[2] : "type";

  if (argc < 2 || argc > 3 ||
      (!g_str_equal (argv[1], "none") && !g_str_equal (argv[1], "context")) ||
      (!g_str_equal (op, "type") && !g_str_equal (op, "backspace")))
    g_error ("usage: %s none|context [type|backspace]", argv[0]);

  gtk_init ();
  gtk_source_init ();

  /* 20 paragraphs of 900 characters each */
  for (guint p = 0; p < 20; p++)
    {
      for (guint i = 0; i < 20; i++)
        g_string_append (text, "The quick brown fox jumps over the lazy dog. ");
      g_string_append (text, "\n\n");
    }

  buffer = gtk_source_buffer_new (NULL);
  gtk_source_buffer_set_highlight_matching_brackets (buffer, FALSE);
  gtk_text_buffer_set_text (GTK_TEXT_BUFFER (buffer), text->str, -1);

  if (g_str_equal (argv[1], "context"))
    {
      /* Default settings: no search text */
      search = gtk_source_search_context_new (buffer, NULL);
      g_print ("search text: %s\n",
               gtk_source_search_settings_get_search_text (gtk_source_search_context_get_settings (search)) ?: "(null)");
    }

  view = gtk_source_view_new_with_buffer (buffer);
  gtk_text_view_set_wrap_mode (GTK_TEXT_VIEW (view), GTK_WRAP_WORD);
  scroller = gtk_scrolled_window_new ();
  gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (scroller), view);
  window = gtk_window_new ();
  gtk_window_set_default_size (GTK_WINDOW (window), 800, 600);
  gtk_window_set_child (GTK_WINDOW (window), scroller);
  gtk_window_present (GTK_WINDOW (window));

  /* Cursor in the middle of the second paragraph */
  gtk_text_buffer_get_iter_at_line_offset (GTK_TEXT_BUFFER (buffer), &iter, 2, 400);
  gtk_text_buffer_place_cursor (GTK_TEXT_BUFFER (buffer), &iter);
  gtk_widget_grab_focus (view);
  spin (1500);

  g_signal_connect (buffer, "remove-tag", G_CALLBACK (remove_tag_cb), NULL);
  n_layouts = 0;

  for (guint k = 0; k < n_keys; k++)
    {
      if (g_str_equal (op, "type"))
        {
          gtk_text_buffer_insert_interactive_at_cursor (GTK_TEXT_BUFFER (buffer), "x", 1, TRUE);
        }
      else
        {
          GtkTextIter start, end;

          gtk_text_buffer_get_iter_at_mark (GTK_TEXT_BUFFER (buffer), &end,
                                            gtk_text_buffer_get_insert (GTK_TEXT_BUFFER (buffer)));
          start = end;
          gtk_text_iter_backward_char (&start);
          gtk_text_buffer_delete_interactive (GTK_TEXT_BUFFER (buffer), &start, &end, TRUE);
        }
      spin (50);
    }

  g_print ("gtk %u.%u.%u gtksourceview %u.%u.%u, %s: %u keystrokes, "
           "%s, %.2f remove-tag per keystroke, %.2f paragraph layouts per keystroke\n",
           gtk_get_major_version (), gtk_get_minor_version (), gtk_get_micro_version (),
           gtk_source_get_major_version (), gtk_source_get_minor_version (),
           gtk_source_get_micro_version (), argv[1], n_keys, op,
           n_remove_tag / (double)n_keys, n_layouts / (double)n_keys);

  gtk_window_destroy (GTK_WINDOW (window));
  g_clear_object (&search);
  g_object_unref (buffer);
  g_string_free (text, TRUE);

  return 0;
}
