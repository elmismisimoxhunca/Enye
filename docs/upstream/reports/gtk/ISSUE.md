# GTK: ISSUE draft

Ready to paste into https://gitlab.gnome.org/GNOME/gtk/-/issues/new.
Attach `recent-settings-rewrite.c` and `gtk-recentmanager-same-value.diff`.

---

**Title:** GtkRecentManager: setting gtk-recent-files-enabled to its current value rewrites the list and drops other applications' new entries

### Affected versions

- GTK 4.18.6 (Debian 13 package `libgtk-4-1` 4.18.6+ds-2): reproduced.
- GTK `main` at d16ea381 (2026-12-18, reports 4.25.2): reproduced.

### Symptom and impact

`GtkRecentManager` connects to `notify::gtk-recent-files-enabled` on the default `GtkSettings`. Every notification marks the manager dirty, and 250 ms later it writes its in-memory list to `recently-used.xbel`. `GtkSettings` also emits that notification when an application sets the property to the value it already has. Nothing has changed then, but the file is rewritten from memory anyway.

If another application added an entry to the file shortly before, and the manager has not reloaded the file yet, the rewrite drops that entry. In my tests that happens when the setting is set 0 to 300 ms after the other application's write. With a 1000 ms gap the entry survived.

I found this in an application that applies its own recent-files preference with `g_object_set (settings, "gtk-recent-files-enabled", ...)`. In one of its tests, entries written to the file after the manager had loaded it were all lost.

`gtk-recent-files-max-age` is not affected: the manager doesn't listen to it, and setting it to the same value didn't change the file in my tests.

### Reproduction

`recent-settings-rewrite.c` (attached) uses its own list file in a directory you give it (pass an empty temporary directory), not the user's `recently-used.xbel`. It writes a list with one entry, A, and creates a manager for that file. Then, playing the other application, it writes the file again with A and B, without letting the main loop run. Depending on the mode, it then sets a setting, waits 2 seconds, and checks the file.

```
cc recent-settings-rewrite.c $(pkg-config --cflags --libs gtk4) -o recent-settings-rewrite
for mode in control same-enabled same-max-age disable; do
  d=$(mktemp -d); xvfb-run -a ./recent-settings-rewrite $mode $d; rm -r $d
done
```

Actual output (identical on 4.18.6 and `main`, 3 runs each):

```
control: B in file: yes, B in manager: yes, items in file: 2
same-enabled: B in file: NO, B in manager: NO, items in file: 1
same-max-age: B in file: yes, B in manager: yes, items in file: 2
disable: B in file: NO, B in manager: NO, items in file: 0
```

Expected: `same-enabled` should behave like `control`: B stays in the file. (`disable` is a real change, and clearing the list there is correct.)

An optional third argument adds a delay between the other application's write and the `g_object_set()`. On 4.18.6, B was lost with 50, 200 and 300 ms, and kept with 1000 ms.

### Root cause (main, d16ea381)

- gtk/gtkrecentmanager.c:328: `gtk_recent_manager_init()` connects `gtk_recent_manager_enabled_changed()` to `notify::gtk-recent-files-enabled`.
- :418: `gtk_recent_manager_enabled_changed()` sets `is_dirty` and calls `gtk_recent_manager_changed()` without looking at the value.
- :1377/:1387: `gtk_recent_manager_changed()` coalesces changes in a 250 ms timeout. A file-monitor event for the other application's write that arrives in that window is folded into the same emission.
- :425/:483: `gtk_recent_manager_real_changed()` sees `is_dirty`, so it writes `priv->recent_items` with `g_bookmark_file_to_file()` instead of reloading the file with `build_recent_items_list()`.
- gtk/gtksettings.c:930: the `gtk-recent-files-enabled` pspec has no `G_PARAM_EXPLICIT_NOTIFY`, and `gtk_settings_set_property()` (:1331) stores the value without comparing it. So GObject notifies on every set.

### Suggested fix

In `gtk_recent_manager_enabled_changed()` (gtk/gtkrecentmanager.c:418), compare the new value of `gtk-recent-files-enabled` with the last value the manager saw, and return without marking the manager dirty when it hasn't changed. The manager then only rewrites the file when recent files really get enabled or disabled, which is the case the handler exists for.

