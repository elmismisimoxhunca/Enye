"""GTK 4.18: a GtkTextBuffer's line structure depends on its edit history
when a lone CR is left behind.

set_text("a\r\nb") gives 2 lines; deleting the "\n" leaves "a\rb" as ONE
line, while a fresh buffer with the same text "a\rb" has 2 lines: lines are
only split on insertion, never re-split after a deletion.

Run: xvfb-run -a python3 gtk_textbuffer_lone_cr.py   (needs no settings or files)
"""
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

b = Gtk.TextBuffer()
b.set_text("a\r\nb")
print('after set_text("a\\r\\nb"): lines =', b.get_line_count())
b.delete(b.get_iter_at_offset(2), b.get_iter_at_offset(3))   # delete the "\n"
t = b.get_text(*b.get_bounds(), True)
f = Gtk.TextBuffer()
f.set_text(t)
print('after deleting "\\n": text=%r lines=%d; fresh buffer with the same text: lines=%d'
      % (t, b.get_line_count(), f.get_line_count()))
