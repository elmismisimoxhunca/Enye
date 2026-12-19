#!/usr/bin/env python3
"""Helper for test_gtk.py: open several editors, report, then wait to be
killed.  With "upstream" as argument, uses upstream's multiprocessing
StatsCounter instead (to show that the test detects leftovers)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gtk_env  # noqa: E402,F401

from gi.repository import GLib, Gtk  # noqa: E402

import corpus  # noqa: E402

Gtk.init()

if len(sys.argv) > 1 and sys.argv[1] == "upstream":
    import upstream_stats_counter
    counters = [upstream_stats_counter.StatsCounter(lambda stats: None)
                for _ in range(3)]
    for counter in counters:
        counter.count(corpus.markdown_document(1, 20000))
else:
    import test_gtk
    editors = [test_gtk.Editor() for _ in range(3)]
    for i, editor in enumerate(editors):
        editor.load(corpus.markdown_document(30 + i, 100000))
    # Keep one busy with a large count when the kill comes.
    editors[0].buffer.set_text(corpus.sized_documents()["1m"], -1)

print("READY", os.getpid(), flush=True)
GLib.MainLoop().run()
