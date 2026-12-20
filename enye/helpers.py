# Copyright (C) 2022, Manuel Genovés <manuel.genoves@gmail.com>
#               2019, Wolf Vollprecht <w.vollprecht@gmail.com>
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

"""Helpers for the application."""
import logging
import os
import shutil
from contextlib import contextmanager
from gettext import gettext as _
from typing import List

import gi
from gi.overrides.Pango import Pango

gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gio, Gtk, Gdk, Gsk, GLib  # pylint: disable=E0611

from enye import config
from enye.detailed_error import DetailedError
from enye.settings import Settings

__enye_data_directory__ = '../data/'

App = Gio.Application.get_default


@contextmanager
def user_action(text_buffer):
    text_buffer.begin_user_action()
    yield text_buffer
    text_buffer.end_user_action()


def get_media_path(path):
    """Return the full path of a given path under the media dir
       (doesn't start with file:///)
    """
    media_path = "{}{}".format(config.PKGDATA_DIR, path)
    if not os.path.exists(media_path):
        media_path = None
    return media_path


class NullHandler(logging.Handler):
    def emit(self, _record):
        pass


def set_up_logging(level):
    # add a handler to prevent basicConfig
    root = logging.getLogger()
    null_handler = NullHandler()
    root.addHandler(null_handler)

    formatter = logging.Formatter(
        "%(levelname)s:%(name)s: %(funcName)s() '%(message)s'")

    logger = logging.getLogger('enye')
    logger_sh = logging.StreamHandler()
    logger_sh.setFormatter(formatter)
    logger.addHandler(logger_sh)

    # Set the logging level to show debug messages.
    if level == 1:
        logger.setLevel(logging.DEBUG)
        logger.debug('logging enabled')


def show_error(parent, message):
    dialog = Adw.AlertDialog.new(_("Error"), message)
    dialog.add_response("close", _("Close"))
    dialog.set_close_response("close")
    dialog.present(parent)

def show_detailed_error(parent: Gtk.Window, description:None|str, message:str):
    dialog = DetailedError(description, message)
    dialog.present(parent)

def exist_executable(command):
    """return if a command can be executed in the SO

    Arguments:
        command {str} -- a command

    Returns:
        {bool} -- if the given command exists in the system
    """
    return shutil.which(command) is not None


def liststore_from_list(str_list: List[str]):
    """return a Gtk.ListStore object of Gtk.StringObjects
       constructed after a list of strings

        Arguments:
            str_list {List[str]} -- a list of strings

        Returns:
            {Gtk.ListStore} -- a ListStore of Gtk.StringObject
    """

    list_store = Gio.ListStore.new(Gtk.StringObject)

    for element in str_list:
        obj = Gtk.StringObject.new(element)
        list_store.append(obj)

    return list_store


def get_char_width(widget):
    return Pango.units_to_double(
        widget.get_pango_context().get_metrics().get_approximate_char_width())


def pandoc_convert(text, fr=None, to="html5", args=None, outputfile=None,
                   timeout=300, cancel=None):
    """Convert text with pandoc. Must be called from a worker thread
    (pandoc can take seconds on long documents)."""
    from enye import child_processes
    child_processes.assert_not_main_thread("pandoc_convert")
    if not fr:
        fr = Settings.new().get_value('input-format').get_string() or "markdown"
    args = list(args or [])
    if to == "html5":
        args.append("--wrap=none")
    return child_processes.pandoc(text, to, fr=fr, args=args,
                                  outputfile=outputfile, timeout=timeout,
                                  cancel=cancel)


_pandoc_version = None


def launch_uri(uri):
    """Open ``uri`` with the user's default application, asynchronously.

    The launched application must not inherit the environment variables
    Enye sets for itself at startup (see gpu_warmup), e.g. a browser opened
    from a link in the preview should see every GPU."""
    from enye import gpu_warmup
    context = None
    display = Gdk.Display.get_default()
    if display is not None:
        context = display.get_app_launch_context()
        child = gpu_warmup.child_environ()
        for name in os.environ:
            if name not in child:
                context.unsetenv(name)

    def done(_source, result):
        try:
            Gio.AppInfo.launch_default_for_uri_finish(result)
        except GLib.Error as error:
            logging.getLogger("enye").warning("could not open %s: %s", uri, error.message)

    Gio.AppInfo.launch_default_for_uri_async(uri, context, None, done)