Another option is to make `GtkSettings` notify only on real changes, but that affects every setting, so I suggest keeping the fix local to the manager.

This does not cover a real change (or an `add_item()`) that coincides with another process's write. That would need a reload-and-merge before writing. I did not test that case.

A test in testsuite/gtk/recentmanager.c could create a manager for a temporary file, add an entry to the file behind its back, set the property to its current value, and check that the entry is still in the file after the coalescing timeout.

### Illustrative patch

This is a minimal sketch showing the idea. It was used to confirm that the approach fixes the reproducer, not as a submission to apply. It is against `main` d16ea381:

```diff
--- a/gtk/gtkrecentmanager.c
+++ b/gtk/gtkrecentmanager.c
@@ -157,6 +157,7 @@ struct _GtkRecentManagerPrivate
   char *filename;
 
   guint is_dirty : 1;
+  guint enabled : 1;
 
   int size;
 
@@ -206,7 +207,9 @@ static void     gtk_recent_manager_clamp_to_age        (GtkRecentManager  *manag
 static void     gtk_recent_manager_clamp_to_size       (GtkRecentManager  *manager,
                                                         const int          size);
 
-static void     gtk_recent_manager_enabled_changed     (GtkRecentManager  *manager);
+static void     gtk_recent_manager_enabled_changed     (GtkRecentManager  *manager,
+                                                        GParamSpec        *pspec,
+                                                        GtkSettings       *settings);
 
 
 static void     build_recent_items_list                (GtkRecentManager  *manager);
@@ -322,11 +325,19 @@ gtk_recent_manager_init (GtkRecentManager *manager)
 
   priv->size = 0;
   priv->filename = NULL;
+  priv->enabled = TRUE;
 
   settings = gtk_settings_get_default ();
   if (settings)
-    g_signal_connect_swapped (settings, "notify::gtk-recent-files-enabled",
-                              G_CALLBACK (gtk_recent_manager_enabled_changed), manager);
+    {
+      gboolean enabled;
+
+      g_object_get (settings, "gtk-recent-files-enabled", &enabled, NULL);
+      priv->enabled = enabled;
+
+      g_signal_connect_swapped (settings, "notify::gtk-recent-files-enabled",
+                                G_CALLBACK (gtk_recent_manager_enabled_changed), manager);
+    }
 }
 
 static void
@@ -415,8 +426,21 @@ gtk_recent_manager_dispose (GObject *gobject)
 }
 
 static void
-gtk_recent_manager_enabled_changed (GtkRecentManager *manager)
+gtk_recent_manager_enabled_changed (GtkRecentManager *manager,
+                                    GParamSpec       *pspec,
+                                    GtkSettings      *settings)
 {
+  gboolean enabled;
+
+  /* GtkSettings notifies even if the value did not change. Writing
+   * the list out in that case is useless, and it overwrites entries
+   * that other processes added to the file since we last read it.
+   */
+  g_object_get (settings, "gtk-recent-files-enabled", &enabled, NULL);
+  if (enabled == manager->priv->enabled)
+    return;
+
+  manager->priv->enabled = enabled;
   manager->priv->is_dirty = TRUE;
   gtk_recent_manager_changed (manager);
 }
```

### What I tested

Everything ran under `xvfb-run` with temporary XDG directories and `GSETTINGS_BACKEND=memory`. `main` was built with the X11 backend only, against GLib 2.90.3 and Pango 1.59.0.

| Build | control | same-enabled | same-max-age | disable |
|---|---|---|---|---|
| 4.18.6 (Debian) | B kept | **B lost** | B kept | list cleared |
| main d16ea381 | B kept | **B lost** | B kept | list cleared |
| main d16ea381 + patch | B kept | B kept | B kept | list cleared |

(3 runs per cell; all runs gave the same result.)

`meson test` for `recentmanager`, `defaultvalue`, `notify` and `objects-finalize` passed 4/4 both before and after the patch.

The analysis, reproducer and illustrative patch were prepared with an AI assistant (Claude) and tested as described. I'm not a GTK developer: the patch only shows where the problem is and one way to address it. Please implement the fix as you see fit.
