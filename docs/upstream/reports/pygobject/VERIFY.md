# PyGObject: verification notes (not for upstream)

Done on 2026-12-21 on Debian 13, 16 cores. No sudo, nothing installed system-wide.

## Versions

- Debian packages: `python3-gi` 3.50.0-4+b1, `python3.13` 3.13.5-2+deb13u5, `libgtk-4-1` 4.18.6+ds-2, `libglib2.0-0t64` 2.84.4-3~deb13u5, `xvfb` 2:21.1.16-1.3+deb13u4.
- PyGObject main: `git clone --depth 1 https://gitlab.gnome.org/GNOME/pygobject.git`, 18f8d692dcf5c68005ffbac5851a5558832c9426 (2026-12-19, "Use the latest 3.15 version again"), reports 3.59.1.

## Build of main (kept out of system paths)

- Debian's `libgirepository-2.0-dev` headers and `.pc` file were already unpacked in the private sysroot used for the other reports (`apt-get download` + `dpkg -x`, `. ~/projects/upstream/env.sh`). Its `.pc` file lacks `-I…/include/glib-2.0`, so `CFLAGS=-idirafter <sysroot>/usr/include/glib-2.0` was added.
- `meson setup _build-orig -Dpycairo=disabled -Dtests=false --prefix=<scratch>/prefix-orig && ninja && meson install` (unpatched), and the same with the patch into `<scratch>/prefix`. Both builds have no compiler warnings.
- They ran through `PYTHONPATH=<prefix>/lib/python3/dist-packages`; `gi.__file__` and `gi.__version__` (3.59.1) confirmed which one was loaded, and that only the patched one has `gi._gi.set_unref_in_main_context`.
- `git apply --check pygobject-defer-unref.diff` succeeds on 18f8d692.

## Isolation

Every run: `python3 ~/projects/enye/tests/isolation.py -- xvfb-run -a nice -n 19 python3 -X faulthandler pygobject_gc_offthread_finalize.py MODE ...`. That gives private XDG_* directories, in-memory GSettings, a private D-Bus session and Xvfb, and checks afterwards that the user's state didn't change. Before each run the script waited while a `run-tests perf` process was active (there was none).

## Results

Logs: `logs/<build>-<mode>-<n>.log`, summary in `logs/summary.txt`. Durations are rounded down to whole seconds (a locale problem in the timing printf; the start/end times weren't kept to better precision).

| Build | Mode | Runs | Result |
|---|---|---|---|
| Debian 3.50.0 | deterministic | 3 | exit 1 each: 6 of 6 objects finalized in the worker |
| Debian 3.50.0 | natural 30 s | 3 | crash each: SIGABRT after 11 s (`malloc(): unsorted double linked list corrupted`), SIGSEGV after 6 s and 12 s (main thread in `MainContext.iteration()`, after a "Source ID was not found" warning) |
| Debian 3.50.0 | workaround 30 s | 3 | exit 0 each: 828, 834, 846 objects, all on the main thread |
| main unpatched | deterministic | 3 | exit 1 each: 6 of 6 in the worker |
| main unpatched | natural 30 s | 3 | crash each: SIGSEGV after 12 s and after 1 s (crashing thread: the worker, "Garbage-collecting"), SIGABRT after 1 s (GtkTextView `quantize_value` assertion; the main thread was itself collecting at that moment) |
| main + patch | deterministic --opt-in | 3 | exit 0 each: 6 of 6 on the main thread |
| main + patch | natural 30 s --opt-in | 3 | exit 0 each: 822, 834, 840 objects, all on the main thread |
| main + patch | natural 30 s, no opt-in | 1 | exit 1: no crash within 30 s, but all 1914 objects finalized in the worker |

Before this matrix, a preliminary version of the script (the same `natural` and `workaround` code; it didn't have `--opt-in` and the deterministic mode didn't iterate the context after the worker) was run on Debian 3.50.0: natural crashed 3 of 3 at 20 s, then 3 of 6 at 30 s (SIGSEGV at about 5 s and 16 s, the `gtk_text_view_validate_onscreen` abort at 9 s); the 3 runs that completed finalized all their objects in the worker (1494 and 1542 in two of them; the third's count wasn't noted). Workaround passed 3 of 3 at 30 s. Those logs weren't kept (the directory was cleared before the final matrix); ISSUE.md quotes only that summary.

Note on throughput: with the objects finalized on the main thread (workaround, or the patch) the main thread opens about 140 windows in 30 s instead of about 320. The finalization work moves to the main thread, which is the point, but it is not free.

## Caveats

- Enye's original crash (SIGABRT in the statistics worker, "Garbage-collecting") was captured with faulthandler on 2026-12-20; the core file is no longer in `build/test-results/full/stats/cores/`, and gdb isn't installed, so no native backtrace exists for it. The reproducer's crash in `logs/main-unpatched-natural-1.log` has the same Python-level shape (worker thread "Garbage-collecting").
- The patch's opt-in is a private `_gi` function only to keep the sketch small. PyGObject's own test suite was not run (built with `-Dtests=false`); the `do_dispose` path (`pygobject_finalize`) is not covered, as ISSUE.md says.
- The crashes are races, so their exact form varies (SIGSEGV in either thread, or various GTK assertions in GtkTextView). The `weak_ref` check is the deterministic part.
- Upstream search (2026-12-21): GitLab issue search through the API (`/api/v4/projects/GNOME%2Fpygobject/issues?search=...`, state all) for garbage, gc.collect, finaliz, cycle, collector, worker, dispose, "main thread", "another thread", "wrong thread", non-main, thread, unref, toggle. Closest: #184 (closed, "Thread safety clarifications?", about a worker holding a widget reference), #773 (open, `pygobject_data_free` in a GDBus worker at interpreter shutdown), #466 (closed, GtkFileChooserNative crash, unrelated). GTK #123 is the GTK side of #184. Bugzilla 651795, 709223 and 731501 are about the GC and wrappers, not about the collecting thread. The threading guide (`docs/guide/threading.rst` on main, and pygobject.gnome.org/guide/threading.html) has no mention of the garbage collector or finalization. Issue comments need a GitLab login and weren't read.
