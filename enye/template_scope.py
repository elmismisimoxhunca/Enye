# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License version 3, as published
# by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful, but
# WITHOUT ANY WARRANTY; without even the implied warranties of
# MERCHANTABILITY, SATISFACTORY QUALITY, or FITNESS FOR A PARTICULAR
# PURPOSE.  See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program.  If not, see <http://www.gnu.org/licenses/>.
# END LICENSE

"""Template signal handlers that do not keep their widget alive forever.

With PyGObject 3.50 and GTK 4, every ``Gtk.Template.Callback`` handler
makes its widget immortal: the closure PyGObject's builder scope hands to
GTK appears never to be freed, and it holds the handler bound to the
instance. Together with the handlers released in connections.py, this
kept every closed window (its text view, buffer, layout and every
templated child) for the rest of the session: about 2.5 MB per closed
75 KB document. Reproducer: tests/leak/repro_template_callback.py.

``install()`` replaces PyGObject's builder scope for the templates defined
afterwards (it must run before the template classes are created: it is
called from ``enye/__init__.py``) with one whose closures hold the
instance weakly. If the closure itself is still never freed, it is a few
hundred bytes. Everything else behaves as with PyGObject's own scope.
"""

import weakref

from gi import _gtktemplate


def _define_builder_scope():
    from gi.repository import GObject, Gtk  # pylint: disable=import-outside-toplevel

    class WeakBuilderScope(GObject.GObject, Gtk.BuilderScope):
        """PyGObject's BuilderScope (gi/_gtktemplate.py) for templates,
        with handlers that refer to their instance weakly."""

        def __init__(self, scope_object=None):
            super().__init__()
            # Only template scopes (no scope object) are ever created by
            # register_template.
            assert scope_object is None

        def do_create_closure(self, builder, func_name, flags, obj):
            current = builder.get_current_object()
            methods = getattr(current, "__gtktemplate_methods__", None)
            if not methods or func_name not in methods:
                return None
            current.__gtktemplate_handlers__.add(func_name)
            if int(flags & Gtk.BuilderClosureFlags.SWAPPED):
                raise RuntimeError("%r not supported" % GObject.ConnectFlags.SWAPPED)
            handler = getattr(type(current), methods[func_name])
            if not callable(handler):
                raise TypeError("Handler %s is not a method" % func_name)
            instance = weakref.ref(current)
            swap_data = obj

            def closure(*args):
                inst = instance()
                if inst is None:
                    return None
                if swap_data is not None:
                    # PyGObject passes the object= attribute last.
                    args = args + (swap_data,)
                return handler(inst, *args)

            closure.__gtk_template__ = True
            return closure

    return WeakBuilderScope


_installed = False


def install():
    global _installed  # pylint: disable=global-statement
    if _installed or not hasattr(_gtktemplate, "define_builder_scope"):
        return
    _gtktemplate.define_builder_scope = _define_builder_scope
    _installed = True
