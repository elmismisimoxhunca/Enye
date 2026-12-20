# GTK: verification notes (not for upstream)

Done on 2026-12-19 and 2026-12-20 on Debian 13. No sudo, nothing installed system-wide. The real `~/.local/share/recently-used.xbel` was never touched: the C reproducer writes only to the directory passed on the command line (a fresh scratchpad `mktemp -d`, removed afterwards), and every run also had temporary XDG_* directories.

## Sources and build

- `git clone --filter=blob:none https://gitlab.gnome.org/GNOME/gtk.git ~/projects/upstream/gtk`, main d16ea3818d (2026-12-18), version 4.25.2.
- Debian 4.18.6 was tested with the system package (`libgtk-4-1` 4.18.6+ds-2). I did not build the 4.18.6 tag: the relevant code (`gtk_recent_manager_init`, `gtk_recent_manager_enabled_changed`) is identical there (`git show 4.18.6:gtk/gtkrecentmanager.c`).
- main needs GLib >= 2.89.3 and Pango >= 1.59. I built GLib 2.90.3 and Pango 1.59.0 (fontconfig came in as a Pango subproject) into `~/projects/upstream/prefix`. The other dependencies come from Debian `-dev` packages unpacked into `~/projects/upstream/sysroot` (`apt-get download` + `dpkg -x`; libdrm-dev was added for GTK).
- `meson setup _build --prefix=$P --libdir=lib -Dx11-backend=true -Dwayland-backend=false -Dbroadway-backend=false -Dmedia-gstreamer=disabled -Dprint-cups=disabled -Dprint-cpdb=disabled -Dvulkan=disabled -Dcloudproviders=disabled -Dsysprof=disabled -Dtracker=disabled -Dcolord=disabled -Daccesskit=disabled -Dintrospection=disabled -Ddocumentation=false -Dman-pages=false -Dbuild-demos=false -Dbuild-examples=false -Dbuild-tests=false -Dbuild-testsuite=true`
- `ninja -C _build -k 0`: everything builds except `testsuite/gdk/waylandsocket`. That target fails to link with the Wayland backend disabled (undefined `gdk_wayland_display_get_type`). It is unrelated to this report, and the same before and after the patch.
- Unpatched main was also installed into `~/projects/upstream/prefix`, for the GtkSourceView master build. The tree at `~/projects/upstream/gtk` still has the patch applied in its source, but `_build` currently holds the unpatched objects.
- The reproducer was compiled against the Debian headers (`rr-system`) and against main's build tree (`rr-main`, rpath to `_build/gtk`).
- Isolation: `. ~/projects/upstream/run/isolate.sh`, then `xvfb-run -a`.

## Results

`logs/repro-before.log` (Debian 4.18.6, then main unpatched) and `logs/repro-after.log` (main + patch), 3 runs per mode:

```
before, both versions:
  control:      B in file: yes, B in manager: yes, items in file: 2
  same-enabled: B in file: NO,  B in manager: NO,  items in file: 1
  same-max-age: B in file: yes, B in manager: yes, items in file: 2
  disable:      B in file: NO,  B in manager: NO,  items in file: 0
after (main + patch):
  control / same-enabled / same-max-age: B in file: yes, B in manager: yes, items in file: 2
  disable:                               B in file: NO,  B in manager: NO,  items in file: 0
```

Delay between the other writer and the `g_object_set` (Debian 4.18.6, same-enabled, 1 run each; console output, not saved to a log):

```
delay 50:   B in file: NO, B in manager: NO
delay 200:  B in file: NO, B in manager: NO
delay 300:  B in file: NO, B in manager: NO
delay 1000: B in file: yes, B in manager: yes
```

The old Python reproducer (`docs/upstream/repro/gtk_recent_settings_rewrite.py`, temporary XDG_DATA_HOME) on 4.18.6 also showed the rewrite: set-then-mgr 4947 -> 4947 bytes; mgr-set-spin and enabled-only 4947 -> 5349 bytes.

`meson test -C _build recentmanager defaultvalue objects-finalize notify` (`logs/test-before.log`, `logs/test-after.log`): 4/4 OK before and after (11, 601, 602 and 249 subtests).

## Changes to the original claim

- "max-age" is dropped. Only `notify::gtk-recent-files-enabled` is connected. Setting `gtk-recent-files-max-age` to its current value left the file unchanged on both versions (`same-max-age` mode).
- The impact window is "until the manager has processed the file-monitor event for the other write". With the 250 ms coalescing, that was at least 300 ms and less than 1000 ms in my runs. I did not measure it more precisely.

## Not verified

- Whether desktop settings (XSETTINGS, the GNOME settings portal) re-send this setting with an unchanged value. If they did, the bug would hit apps that never set the property themselves. I did not test this, and the report doesn't claim it.
- Losses from `add_item()` or a real enable/disable that coincide with another process's write (a general race). Not tested; ISSUE.md only mentions reload-and-merge as an untested option.
- The 4.18.6 tag was not built and patched. The patch was only built and tested on main.
- No regression test was added to `testsuite/gtk/recentmanager.c`. ISSUE.md describes one.
