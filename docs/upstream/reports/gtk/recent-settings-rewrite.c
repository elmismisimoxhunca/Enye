/* GtkRecentManager rewrites its file from memory when GtkSettings notifies
 * gtk-recent-files-enabled, even if the value did not change.  Entries that
 * another process added to the file in the meantime are lost.
 *
 * Build: cc recent-settings-rewrite.c $(pkg-config --cflags --libs gtk4) -o recent-settings-rewrite
 * Run:   xvfb-run -a ./recent-settings-rewrite MODE DIR
 *   DIR must be an empty temporary directory; the list is DIR/recent.xbel.
 *   An optional third argument is a delay in ms between the other process'
 *   write and the settings change (default 0).
 *   MODE:
 *     control       another process adds an entry; nothing else happens
 *     same-enabled  another process adds an entry, then the application
 *                   sets gtk-recent-files-enabled to its current value
 *     same-max-age  same, with gtk-recent-files-max-age
 *     disable       same, but gtk-recent-files-enabled is set to FALSE
 *                   (a real change: the list is expected to be cleared)
 */
#include <gtk/gtk.h>
#include <stdlib.h>

static char *filename;

static void
write_list (gboolean with_b)
{
  /* Plays the role of another application writing the shared list */
  GBookmarkFile *bookmarks = g_bookmark_file_new ();
  GError *error = NULL;
  const char *uris[] = { "file:///tmp/a.txt", "file:///tmp/b.txt" };

  for (guint i = 0; i < (with_b ? 2 : 1); i++)
    {
      g_bookmark_file_set_mime_type (bookmarks, uris[i], "text/plain");
      g_bookmark_file_add_application (bookmarks, uris[i], "other-app", "other-app %u");
    }

  if (!g_bookmark_file_to_file (bookmarks, filename, &error))
    g_error ("%s", error->message);

  g_bookmark_file_free (bookmarks);
}

static void
spin (guint msec)
{
  gint64 end = g_get_monotonic_time () + msec * 1000;

  while (g_get_monotonic_time () < end)
    g_main_context_iteration (NULL, FALSE);
}

static gboolean
file_has_b (int *n_items)
{
  GBookmarkFile *bookmarks = g_bookmark_file_new ();
  gboolean ret;

  if (!g_bookmark_file_load_from_file (bookmarks, filename, NULL))
    g_error ("could not load %s", filename);

  ret = g_bookmark_file_has_item (bookmarks, "file:///tmp/b.txt");
  *n_items = g_bookmark_file_get_size (bookmarks);
  g_bookmark_file_free (bookmarks);

  return ret;
}

int
main (int   argc,
      char *argv[])
{
  GtkRecentManager *manager;
  GtkSettings *settings;
  const char *mode;
  gboolean enabled;
  int max_age;

  if (argc != 3 && argc != 4)
    g_error ("usage: %s control|same-enabled|same-max-age|disable DIR [DELAY_MS]", argv[0]);

  mode = argv[1];
  filename = g_build_filename (argv[2], "recent.xbel", NULL);

  gtk_init ();
  settings = gtk_settings_get_default ();
  g_object_get (settings,
                "gtk-recent-files-enabled", &enabled,
                "gtk-recent-files-max-age", &max_age,
                NULL);
  g_print ("gtk %u.%u.%u, enabled=%d max-age=%d\n",
           gtk_get_major_version (), gtk_get_minor_version (),
           gtk_get_micro_version (), enabled, max_age);

  /* The list holds A; the manager loads it */
  write_list (FALSE);
  manager = g_object_new (GTK_TYPE_RECENT_MANAGER, "filename", filename, NULL);
  spin (1000);

  /* Another application adds B */
  write_list (TRUE);
  if (argc == 4)
    spin (atoi (argv[3]));

  if (g_str_equal (mode, "same-enabled"))
    g_object_set (settings, "gtk-recent-files-enabled", enabled, NULL);
  else if (g_str_equal (mode, "same-max-age"))
    g_object_set (settings, "gtk-recent-files-max-age", max_age, NULL);
  else if (g_str_equal (mode, "disable"))
    g_object_set (settings, "gtk-recent-files-enabled", FALSE, NULL);
  else if (!g_str_equal (mode, "control"))
    g_error ("unknown mode %s", mode);

  spin (2000);

  {
    int n_items;
    gboolean has_b = file_has_b (&n_items);

    g_print ("%s: B in file: %s, B in manager: %s, items in file: %d\n", mode,
             has_b ? "yes" : "NO",
             gtk_recent_manager_has_item (manager, "file:///tmp/b.txt") ? "yes" : "NO",
             n_items);
  }

  g_object_unref (manager);
  g_free (filename);

  return 0;
}
