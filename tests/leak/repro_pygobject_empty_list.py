"""PyGObject 3.50: every call returning an empty GSList/GList with
transfer container leaks 48 bytes of malloc memory (TextIter.get_marks()
on a position without marks, Widget.list_mnemonic_labels(), ...).
strv returns do not leak.

Run (isolated XDG dirs): xvfb-run -a python3 tests/leak/repro_pygobject_empty_list.py
Prints "malloc 48.0 B/call" for the two list cases.
"""
import gi, ctypes, sys, tracemalloc, gc
gi.require_version('Gtk','4.0')
from gi.repository import Gtk, GLib, Gio
class M(ctypes.Structure):
    _fields_=[(n,ctypes.c_size_t) for n in "arena ordblks smblks hblks hblkhd usmblks fsmblks uordblks fordblks keepcost".split()]
libc=ctypes.CDLL("libc.so.6"); libc.mallinfo2.restype=M
def inuse(): return libc.mallinfo2().uordblks
b=Gtk.TextBuffer(); b.set_text("abc ñ "*100)
it2=b.get_iter_at_offset(50)
lbl=Gtk.Label()
store=Gio.ListStore()
cases=[("TextIter.get_marks (empty GSList, container)", lambda: it2.get_marks()),
       ("Widget.list_mnemonic_labels (empty GList, container)", lambda: lbl.list_mnemonic_labels()),
       ("GLib.get_system_data_dirs (strv)", lambda: GLib.get_system_data_dirs()),
       ]
for name, f in cases:
    for _ in range(1000): f()
    gc.collect()
    tracemalloc.start()
    a=inuse(); s0=tracemalloc.get_traced_memory()[0]
    for _ in range(100000): f()
    gc.collect()
    print(f"{name}: malloc {(inuse()-a)/100000:.1f} B/call, python-traced {(tracemalloc.get_traced_memory()[0]-s0)/100000:.1f} B/call")
    tracemalloc.stop()
