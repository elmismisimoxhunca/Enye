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
# with this program.  If not, see &lt;http://www.gnu.org/licenses/&gt;.

import logging

# Before GDK creates any Vulkan instance: keep runtime-suspended GPUs from
# being woken on the main thread (a ~1.2 s freeze on hybrid laptops). See
# gpu_warmup.py; ENYE_GPU_STARTUP=off disables it.
from enye import gpu_warmup
gpu_warmup.prepare()

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('GtkSource', '5')
gi.require_version('Adw', '1')
from gettext import gettext as _

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, GtkSource

from enye import config, child_processes, gc_policy, watchdog
from enye.helpers import get_debug_info, set_up_logging, get_media_path
from enye.preferences_dialog import EnyePreferencesDialog
from enye.inhibitor import Inhibitor
from enye.main_window import MainWindow
from enye.recovery import RecoveryStore
from enye.settings import Settings
from enye.theme_switcher import Theme

LOGGER = logging.getLogger('enye')

def follow_desktop_recent_files_settings():
    """Apply GNOME's privacy settings for recent files to GTK.

    GTK normally gets them through XSettings, but without an XSettings
    manager (a bare X server, some other desktops) it falls back to keeping
    recent files for 30 days, and every file Enye opens would prune the
    user's ~/.local/share/recently-used.xbel to that age. Reading
    org.gnome.desktop.privacy directly keeps Enye from ever pruning or
    recording more than the user asked for."""
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup("org.gnome.desktop.privacy", True) if source else None
    gtk_settings = Gtk.Settings.get_default()
    if schema is None or gtk_settings is None:
        return None
    if not (schema.has_key("recent-files-max-age")
            and schema.has_key("remember-recent-files")):
        return None
    privacy = Gio.Settings.new_full(schema, None, None)

    def apply(*_args):
        # Only real changes: setting gtk-recent-files-enabled, even to the
        # value it already has, makes an existing GtkRecentManager rewrite
        # recently-used.xbel from its in-memory list, which can be older than
        # the file (entries another application just added would be lost).
        # max-age is not affected, but is treated the same way. Called first
        # from do_startup, before anything creates the RecentManager.
        age = privacy.get_int("recent-files-max-age")
        enabled = privacy.get_boolean("remember-recent-files")
        if gtk_settings.props.gtk_recent_files_max_age != age:
            gtk_settings.props.gtk_recent_files_max_age = age
        if gtk_settings.props.gtk_recent_files_enabled != enabled:
            gtk_settings.props.gtk_recent_files_enabled = enabled

    apply()
    privacy.connect("changed::recent-files-max-age", apply)
    privacy.connect("changed::remember-recent-files", apply)
    return privacy  # keep a reference so the signals stay connected


# Longest wait for existence / file-ID lookups of files to open (GVFS).
OPEN_PROBE_TIMEOUT_S = 15


def probe_files(files, others, cancellable=None):
    """In a worker thread: for each file to open, whether it exists and its
    file ID; plus the file IDs of the files already open (``others``), keyed
    by URI. A file whose lookup fails for another reason than "not found"
    (including cancellation) counts as existing with an unknown ID."""
    child_processes.assert_not_main_thread("probe_files")

    def file_id(gfile):
        try:
            info = gfile.query_info(Gio.FILE_ATTRIBUTE_ID_FILE,
                                    Gio.FileQueryInfoFlags.NONE, cancellable)
            return True, info.get_attribute_as_string(Gio.FILE_ATTRIBUTE_ID_FILE)
        except GLib.Error as error:
            if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND):
                return False, None
            LOGGER.warning("Could not query file id of %s: %s",
                           gfile.get_uri(), error.message)
            return True, None

    probed = []
    for gfile in files:
        exists, fid = file_id(gfile)
        probed.append((gfile, exists, fid))
    ids = {}
    for gfile in others:
        uri = gfile.get_uri()
        if uri not in ids:
            ids[uri] = file_id(gfile)[1]
    return probed, ids

