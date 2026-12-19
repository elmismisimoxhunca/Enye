"""PyGObject 3.50 + GTK 4: a widget whose template has a signal handler
(Gtk.Template.Callback) is never freed: the handler's closure keeps the
bound method (and so the instance) alive after the widget is destroyed.

Run (isolated XDG dirs): xvfb-run -a python3 tests/leak/repro_template_callback.py
Prints "WithCallback: 200/200 still alive" with PyGObject 3.50.0.

A builder scope whose closures hold the instance weakly avoids it
(WithCallback: 0/200), but in Enye a closed window stays alive through
other cycles too (see the leak report), so Enye does not ship it.
"""
import gc
import sys
import weakref
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, GObject, Gtk  # noqa: E402

UI_CB = """<interface><template class="WithCallback" parent="GtkWindow">
  <child><object class="GtkButton"><signal name="clicked" handler="on_clicked"/></object></child>
</template></interface>"""
UI_NO_CB = """<interface><template class="WithoutCallback" parent="GtkWindow">
  <child><object class="GtkButton"/></child>
</template></interface>"""


@Gtk.Template(string=UI_CB)
class WithCallback(Gtk.Window):
    __gtype_name__ = "WithCallback"

    clicks = 0

    @Gtk.Template.Callback()
    def on_clicked(self, button):
        assert isinstance(button, Gtk.Button)
        WithCallback.clicks += 1


@Gtk.Template(string=UI_NO_CB)
class WithoutCallback(Gtk.Window):
    __gtype_name__ = "WithoutCallback"


def check(cls, n=200):
    refs = []
    for _ in range(n):
        w = cls()
        w.present()
        if hasattr(w, "clicks"):
            w.get_child().emit("clicked")
        refs.append(weakref.ref(w))
        w.destroy()
        del w
    ctx = GLib.MainContext.default()
    while ctx.iteration(False):
        pass
    gc.collect()
    alive = sum(r() is not None for r in refs)
    print(f"{cls.__name__}: {alive}/{n} still alive after destroy + gc", flush=True)
    return alive


Gtk.init()
a = check(WithoutCallback)
b = check(WithCallback)
assert WithCallback.clicks == 200, WithCallback.clicks
sys.exit(0 if b == 0 else 1)
