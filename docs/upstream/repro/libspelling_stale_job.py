"""libspelling 0.4.8: a check job that finishes after its engine was
invalidated (spelling_engine_invalidate_all(), e.g. on set_enabled or a
language change) applies its fragment offsets to text that has changed
since. If the text shrank, GTK/libspelling abort in the text region code
(_cjh_text_region_remove) or misplace underlines.

Run in an isolated session (it needs a display and a dictionary, e.g.
hunspell-en-us; it creates no files):
    xvfb-run -a python3 libspelling_stale_job.py [rounds]
Exits 0 and prints "survived" if no abort happened; an abort kills the
process (SIGABRT, exit code 134 from the shell):

    ERROR:../lib/cjhtextregion.c:1111:_cjh_text_region_remove:
    assertion failed: (offset < region->length)

It is a race: on Debian 13 (libspelling 0.4.8, GTK 4.18.6, 16 cores) it
aborted in 2 of 6 runs, always within the first 150 rounds; run it a few
times. patches/libspelling-0001-engine-ignore-results-of-stale-jobs.patch
is the proposed fix (written from code reading, not compiled).
"""
import random
import sys
import time

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("GtkSource", "5")
gi.require_version("Spelling", "1")
from gi.repository import GLib, Gtk, GtkSource, Spelling  # noqa: E402

ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 400
WORDS = "helo wrold misspeled textt quik bronw foxx jumpd ovver lazzy dogg "
rnd = random.Random(5)

Gtk.init()
buffer = GtkSource.Buffer()
view = GtkSource.View(buffer=buffer)
win = Gtk.Window(child=Gtk.ScrolledWindow(child=view), default_width=800, default_height=600)
win.present()
checker = Spelling.Checker.get_default()
adapter = Spelling.TextBufferAdapter.new(buffer, checker)
adapter.set_enabled(True)
view.set_extra_menu(adapter.get_menu_model())
view.insert_action_group("spelling", adapter)

ctx = GLib.MainContext.default()


def spin(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        ctx.iteration(False)


buffer.set_text(WORDS * 400)
spin(1.0)
for i in range(ROUNDS):
    # Fresh unchecked text, so that a check job starts in its thread...
    buffer.insert(buffer.get_end_iter(), WORDS * rnd.randint(20, 200))
    spin(rnd.choice([0.0005, 0.002, 0.005, 0.01]))
    # ...invalidate the engine while the job may be running...
    adapter.set_enabled(not adapter.get_enabled())
    # ...and shrink the text before the stale job finishes.
    n = buffer.get_char_count()
    start = buffer.get_iter_at_offset(max(0, n - rnd.randint(2000, 20000)))
    buffer.delete(start, buffer.get_end_iter())
    spin(0.03)
    if i % 50 == 0:
        print("round", i, "chars", buffer.get_char_count(), flush=True)
print("survived", ROUNDS, "rounds")
