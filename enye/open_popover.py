# Copyright (C) 2022, Manuel Genovés <manuel.genoves@gmail.com>
#               2021, Christian Hergert <chergert@redhat.com>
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

from gettext import gettext as _
from os import close

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gio, GLib, GObject, Gtk

from .settings import Settings


class RecentItem(GObject.Object):
    def __init__(self, name, path, uri, **kwargs):
        super().__init__(**kwargs)
        self.name: str = name
        self.path: str = path
        self.uri: str = uri

@Gtk.Template(resource_path='/app/enye/Enye/ui/Recents.ui')
class EnyeOpenPopover(Gtk.Popover):

    __gtype_name__ = "EnyeOpenPopover"

    """Open/recents popover
    """

    list_box = Gtk.Template.Child()
    stack = Gtk.Template.Child()
    empty = Gtk.Template.Child()
    recent = Gtk.Template.Child()


    recents_manager = Gtk.RecentManager.get_default()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        # One model per popover, filled only when the popover is shown.
        # (Apostrophe shared one model between all popovers and rebuilt every
        # row of every popover whenever any application touched the recent
        # files list, checking each file on disk on the main thread -- also
        # while the user was typing.)
        self.model = Gio.ListStore.new(RecentItem)
        self.list_box.bind_model(self.model, self.create_row)
        self.stack.set_visible_child(self.empty)
        self.connect("show", self.on_manager_changed)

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

    def on_manager_changed(self, *args, **kwargs):
        self.model.remove_all()
        recents_list = filter(lambda item: item.get_mime_type() == 'text/markdown',
                              self.recents_manager.get_items())
        for item in recents_list:
            if item.exists():
                name = GLib.markup_escape_text(item.get_display_name())
                path = GLib.markup_escape_text(item.get_uri_display()).removesuffix(f'/{name}')
                self.model.append(RecentItem(name, path, item.get_uri()))
            else:
                self.recents_manager.remove_item(item.get_uri())

        self.stack.set_visible_child(self.recent if self.model else self.empty)

    @Gtk.Template.Callback()
    def on_search_entry_changed_cb(self, search_entry):
        filtered_list = filter(lambda item: item.get_mime_type() == 'text/markdown' and
                                            search_entry.get_text().casefold() in item.get_display_name().casefold(),
                               self.recents_manager.get_items())

        self.model.remove_all()
        for item in filtered_list:
            self.model.append(RecentItem(GLib.markup_escape_text(item.get_display_name()), GLib.markup_escape_text(item.get_uri_display()), item.get_uri()))

    def on_delete_click(self, _widget, item):
        self.recents_manager.remove_item(item.uri)
        self.on_manager_changed()
