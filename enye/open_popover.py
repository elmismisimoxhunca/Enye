# Copyright (C) 2022, Manuel Genovés <manuel.genoves@gmail.com>
#               2021, Christian Hergert <chergert@redhat.com>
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
"""Open/recents popover
"""

import os
from gettext import gettext as _

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gio, GLib, GObject, Gtk

from .settings import Settings
from . import child_processes

# Rows shown without a search. A GtkListBox builds every row up front, so
# thousands of recent markdown files made the popover very slow (#592).
MAX_ROWS = 100


class RecentItem(GObject.Object):
    def __init__(self, name, path, uri, **kwargs):
        super().__init__(**kwargs)
        self.name: str = name
        self.path: str = path
        self.uri: str = uri


def _exists(uri):
    """Runs in a worker thread: a stat() can block for seconds on a network
    mount or a sleeping disk."""
    path = Gio.File.new_for_uri(uri).get_path()
    if path is None:
        return True     # non-local URI: assume it exists, like GtkRecentInfo
    return os.path.exists(path)


@Gtk.Template(resource_path='/app/enye/Enye/ui/Recents.ui')
class EnyeOpenPopover(Gtk.Popover):

    __gtype_name__ = "EnyeOpenPopover"

    """Open/recents popover

    Upstream (#592, "recent files dropdown very slow") rebuilt a model shared
    by every popover of every window on each RecentManager "changed" signal
    (any application writing recently-used.xbel emits it), called the
    synchronous GtkRecentInfo.exists() (a stat()) for every item on the main
    thread, removed missing files from the global recent list one by one
    (each removal rewrites the file and emits "changed" again) and created a
    row for every item. Now each popover has its own model, is only rebuilt
    while it is shown (or the next time it is shown), the existence check
    runs in a worker thread, missing files are hidden rather than deleted
    from the user's recent list, and at most MAX_ROWS rows are shown.
    """

    list_box = Gtk.Template.Child()
    stack = Gtk.Template.Child()
    empty = Gtk.Template.Child()
    recent = Gtk.Template.Child()
    search_entry = Gtk.Template.Child()

    # Not at import time: the application first passes the desktop's recent
    # files settings to GTK (see follow_desktop_recent_files_settings).
    recents_manager = None

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self.model = Gio.ListStore.new(RecentItem)
        self.list_box.bind_model(self.model, self.create_row)
        self.stack.set_visible_child(self.empty)

        self._dirty = True
        self._generation = 0
        self._missing = set()

        self.connect("show", self._on_show)
        self.recents_manager = Gtk.RecentManager.get_default()
        self._recents_changed_id = self.recents_manager.connect("changed", self.on_manager_changed)

    def release(self):
        """The window closes. The recent manager is shared by every window:
        its handler would keep this popover (and its window) alive."""
        if self._recents_changed_id:
            self.recents_manager.disconnect(self._recents_changed_id)
            self._recents_changed_id = 0
        self.list_box.bind_model(None, None)

    def create_row(self, item, **args):
        row = Adw.ActionRow.new()
        row.item = item
        row.set_title(item.name)
        row.set_subtitle(item.path)

        delete_button = Gtk.Button.new_from_icon_name("window-close-symbolic")
        delete_button.add_css_class("flat")
        delete_button.add_css_class("circular")
        delete_button.set_valign(Gtk.Align.CENTER)
        delete_button.connect("clicked", self.on_delete_click, item)

        row.add_suffix(delete_button)
        row.set_activatable(True)
        row.set_action_name("win.open_file")
        row.set_action_target_value(GLib.Variant.new_string(item.uri))

        return row

    def _on_show(self, *_args):
        if self._dirty:
            self._refresh()

    def on_manager_changed(self, *args, **kwargs):
        self._dirty = True
        if self.get_visible():
            self._refresh()

    def _markdown_items(self):
        items = [item for item in self.recents_manager.get_items()
                 if item.get_mime_type() == 'text/markdown']
        items.sort(key=lambda item: item.get_modified().to_unix(), reverse=True)
        return items

    def _refresh(self):
        self._dirty = False
        self._generation += 1
        generation = self._generation
        # Only plain data crosses to the worker thread.
        candidates = [(item.get_uri(), item.get_display_name(), item.get_uri_display())
                      for item in self._markdown_items()]
        if not self.model.get_n_items():
            # First fill: show what we have now, hide missing files later.
            self._populate(candidates)

        def check():
            missing = {uri for uri, _name, _display in candidates if not _exists(uri)}
            GLib.idle_add(self._check_done, generation, candidates, missing)

        child_processes.start_worker(check, name="recents-exists")

    def _check_done(self, generation, candidates, missing):
        if generation == self._generation:
            self._missing = missing
            self._populate(candidates)
        return GLib.SOURCE_REMOVE

    def _populate(self, candidates):
        query = self.search_entry.get_text().casefold()
        rows = []
        for uri, display_name, uri_display in candidates:
            if uri in self._missing:
                continue
            if query and query not in display_name.casefold():
                continue
            name = GLib.markup_escape_text(display_name)
            path = GLib.markup_escape_text(uri_display or "").removesuffix(f'/{name}')
            rows.append(RecentItem(name, path, uri))
            if len(rows) >= MAX_ROWS:
                break
        # One items-changed instead of one per row.
        self.model.splice(0, self.model.get_n_items(), rows)
        self.stack.set_visible_child(self.recent if (self.model or query) else self.empty)
        return GLib.SOURCE_REMOVE

    @Gtk.Template.Callback()
    def on_search_entry_changed_cb(self, search_entry):
        candidates = [(item.get_uri(), item.get_display_name(), item.get_uri_display())
                      for item in self._markdown_items()]
        self._populate(candidates)

    def on_delete_click(self, _widget, item):
        try:
            self.recents_manager.remove_item(item.uri)
        except GLib.Error:
            pass
