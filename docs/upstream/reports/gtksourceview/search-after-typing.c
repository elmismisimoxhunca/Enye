/* Text typed while the search text is NULL is still found once a search
 * text is set, and text typed while a search text is set is counted. */
#include <gtksourceview/gtksource.h>

static void
spin (guint msec)
{
  gint64 end = g_get_monotonic_time () + msec * 1000;

  while (g_get_monotonic_time () < end)
    g_main_context_iteration (NULL, FALSE);
}

int
main (void)
{
  GtkSourceBuffer *buffer;
  GtkSourceSearchContext *search;
  GtkSourceSearchSettings *settings;
  GtkTextIter iter;

  gtk_init ();
  buffer = gtk_source_buffer_new (NULL);
  gtk_text_buffer_set_text (GTK_TEXT_BUFFER (buffer), "fox fox\n", -1);
  search = gtk_source_search_context_new (buffer, NULL);
  settings = gtk_source_search_context_get_settings (search);
  spin (200);

  gtk_text_buffer_get_start_iter (GTK_TEXT_BUFFER (buffer), &iter);
  gtk_text_buffer_insert (GTK_TEXT_BUFFER (buffer), &iter, "fox ", -1);
  spin (200);

  gtk_source_search_settings_set_search_text (settings, "fox");
  spin (200);
  g_print ("typed before setting search text: %d occurrences (expected 3)\n",
           gtk_source_search_context_get_occurrences_count (search));

  gtk_text_buffer_get_end_iter (GTK_TEXT_BUFFER (buffer), &iter);
  gtk_text_buffer_insert (GTK_TEXT_BUFFER (buffer), &iter, "fox\n", -1);
  spin (200);
  g_print ("typed with search text set: %d occurrences (expected 4)\n",
           gtk_source_search_context_get_occurrences_count (search));

  gtk_source_search_settings_set_search_text (settings, NULL);
  spin (200);
  gtk_text_buffer_get_end_iter (GTK_TEXT_BUFFER (buffer), &iter);
  gtk_text_buffer_insert (GTK_TEXT_BUFFER (buffer), &iter, "fox\n", -1);
  spin (200);
  gtk_source_search_settings_set_search_text (settings, "fox");
  spin (200);
  g_print ("search text cleared, typed, set again: %d occurrences (expected 5)\n",
           gtk_source_search_context_get_occurrences_count (search));

  g_object_unref (search);
  g_object_unref (buffer);
  return 0;
}