class Application(Adw.Application):

    def __init__(self, application_id, *args, **kwargs):
        super().__init__(*args, application_id=application_id,
                         flags=Gio.ApplicationFlags.HANDLES_OPEN,
                         **kwargs)

        self.add_main_option("new-window", b"w", GLib.OptionFlags.NONE,
                             GLib.OptionArg.NONE, "Open a new window", None)

        self.add_main_option("verbose", b"v", GLib.OptionFlags.NONE,
                             GLib.OptionArg.NONE, "Verbose output", None)

        self.set_resource_base_path("/app/enye/Enye")
        # gtk_settings = Gtk.Settings.get_default()

        self.settings = Settings.new()
        self.inhibitor = None
        self._application_id = application_id

    def do_startup(self):
        Adw.Application.do_startup(self)

        # Main-loop stall recorder (see watchdog.py); on by default.
        watchdog.start()

        # Garbage collection only on the main thread (see gc_policy.py).
        gc_policy.install()

        self._privacy_settings = follow_desktop_recent_files_settings()

        # Set css theme
        css_sepia_provider_file = Gio.File.new_for_uri(
            "resource:///app/enye/Enye/style-sepia.css")
        self.sepia_style_provider = Gtk.CssProvider()
        self.sepia_style_provider.load_from_file(css_sepia_provider_file)

        # Style manager
        style_manager = Adw.StyleManager.get_default()
        style_manager.connect("notify::dark", self._set_color_scheme)
        style_manager.connect("notify::high-contrast", self._set_color_scheme)

        # Editor styles
        scheme_manager = GtkSource.StyleSchemeManager.get_default()
        scheme_manager.prepend_search_path(get_media_path("/styles"))

        # Set icons
        Gtk.IconTheme.get_for_display(
            Gdk.Display.get_default()).add_resource_path(
            "/app/enye/Enye/icons"
        )


        color_scheme = self.settings.get_string("color-scheme")
        action = Gio.SimpleAction.new_stateful(
                 "color_scheme", GLib.VariantType.new("s"),
                 GLib.Variant.new_string(color_scheme))
        action.connect("activate", self._set_color_scheme)
        self.add_action(action)

        action = Gio.SimpleAction.new("new-window", None)
        action.connect("activate", self.on_new_window)
        self.add_action(action)

        action = Gio.SimpleAction.new("preferences", None)
        action.connect("activate", self.on_preferences)
        self.add_action(action)

        action = Gio.SimpleAction.new("about", None)
        action.connect("activate", self.on_about)
        self.add_action(action)

        action = Gio.SimpleAction.new("quit", None)
        action.connect("activate", self.on_quit)
        self.add_action(action)

        # Stats Menu

        stat_default = self.settings.get_string("stat-default")
        action = Gio.SimpleAction.new_stateful(
                 "stat_default", GLib.VariantType.new("s"),
                 GLib.Variant.new_string(stat_default))
        action.connect("activate", self.on_stat_default)
        self.add_action(action)

        # Shortcuts

        self.set_accels_for_action("win.focus_mode", ["<Ctl>d"])
        self.set_accels_for_action("win.hemingway_mode", ["<Ctl>t"])
        self.set_accels_for_action("win.preview", ["<Ctl>p"])
        self.set_accels_for_action("win.fullscreen", ["F11"])
        self.set_accels_for_action("win.find", ["<Ctl>f"])
        self.set_accels_for_action("win.find_replace", ["<Ctl>h"])
        self.set_accels_for_action("app.spellcheck", ["F7"])

        self.set_accels_for_action("app.new-window", ["<Ctl>n"])
        self.set_accels_for_action("app.preferences", ["<Ctl>comma"])
        self.set_accels_for_action("win.open", ["<Ctl>o"])
        self.set_accels_for_action("win.save", ["<Ctl>s"])
        self.set_accels_for_action("win.save_as", ["<Ctl><shift>s"])
        self.set_accels_for_action("app.quit", ["<Ctl>q"])
        self.set_accels_for_action("win.close", ["<Ctl>w"])

        # Inhibitor
        self.inhibitor = Inhibitor()
        self.restore_snapshots()

    def do_shutdown(self):
        # Nothing Enye started may outlive it: kill pandoc/latex children.
        child_processes.kill_all()
        watchdog.stop()
        Adw.Application.do_shutdown(self)

    def do_activate(self, *args, **kwargs):

        win = self.get_active_window()
        if not win:
            self.settings.connect("changed", self.on_settings_changed)
            win = MainWindow(self)

            group = Gtk.WindowGroup.new()
            group.add_window(win)

        self._set_color_scheme()

        win.present()

    def do_handle_local_options(self, options):
        if options.contains("new-window"):
            self.register()
            if self.get_is_remote():
                self.activate_action("new-window")
                return 0

        if options.contains("verbose") or config.PROFILE:
            set_up_logging(1)
        return -1

    def do_open(self, files, _n_files, _hint):
        """Open files from the command line, the file manager or D-Bus.

        Whether a file exists and its file ID (to detect a file that is
        already open under another path) are looked up in a worker thread:
        on GVFS or network mounts these calls are D-Bus or network round
        trips that could block the main thread for a long time. If they take
        longer than OPEN_PROBE_TIMEOUT_S they are cancelled and the files are
        opened anyway (loading reports any error)."""
        self.activate()
        files = [f for f in files if f is not None]
        if not files:
            return
        others = [w.current.gfile for w in self.get_main_windows()
                  if w.current.gfile is not None]
        cancellable = Gio.Cancellable()
        self.hold()
        state = {'done': False}

        def on_timeout():
            state['timeout_id'] = None
            cancellable.cancel()
            return GLib.SOURCE_REMOVE

        def finish(results):
            if state['done']:
                return GLib.SOURCE_REMOVE
            state['done'] = True
            if state.get('timeout_id'):
                GLib.source_remove(state['timeout_id'])
            try:
                self._open_probed(results)
            finally:
                self.release()
            return GLib.SOURCE_REMOVE

        state['timeout_id'] = GLib.timeout_add_seconds(
            OPEN_PROBE_TIMEOUT_S, on_timeout)

        def work():
            try:
                results = probe_files(files, others, cancellable)
            except Exception:  # pylint: disable=broad-except
                LOGGER.exception("probing files to open failed")
                results = [(f, True, None) for f in files], {}
            GLib.idle_add(finish, results, priority=GLib.PRIORITY_DEFAULT)

        child_processes.start_worker(work, name="enye-open")

    def _open_probed(self, results):
        """Second half of do_open, on the main thread."""
        probed, ids = results
        empty_windows = [w for w in self.get_main_windows()
                         if w.textview.buffer.get_char_count() == 0
                         and not w.did_change]
        opened = 0
        for file, exists, file_id in probed:
            if not exists:
                LOGGER.warning("%s doesn't exist", file.get_uri())
                continue
            already_open = None
            for window in self.get_main_windows():
                gfile = window.current.gfile
                if gfile is None:
                    continue
                window_file_id = ids.get(gfile.get_uri())
                if file_id is not None and file_id == window_file_id:
                    already_open = window
                elif file.get_uri() == gfile.get_uri():
                    already_open = window
                if already_open:
                    break
            if already_open:
                already_open.present()
                continue

            if opened < len(empty_windows):
                window = empty_windows[opened]
            else:
                window = MainWindow(self)
                group = Gtk.WindowGroup.new()
                group.add_window(window)
            opened += 1
            window.load_file(file)
            window.present()

    def restore_snapshots(self):
        """Offer recovery copies of documents that have no file to be opened
        with (never saved, or the file is gone). Copies of existing files
        are offered when the file is opened (MainWindow.load_file).

        Upstream Apostrophe kept snapshots in GLib.get_user_state_dir()/
        snapshots, a directory shared by every native app, and opened every
        file found there. Enye never reads or deletes anything in that
        directory; its recovery area is $XDG_DATA_HOME/enye/recovery (see
        recovery.py)."""
        try:
            entries = RecoveryStore().orphans()
        except OSError as error:
            LOGGER.warning("cannot list recovery copies: %s", error)
            return
        for entry in entries:
            try:
                text = RecoveryStore().load_text(entry)
            except (OSError, ValueError) as error:
                LOGGER.warning("cannot read %s: %s", entry.text_path, error)
                continue
            if not text:
                continue
            empty_windows = [window for window in self.get_main_windows()
                             if window.textview.get_text() == ""
                             and not window.did_change
                             and window.recovery_dialog is None]
            if empty_windows:
                window = empty_windows[0]
            else:
                window = MainWindow(self)
                group = Gtk.WindowGroup.new()
                group.add_window(window)
            window.present()
            window.offer_recovery(entry, text)

    def get_main_windows(self):
        return [window for window in self.get_windows() if isinstance(window, MainWindow)]

    def _set_color_scheme(self, *args, **kwargs):
        theme = Theme.get_current().name
        sepia = theme == "sepia"

        if not self.get_windows():
            return

        if sepia:
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), self.sepia_style_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_USER)
        else:
            Gtk.StyleContext.remove_provider_for_display(
                Gdk.Display.get_default(), self.sepia_style_provider
            )

        for window in self.get_main_windows():
            # refresh markup colors
            window.textview.markup.on_style_updated()

            # refresh sourceview styles
            scheme_manager = GtkSource.StyleSchemeManager.get_default()
            window.textview.buffer.set_style_scheme(scheme_manager.get_scheme(theme))

    def on_settings_changed(self, settings, key):
        # TODO: change this ffs
        if not self.get_windows():
            return
        match key:
            case "color-scheme":
                self._set_color_scheme()
                for window in self.get_main_windows():
                    window.reload_preview()
            case "input-format":
                for window in self.get_main_windows():
                    window.reload_preview()
            case "sync-scroll":
                for window in self.get_main_windows():
                    window.reload_preview(reshow=True)
            case "stat-default":
                for window in self.get_main_windows():
                    window.editor.update_default_stat()

    def on_new_window(self, _action, _value):
        window = MainWindow(self)
        self._set_color_scheme()
        window.present()
        group = Gtk.WindowGroup.new()
        group.add_window(window)

    def on_preferences(self, _action, _value):
        preferences_dialog = EnyePreferencesDialog()
        preferences_dialog.present(self.get_active_window())

    def on_about(self, _action, _param):
        builder = Gtk.Builder()
        builder.add_from_resource(
            "/app/enye/Enye/About.ui")
        about_dialog = builder.get_object("AboutDialog")

        about_dialog.set_debug_info(get_debug_info())

        # Enye has no public home yet. These are filled in at build time once
        # it does (config.WEBSITE / config.ISSUE_URL); until then no link is
        # shown rather than a broken one.
        website = getattr(config, "WEBSITE", "")
        if website and not website.startswith("@"):
            about_dialog.set_website(website)
        issue_url = getattr(config, "ISSUE_URL", "")
        if issue_url and not issue_url.startswith("@"):
            about_dialog.set_issue_url(issue_url)

        about_dialog.add_link(_("Apostrophe (upstream project)"),
                              "https://gitlab.gnome.org/World/apostrophe")
        about_dialog.add_credit_section(
            _("Apostrophe by"),
            ["Manuel Genovés https://gitlab.gnome.org/somas",
             _("The Apostrophe contributors")
             + " https://gitlab.gnome.org/World/apostrophe/-/graphs/main"])
        about_dialog.add_credit_section(
            _("UberWriter by"),
            ["Wolf Vollprecht"])
        about_dialog.add_acknowledgement_section(
            _("Based on"),
            ["Apostrophe https://gitlab.gnome.org/World/apostrophe",
             "UberWriter"])

        about_dialog.present(self.get_active_window())

    def on_quit(self, _action, _param):
        quit = True
        for window in self.get_windows():
            if window.do_close_request():
                quit = False
        if quit:
            self.quit()

    def on_stat_default(self, action, value):
        action.set_state(value)
        self.settings.set_string("stat-default", value.get_string())