def prefetch_pandoc_version():
    """Look up the pandoc version in a worker thread (for the About dialog's
    debug information), so it is never computed on the main thread."""
    from enye import child_processes

    def work():
        global _pandoc_version
        try:
            _rc, out, _err = child_processes.run(["pandoc", "--version"], timeout=30)
            _pandoc_version = out.decode("utf-8", "replace").splitlines()[0].split()[-1]
        except Exception:  # pylint: disable=broad-except
            _pandoc_version = "not found"

    if _pandoc_version is None:
        child_processes.start_worker(work, name="enye-pandoc-version")

def get_debug_info():
    flatpak = "yes" if os.path.isfile("/.flatpak-info") else "no"
    os_name = GLib.get_os_info("NAME")
    os_version = GLib.get_os_info("VERSION")
    gtk_theme = os.getenv("GTK_THEME")

    default_display = Gdk.Display.get_default()
    display = type(default_display).__name__.strip("Gdk").strip("Display")
    # Use the renderer of an existing window: creating a new surface and
    # renderer here could initialize (and wake) a GPU on the main thread.
    renderer = "unknown"
    window = App().get_active_window() if App() else None
    if window is not None and window.get_renderer() is not None:
        renderer = type(window.get_renderer()).__name__.strip("Renderer")

    info = ""
    info += f"{config.APP_NAME} {config.VERSION} (fork of Apostrophe)\n"
    info += "\n"
    info += f"Flatpak: {flatpak}\n"
    info += f"GTK: {Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}\n"
    info += f"GLib: {GLib.glib_version[0]}.{GLib.glib_version[1]}.{GLib.glib_version[2]}\n"
    info += f"Libadwaita: {Adw.get_major_version()}.{Adw.get_minor_version()}.{Adw.get_micro_version()}\n"
    info += f"Pandoc: {_pandoc_version or 'unknown'}\n"
    info += "\n"
    info += f"OS: {os_name} {os_version}\n"
    info += f"Display: {display}\n"
    info += f"Renderer: {renderer}\n"
    info += "\n"
    info += f"gtk-theme-name: {Gtk.Settings.get_default().props.gtk_theme_name}\n"
    info += f"GTK_THEME: {gtk_theme}\n"
    info += "\n"

    settings = Settings.new()
    schema = settings.props.settings_schema
    for key in schema.list_keys():
        info +=f"{key}: {settings.get_value(key)}\n"

    return info

# https://gitlab.gnome.org/GNOME/pygobject/-/issues/98
def bind_enum(self, key, widget, prop, flags):
    """
    Recreate g_settings_bind_with_mapping from scratch.
    This method was shamelessly stolen from Robert Park's
    gottengeography who shamelessly stolen it from John Stowers'
    gnome-tweak-tool on May 14, 2012.
    """
    self._ignore_key_changed = False

    def key_changed(settings, key):
        if self._ignore_key_changed:
            return
        self._ignore_prop_changed = True
        widget.set_property(prop, self.get_enum(key))
        self._ignore_prop_changed = False

    def prop_changed(widget, param):
        if self._ignore_prop_changed:
            return
        self._ignore_key_changed = True
        self.set_enum(key, widget.get_property(prop))
        self._ignore_key_changed = False

    if not (flags & (Gio.SettingsBindFlags.SET | Gio.SettingsBindFlags.GET)): # ie Gio.SettingsBindFlags.DEFAULT
       flags |= Gio.SettingsBindFlags.SET | Gio.SettingsBindFlags.GET

    if flags & Gio.SettingsBindFlags.GET:
        key_changed(self, key)
        if not (flags & Gio.SettingsBindFlags.GET_NO_CHANGES):
            self.connect('changed::' + key, key_changed)
    if flags & Gio.SettingsBindFlags.SET:
        widget.connect('notify::' + prop, prop_changed)
    if not (flags & Gio.SettingsBindFlags.NO_SENSITIVITY):
        self.bind_writable(key, widget, "sensitive", False)