/* libspelling: results of a check job that was dropped by
 * spelling_engine_invalidate_all() are still applied when the job finishes.
 *
 * A low-priority timeout added right after the engine's own (0 ms,
 * G_PRIORITY_LOW) tick runs in the same main loop dispatch, after the tick
 * has started a job but before the job's completion callback can run.
 * There we invalidate the engine (set_enabled FALSE/TRUE) and delete most of
 * the text.  The stale job's offsets then point past the end of the text.
 *
 * Build: cc stale-job.c $(pkg-config --cflags --libs libspelling-1) -o stale-job
 * Run:   xvfb-run -a ./stale-job
 */
#include <libspelling.h>

static SpellingTextBufferAdapter *adapter;
static GtkTextBuffer *buffer;
static gboolean fired;

static gboolean
after_tick_cb (gpointer data)
{
  GtkTextIter begin, end;

  /* Drop the running job and re-check everything... */
  spelling_text_buffer_adapter_set_enabled (adapter, FALSE);
  spelling_text_buffer_adapter_set_enabled (adapter, TRUE);

  /* ...and shrink the text before the dropped job reports back. */
  gtk_text_buffer_get_iter_at_offset (buffer, &begin, 10);
  gtk_text_buffer_get_end_iter (buffer, &end);
  gtk_text_buffer_delete (buffer, &begin, &end);

  fired = TRUE;
  return G_SOURCE_REMOVE;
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
  SpellingChecker *checker;
  GString *text = g_string_new (NULL);

  gtk_init ();

  for (guint i = 0; i < 2000; i++)
    g_string_append (text, "helo wrold misspeled textt ");

  checker = spelling_checker_new (NULL, "en_US");
  g_print ("checker language: %s\n", spelling_checker_get_language (checker));

  buffer = GTK_TEXT_BUFFER (gtk_source_buffer_new (NULL));
  adapter = spelling_text_buffer_adapter_new (GTK_SOURCE_BUFFER (buffer), checker);
  spelling_text_buffer_adapter_set_enabled (adapter, TRUE);

  gtk_text_buffer_set_text (buffer, text->str, -1);
  spin (2000); /* let the initial checking finish */

  /* Queues the engine's tick (0 ms timeout at G_PRIORITY_LOW)... */
  spelling_text_buffer_adapter_set_enabled (adapter, FALSE);
  spelling_text_buffer_adapter_set_enabled (adapter, TRUE);
  /* ...and this one is dispatched right after it. */
  g_timeout_add_full (G_PRIORITY_LOW, 0, after_tick_cb, NULL, NULL);

  spin (2000);

  {
    GtkTextTag *tag = spelling_text_buffer_adapter_get_tag (adapter);
    GtkTextIter iter;
    guint tagged = 0;

    /* The remaining text ("helo wrold") should be checked again. */
    for (gtk_text_buffer_get_start_iter (buffer, &iter);
         !gtk_text_iter_is_end (&iter);
         gtk_text_iter_forward_char (&iter))
      tagged += gtk_text_iter_has_tag (&iter, tag);

    g_print ("%s: %d characters left, %u underlined, no crash\n",
             fired ? "done" : "timeout not dispatched",
             gtk_text_buffer_get_char_count (buffer), tagged);
  }

  g_object_unref (adapter);
  g_object_unref (buffer);
  g_object_unref (checker);
  g_string_free (text, TRUE);

  return 0;
}
