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

import logging
import os
from dataclasses import dataclass
from gettext import gettext as _

import chardet
import gi


gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from enye import config, helpers, recovery
from enye.connections import Connections
from enye.editor import Editor
from enye.export_dialog import AdvancedExportDialog, ExportDialog
from enye.headerbars import BaseHeaderbar
from enye.helpers import App, bind_enum
from enye.panels import EnyePanels
from enye.preview_handler import PreviewHandler
from enye.preview_security import PreviewSecurity
from enye.search_and_replace import EnyeSearchBar
from enye.settings import Settings
from enye.stats_handler import StatsHandler
from enye.dialogue_dialog import DialogueReviewDialog
from enye.text_view import EnyeTextView
from enye.text_view_format_inserter import FormatInserter
from enye.preview_security import PreviewSecurityHandler
from enye.pride import apply_seasonal_style
from enye.sized_bin import EnyeSizedBin

LOGGER = logging.getLogger('enye')


@Gtk.Template(resource_path='/app/enye/Enye/ui/Window.ui')
class MainWindow(Adw.ApplicationWindow):

    __gtype_name__ = "EnyeWindow"


    editor = Gtk.Template.Child()
    save_progressbar = Gtk.Template.Child()
    headerbar_revealer = Gtk.Template.Child()
    headerbar = Gtk.Template.Child()
    headerbar_narrow = Gtk.Template.Child()
    searchbar = Gtk.Template.Child()
    panels = Gtk.Template.Child()
    preview_stack = Gtk.Template.Child()
    security_warning = Gtk.Template.Child()
    discard_infobar = Gtk.Template.Child()
    preview_spinner = Gtk.Template.Child()
    webview_snapshot = Gtk.Template.Child()

    headerbars_breakpointbin = Gtk.Template.Child()
    headerbars_breakpoint = Gtk.Template.Child()

    subtitle = GObject.Property(type=str)
    is_fullscreen = GObject.Property(type=bool, default=False)

    preview = GObject.Property(type=bool, default=False)
    preview_layout = GObject.Property(type=int, default=1)

    did_change = GObject.Property(type=bool, default=False)
    current = GObject.Property(type=GObject.Object, default=None)
    snapshot = GObject.Property(type=Gio.File, default=None)
    snapshot_restored = GObject.Property(type=bool, default=False)
    topbars_height = GObject.Property(type=int, default=0)

    close_anyway = False
    _closed = False
    file_monitor = None
    recovery_dialog = None
    dialogue_dialog = None

    def __init__(self, app):
        """Set up the main window"""

        super().__init__(application=Gio.Application.get_default(),
                         title=config.APP_NAME)

        os.chdir("/")

        # For the About dialog's debug information (computed off-thread).
        helpers.prefetch_pandoc_version()

        # Handlers on other objects, disconnected on close (see
        # connections.py).
        self._connections = Connections()

        # Preferences
        self.settings = Settings.new()

        # Connect signals that we can't connect on the UI file
        self.connect("notify::is-fullscreen", self._on_fullscreen)

        # Create new, empty file
        # TODO: load last opened file?
        self.current = File()

        # Setup text editor
        self.textview = self.editor.textview
        self.text_changed_handler_id = None

        # Read on every keystroke: keep the setting in an attribute.
        self._autohide_headerbar = self.settings.get_boolean("autohide-headerbar")

        def on_autohide_changed(settings, key):
            self._autohide_headerbar = settings.get_boolean(key)
        self._connections.connect(self.settings, "changed::autohide-headerbar", on_autohide_changed)

        # Recovery copies (see recovery.py). Writes happen on a worker
        # thread; this window never waits for them.
        self.recovery = recovery.RecoveryManager(
            self.textview.get_text,
            recovery.RecoveryStore(
                snapshot_keep=max(1, self.settings.get_int("snapshot-keep"))),
            interval=self.settings.get_int("autosave-period"),
            snapshot_interval=self.settings.get_int("snapshot-period"),
            post=recovery.glib_post,
            timer=recovery.glib_timer,
            cancel_timer=recovery.glib_cancel,
            on_error=self._on_recovery_error)
        self._recovery_error_shown = False
        self._saving = False
        self._save_waiters = None

        # save metadata for spellchecking language
        self._connections.connect(self.textview.spelling_checker, "notify::language",
                                  self._on_spellchecking_language_changed)

        # Setup save progressbar an its animator
        def hide_progressbar(animation, *args):
            self.save_progressbar.hide()

        fade_target = Adw.PropertyAnimationTarget.new(self.save_progressbar, "opacity")
        self.progressbar_fade_out = Adw.TimedAnimation.new(self.save_progressbar, 1, 0, 500, fade_target)
        self.progressbar_fade_out.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        self._connections.connect(self.progressbar_fade_out, "done", hide_progressbar)

        def on_progressbar_value(animation, *args):
            if animation.get_value() > 0.3 and self.did_change:
                animation.pause()
            
        def fade_out_progressbar(animation, *args):
            self.progressbar_fade_out.play()

        fraction_target = Adw.PropertyAnimationTarget.new(self.save_progressbar, "fraction")
        self.progressbar_animation = Adw.TimedAnimation.new(self.save_progressbar, 0, 1, 300, fraction_target)
        self._connections.connect(self.progressbar_animation, "notify::value", on_progressbar_value)
        self._connections.connect(self.progressbar_animation, "done", fade_out_progressbar)

        # Setup pride progressbar
        apply_seasonal_style(self.save_progressbar)

        # Setup preview
        self.preview_handler = PreviewHandler(self, self.textview, self.panels)

        # not really necessary but we'll keep a preview_layout property on the window
        # and bind it both to the switcher and the renderer
        self.bind_property("preview_layout", self.headerbar.preview_layout_switcher, 
                           "preview_layout", GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)

        self.bind_property("preview_layout", self.panels, 
                           "layout", GObject.BindingFlags.SYNC_CREATE)

        self._connections.connect(self.panels, "close-panel-window", self.on_preview_window_close)

        # preview security handler
        self.preview_security_handler = PreviewSecurityHandler(self)

        # Headerbars breakpoint bin minimum size
        self.headerbars_breakpointbin.set_size_request(
            self.headerbar_narrow.measure(Gtk.Orientation.HORIZONTAL, -1).minimum,
            self.headerbar_narrow.measure(Gtk.Orientation.VERTICAL, -1).minimum
            )

        # Search and replace initialization
        self.searchbar.attach(self.textview)

        # Hemingway Toast
        self.hemingway_toast = Adw.Toast.new(_("Text can't be deleted while on Hemingway mode"))
        self.hemingway_toast.set_timeout(3)
        self.hemingway_toast.set_action_name("win.show_hemingway_help")
        self.hemingway_toast.set_button_label(_("Tell me more"))

        # Actions
        action = Gio.PropertyAction.new("find", self.searchbar, "search-mode-enabled")
        self.add_action(action)

        action = Gio.PropertyAction.new("find_replace", self.searchbar, "replace-mode-enabled")
        self.add_action(action)

        action = Gio.PropertyAction.new("focus_mode", self.textview, "focus-mode")
        self.add_action(action)

        action = Gio.PropertyAction.new("hemingway_mode", self.textview.buffer, "hemingway-mode")
        self.add_action(action)
        self._connections.connect(self.textview, "notify::hemingway-mode", self.show_hemingway_toast)

        action = Gio.SimpleAction.new("convert_dialogue", None)
        action.connect("activate", self.convert_dialogue)
        self.add_action(action)

        action = Gio.SimpleAction.new("show_hemingway_toast", None)
        action.connect("activate", self.show_hemingway_toast)
        self.add_action(action)

        action = Gio.SimpleAction.new("show_hemingway_help", None)
        action.connect("activate", self.show_hemingway_help)
        self.add_action(action)

        action = Gio.PropertyAction.new("fullscreen", self, "is-fullscreen")
        self.add_action(action)

        action = Gio.PropertyAction.new("preview", self, "preview")
        self.add_action(action)
        self.connect("notify::preview", self.toggle_preview)

        # currently unused, we rather open a new window
        action = Gio.SimpleAction.new("new", None)
        action.connect("activate", self.new_document)
        self.add_action(action)

        action = Gio.SimpleAction.new("open", None)
        action.connect("activate", self.open_document)
        self.add_action(action)

        action = Gio.SimpleAction.new("open_file", GLib.VariantType("s"))
        action.connect("activate", self.open_from_gvariant)
        self.add_action(action)

        action = Gio.SimpleAction.new("save", None)
        action.connect("activate", self.save_document)
        self.add_action(action)

        action = Gio.SimpleAction.new("save_as", None)
        action.connect("activate", self.save_document_as)
        self.add_action(action)

        action = Gio.SimpleAction.new("export", GLib.VariantType("s"))
        action.connect("activate", self.open_export)
        self.add_action(action)

        action = Gio.SimpleAction.new("advanced_export", None)
        action.connect("activate", self.open_advanced_export)
        self.add_action(action)

        action = Gio.SimpleAction.new("copy_html", None)
        action.connect("activate", self.copy_html_to_clipboard)
        self.add_action(action)

        action = Gio.SimpleAction.new("close", None)
        action.connect("activate", self.do_close_request)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-bold")
        action.connect_after("activate", FormatInserter().insert_bold, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-italic")
        action.connect_after("activate", FormatInserter().insert_italic, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-strikethrough",)
        action.connect_after("activate", FormatInserter().insert_strikethrough, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-header", GLib.VariantType("i"))
        action.connect_after("activate", FormatInserter().insert_header, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-hrule")
        action.connect_after("activate", FormatInserter().insert_horizontal_rule, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-listitem")
        action.connect_after("activate", FormatInserter().insert_list_item, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-checklist-listitem")
        action.connect_after("activate", FormatInserter().insert_checklist_item, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-ordered-listitem")
        action.connect_after("activate", FormatInserter().insert_ordered_list_item, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-blockquote")
        action.connect_after("activate", FormatInserter().insert_blockquote, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-codeblock")
        action.connect_after("activate", FormatInserter().insert_codeblock, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-link")
        action.connect_after("activate", FormatInserter().insert_link, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-image")
        action.connect_after("activate", FormatInserter().insert_image, self.textview)
        self.add_action(action)

        action = Gio.SimpleAction.new("insert-table", GLib.VariantType("ai"))
        action.connect_after("activate", FormatInserter().insert_table, self.textview)
        self.add_action(action)

        # update textview's top margin on topbar size changes
        self.connect("notify::topbars-height", self.update_textview_margin)

        # Bind gsettings
        self.settings.bind("window-width", self, "default-width",
            Gio.SettingsBindFlags.DEFAULT|Gio.SettingsBindFlags.GET_NO_CHANGES)
        self.settings.bind("window-height", self, "default-height",
            Gio.SettingsBindFlags.DEFAULT|Gio.SettingsBindFlags.GET_NO_CHANGES)
        self.settings.bind("is-maximized", self, "maximized",
            Gio.SettingsBindFlags.DEFAULT|Gio.SettingsBindFlags.GET_NO_CHANGES)
        self.settings.bind("is-fullscreen", self, "fullscreened",
            Gio.SettingsBindFlags.DEFAULT|Gio.SettingsBindFlags.GET_NO_CHANGES)
        bind_enum(self.settings, "preview-mode", self, "preview-layout",
            Gio.SettingsBindFlags.DEFAULT|Gio.SettingsBindFlags.GET_NO_CHANGES)
        self.settings.bind("preview-active", self, "preview",
            Gio.SettingsBindFlags.DEFAULT|Gio.SettingsBindFlags.GET_NO_CHANGES)

        self.new_document()

        if config.PROFILE:
            self.add_css_class('devel')

    def update_textview_margin(self, *args, **kwargs):
        self.textview.update_vertical_margin(self.topbars_height)
        self.textview.queue_resize()

    def on_text_changed(self, *_args):
        """called when the text changes, sets the self.did_change to true and
           updates the title and the counters to reflect that
        """

        if self.did_change is False:
            self.did_change = True

        # Recovery copy in autosave-period seconds (never the real file)
        self.recovery.notify_changed()

        if self.snapshot_restored is True:
            self.snapshot_restored = False

        self.update_headerbar_title(True, True)
        if self._autohide_headerbar:
            self.hide_headerbar_bottombar()

    def _on_fullscreen(self, *args, **kwargs):
        """Puts the application in fullscreen mode and show/hides
        the poller for motion in the top border
        """
        if self.is_fullscreen == True:
            self.fullscreen()
            self.hide_headerbar_bottombar()
        else:
            self.unfullscreen()
            self.reveal_headerbar_bottombar()

        self.textview.grab_focus()

    def on_preview_window_close(self, *args, **kwargs):
        self.preview = False

    def toggle_preview(self, *args, **kwargs):
        """Toggle the preview mode
        """

        if self.preview:
            self.textview.grab_focus()
            self.preview_handler.show()
        else:
            self.preview_handler.hide()
            self.textview.grab_focus()

    @Gtk.Template.Callback()
    def load_restricted_preview(self, *args):
        self.current.security_level = PreviewSecurity.RESTRICTED

    @Gtk.Template.Callback()
    def load_preview(self, *args):
        self.current.security_level = PreviewSecurity.UNRESTRICTED

    def save_document(self, _action=None, _value=None, callback=None):
        """Try to save buffer in the current gfile.
        If the file doesn't exist calls save_document_as

        Local files are written atomically on a worker thread (temporary
        file in the same directory, fsync, rename, fsync of the directory;
        see recovery.atomic_write_bytes). Remote (GVFS) files use GIO's
        replace_contents, as upstream does. If saving fails the file on
        disk is untouched, the document stays marked as unsaved and an
        error is shown.
        """

        self.reveal_headerbar_bottombar()
        if not self.current.gfile:
            # if there's no GFile we ask for one:
            self.save_document_as(callback=callback)
            return

        if self._saving:
            # A save is running: save again when it ends, with the newest
            # text, and run every waiting callback after that.
            if self._save_waiters is None:
                self._save_waiters = []
            if callback is not None:
                self._save_waiters.append(callback)
            return

        LOGGER.info("saving")

        # cancel any file monitor that is active
        if self.file_monitor:
            self.file_monitor.cancel()
        self.discard_infobar.set_revealed(False)

        text = self.textview.get_text()
        serial = self.recovery.serial
        gfile = self.current.gfile
        path = gfile.get_path()

        self._saving = True
        self.save_progressbar.set_opacity(1)
        self.save_progressbar.set_visible(True)
        self.progressbar_animation.play()

        if path is None:
            encoded_text, encoding = recovery.encode_text(
                text, self.current.encoding, self.current.eol)
            gfile.replace_contents_bytes_async(
                GLib.Bytes.new(encoded_text),
                etag=None,
                make_backup=False,
                flags=Gio.FileCreateFlags.NONE,
                cancellable=None,
                callback=self._replace_contents_cb,
                user_data=(callback, serial, encoding))
        else:
            future = recovery.SAVE_EXECUTOR.submit(
                recovery.save_text_atomically, path, text,
                self.current.encoding, self.current.eol)
            future.add_done_callback(
                lambda fut: recovery.glib_post(self._on_atomic_save_done, fut,
                                               gfile, callback, serial))

    def _on_atomic_save_done(self, future, gfile, callback, serial):
        error = future.exception()
        if error is None:
            _written, encoding = future.result()
            self._on_save_finished(gfile, None, callback, serial, encoding)
        else:
            self._on_save_finished(gfile, str(error), callback, serial, None)
        return False

    def save_document_as(self, _widget=None, _data=None, callback=None):
        """provide to the user a filechooser and save the document
           where they want. Call set_headbar_title after that
        """

        def on_response(dialog, response):
            if response == Gtk.ResponseType.ACCEPT:

                file = dialog.get_file()

                # Local files are created by the atomic save itself, so a
                # failed save never leaves an empty file behind. Remote
                # files keep upstream's behaviour.
                if file.get_path() is None and not file.query_exists():
                    try:
                        file.create(Gio.FileCreateFlags.NONE)
                    except GLib.GError as error:
                        helpers.show_error(self, str(error.message))
                        LOGGER.warning(str(error.message))
                        return

                self.current.gfile = file

                self.update_headerbar_title(False, True)
                dialog.destroy()
                self.save_document(callback=callback)

        filefilter = Gtk.FileFilter.new()
        filefilter.add_mime_type('text/markdown')
        filefilter.add_mime_type('text/x-markdown')
        filefilter.add_mime_type('text/plain')
        filefilter.set_name('Markdown (.md)')
        self.filechooser = Gtk.FileChooserNative.new(
            _("Save your File"),
            self,
            Gtk.FileChooserAction.SAVE,
            _("Save"),
            _("Cancel")
        )
        self.filechooser.add_filter(filefilter)
        self.filechooser.set_modal(True)
        self.filechooser.set_transient_for(self)

        # / is the base path when the current file has not been saved
        if self.current.base_path != "/":
            self.filechooser.set_current_folder(Gio.File.new_for_path(self.current.base_path))

        title = self.current.title
        if not title.endswith(".md"):
            title += ".md"
        self.filechooser.set_current_name(title)

        self.filechooser.connect("response", on_response)

        self.filechooser.show()

    def _replace_contents_cb(self, gfile, result, user_data):
        callback, serial, encoding = user_data
        try:
            success, _etag = gfile.replace_contents_finish(result)
        except GLib.GError as error:
            self._on_save_finished(gfile, str(error.message), callback,
                                   serial, None)
            return False
        if not success:
            self._on_save_finished(gfile, _("Unknown error"), callback,
                                   serial, None)
            return False
        self._on_save_finished(gfile, None, callback, serial, encoding)
        return True

    def _on_save_finished(self, gfile, error, callback, serial, encoding):
        """Back on the main thread after a save attempt."""
        self._saving = False
        waiters, self._save_waiters = self._save_waiters, None

        if error is not None:
            LOGGER.warning("save failed: %s", error)
            self.did_change = True
            self.progressbar_fade_out.play()
            self._set_file_monitor()
            helpers.show_error(
                self,
                _("“{name}” could not be saved. The file on disk was not "
                  "changed, and your text is still here and in Enye’s "
                  "recovery copy.\n\n{error}").format(
                      name=self.current.title, error=error))
            return False

        if self.progressbar_animation.get_state() == Adw.AnimationState.PAUSED:
            self.progressbar_animation.resume()

        if encoding:
            self.current.encoding = encoding
        if self.snapshot_restored:
            self.snapshot_restored = False

        path = gfile.get_path()
        self.recovery.mark_saved(serial, path)

        still_changed = serial != self.recovery.serial
        self.did_change = still_changed
        self.update_headerbar_title(still_changed, True)

        # We add a delay to the call to avoid race conditions
        # see #456
        GLib.timeout_add(500, self._set_file_monitor, None, 0)
        recents_manager = Gtk.RecentManager.get_default()
        recents_manager.add_item(gfile.get_uri())

        if waiters is not None:
            # Someone asked to save while this save was running.
            if callback is not None:
                waiters.insert(0, callback)
            self.save_document(callback=self._chain_callbacks(waiters))
        elif callback is not None:
            if still_changed:
                # Text changed while saving: ask again rather than drop it.
                self.check_change(callback)
            else:
                callback(self)
        return True

    @staticmethod
    def _chain_callbacks(callbacks):
        if not callbacks:
            return None

        def run_all(window):
            for func in callbacks:
                func(window)
        return run_all

    def copy_html_to_clipboard(self, _widget=None, _date=None):
        """Copies only html without headers etc. to Clipboard
        """

        # pandoc runs in a worker thread; the clipboard is set back on the
        # main thread when it finishes.
        from enye import child_processes
        text = self.textview.get_text()
        fr = self.settings.get_value('input-format').get_string() or "markdown"
        clipboard = self.get_clipboard()

        def work():
            try:
                output = helpers.pandoc_convert(text, fr=fr)
            except Exception as error:  # pylint: disable=broad-except
                LOGGER.warning("copy as HTML failed: %s", error)
                GLib.idle_add(lambda: helpers.show_error(self, str(error)) and False)
                return
            GLib.idle_add(lambda: clipboard.set(output) and False)

        child_processes.start_worker(work, name="enye-copy-html")

    def open_document(self, _action, _value):
        """open the desired file
        """
        self.headerbar.open_menu.popdown()

        def on_response(dialog, response):
            if response == Gtk.ResponseType.ACCEPT:
                self.get_application().open([dialog.get_file()], "")

        markdown_filter = Gtk.FileFilter.new()
        markdown_filter.add_mime_type('text/markdown')
        markdown_filter.add_mime_type('text/x-markdown')
        markdown_filter.add_suffix('md')
        markdown_filter.set_name(_('Markdown Files'))

        plaintext_filter = Gtk.FileFilter.new()
        plaintext_filter.add_mime_type('text/plain')
        plaintext_filter.set_name(_('Plain Text Files'))

        self.filechooser = Gtk.FileChooserNative.new(
            _("Open a .md file"),
            self,
            Gtk.FileChooserAction.OPEN,
            _("Open"),
            _("Cancel")
        )

        self.filechooser.set_modal(True)
        self.filechooser.set_transient_for(self)

        self.filechooser.add_filter(markdown_filter)
        self.filechooser.add_filter(plaintext_filter)

        self.filechooser.connect("response", on_response)
        self.filechooser.show()

    def open_from_gvariant(self, _action, gvariant):
        self.headerbar.open_menu.popdown()
        self.get_application().open([Gio.File.new_for_uri(gvariant.get_string())], "")

    def load_file(self, file=None):
        """Open File from command line or open / open recent etc."""
        LOGGER.info("trying to open %s", file.get_uri())

        self.current.gfile = file
        self.preview_security_handler.set_file_security_level()
        # From now on recovery copies of this window are keyed by the path
        # (or stay untitled for remote files without a local path).
        self.recovery.reset(file.get_path())

        if self.text_changed_handler_id:
            self.textview.get_buffer().disconnect(self.text_changed_handler_id)

        # The per-file spelling language is read asynchronously: on remote
        # (GVFS) files query_info is a D-Bus round trip that can hang.
        def on_language_info(source, result):
            try:
                info = source.query_info_finish(result)
            except GLib.Error:
                return
            if self.current.gfile is not source:
                return  # another file was opened meanwhile
            language = info.get_attribute_string("metadata::spelling-language")
            if language:
                self.textview.spelling_checker.set_language(language)

        file.query_info_async("metadata::spelling-language",
                              Gio.FileQueryInfoFlags.NONE,
                              GLib.PRIORITY_DEFAULT, None, on_language_info)

        self.current.gfile.load_contents_async(None,
                                               self._load_contents_cb, None)
        self._set_file_monitor()

    @Gtk.Template.Callback()
    def reload_file(self, *args):
        self.discard_infobar.set_revealed(False)
        if self.did_change:
            # The unsaved text is about to be replaced by the file on disk:
            # keep it in the recovery history first.
            self.recovery.keep_snapshot_now()
        self.load_file(self.current.gfile)

    def _set_file_monitor(self, *args, **kwargs):
        if self.current.gfile:
            self.file_monitor = self.current.gfile.monitor_file(Gio.FileMonitorFlags.NONE, None)
            self._connections.connect(self.file_monitor, "changed", self._on_file_changed)

    @Gtk.Template.Callback()
    def dismiss_discard_infobar(self, dialog, response):
        if response == Gtk.ResponseType.CLOSE:
            self.discard_infobar.set_revealed(False)

    def _on_file_changed(self, file, other_file, event, *args):
        self.discard_infobar.set_revealed(True)

    def _on_spellchecking_language_changed(self, *args, **kwargs):
        if language:= self.textview.spelling_checker.get_language():
            if self.current.gfile:
                self.current.gfile.set_attribute_string("metadata::spelling-language", language, Gio.FileQueryInfoFlags.NONE)

    def _load_contents_cb(self, gfile, result, _user_data=None):
        try:
            _success, contents, _etag = gfile.load_contents_finish(result)
        except GLib.GError as error:
            helpers.show_error(self, str(error.message))
            LOGGER.warning(str(error.message))
            self.new_document()
            return

        try:
            try:
                self.current.encoding = 'UTF-8'
                decoded = contents.decode(self.current.encoding)
            except UnicodeDecodeError as error:
                self.current.encoding = chardet.detect(contents)['encoding']
                if not self.current.encoding:
                    raise error
                decoded = contents.decode(self.current.encoding)
        except UnicodeDecodeError as error:
            helpers.show_error(
                self,
                _("Failed to detect encoding for file:\n"
                "{file}\n\nThe error was:\n{err_msg}")
                .format(file=gfile.get_path(),
                        err_msg=str(error).encode().decode("unicode-escape")))
            LOGGER.warning(str(error))
            self.new_document()
            return
        else:
            self.current.eol = recovery.detect_eol(decoded)
            self.textview.set_text(decoded)

            self.preview_security_handler.assert_security_risk(decoded)
            start_iter = self.textview.get_buffer().get_start_iter()
            GLib.idle_add(
                lambda: self.textview.get_buffer().place_cursor(start_iter))

            # reconnect the text changed handler
            self.text_changed_handler_id = self._connections.connect(
                self.textview.get_buffer(), 'changed', self.on_text_changed)

            # add file to recents manager once it's fully loaded,
            # unless it is an internal resource
            if self.current.gfile and not self.current.gfile.get_uri().startswith("resource:"):
                recents_manager = Gtk.RecentManager.get_default()
                recents_manager.add_item(self.current.gfile.get_uri())

            self.update_headerbar_title()

            # Loading the file is not an edit
            self.did_change = False
            self.recovery.reset(gfile.get_path())
            self.update_headerbar_title()

            # Is there a newer recovery copy of this file? (crash, kill...)
            self.check_recovery_for_file(gfile, decoded)

    # Recovery ------------------------------------------------------------

    def _on_recovery_error(self, message):
        if self._recovery_error_shown:
            return
        self._recovery_error_shown = True
        toast = Adw.Toast.new(
            _("Recovery copy could not be written: {error}").format(
                error=message))
        toast.set_timeout(0)
        self.editor.toast_overlay.add_toast(toast)

    def check_recovery_for_file(self, gfile, file_text):
        """Called after a file is loaded. Offers a newer, different recovery
        copy; never restores on its own. Returns the decision taken."""
        path = gfile.get_path() if gfile else None
        if path is None:
            return None
        store = self.recovery.store
        entry = store.entry_for_path(path)
        if entry is None:
            return None
        try:
            recovered_text = store.load_text(entry)
        except (OSError, ValueError) as error:
            LOGGER.warning("cannot read recovery copy for %s: %s", path, error)
            helpers.show_error(
                self, _("The recovery copy could not be read") +
                "\n\n" + entry.text_path + "\n" + str(error))
            return "error"
        try:
            file_mtime = os.stat(path).st_mtime
        except OSError:
            file_mtime = None

        decision = recovery.restore_decision(entry, recovered_text,
                                             file_text, file_mtime)
        LOGGER.info("recovery copy %s: %s", entry.doc_id, decision)
        if decision == "discard":
            self.recovery.submit(store.discard, entry.doc_id)
        elif decision == "archive":
            self.recovery.submit(store.archive, entry.doc_id)
        else:
            self.offer_recovery(entry, recovered_text, file_text)
        return decision

    def offer_recovery(self, entry, recovered_text, file_text=None):
        """Ask what to do with a recovery copy. ``file_text`` is None for
        documents that were never saved (or whose file is gone)."""
        is_file = file_text is not None
        if is_file:
            name = self.current.title
        elif entry.original_path:
            name = os.path.basename(entry.original_path)
        else:
            name = _("New File")
        moment = GLib.DateTime.new_from_unix_local(int(entry.saved_at))
        when = moment.format("%x %X") if moment else "?"

        dialog = Adw.AlertDialog.new(
            _("Recover unsaved changes?"),
            _("Enye closed before “%s” was saved. A recovery copy from %s "
              "is available.") % (name, when))
        dialog.add_response("discard", _("_Discard"))
        dialog.add_response("later", _("Keep for _Later"))
        if is_file:
            dialog.add_response("both", _("Open _Both"))
        dialog.add_response("restore", _("_Recover"))
        dialog.set_response_appearance("discard",
                                       Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("restore",
                                       Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("restore")
        # Escape keeps the copy where it is: it will be offered again.
        dialog.set_close_response("later")

        dialog.set_extra_child(
            self._build_recovery_preview(recovered_text, file_text))

        answered = []

        def on_response(_dialog, response):
            LOGGER.debug("recovery dialog response %s", response)
            if answered:
                return
            answered.append(response)
            self._on_recovery_response(response, entry, recovered_text)

        dialog.connect("response", on_response)
        self.recovery_dialog = dialog
        dialog.present(self)
        return dialog

    def _build_recovery_preview(self, recovered_text, file_text):
        """An expander with the differences (or the start of the text for
        untitled documents). The diff is computed on a worker thread when
        the expander is opened, so a huge document never freezes the UI."""
        expander = Gtk.Expander.new(
            _("Show Differences") if file_text is not None
            else _("Show Text"))
        view = Gtk.TextView(editable=False, monospace=True,
                            wrap_mode=Gtk.WrapMode.WORD_CHAR)
        scrolled = Gtk.ScrolledWindow(min_content_height=240,
                                      max_content_height=400,
                                      propagate_natural_height=True,
                                      child=view)
        expander.set_child(scrolled)
        state = {"started": False}

        def fill(text):
            view.get_buffer().set_text(text)
            return False

        def compute():
            if file_text is None:
                text = recovered_text[:20000]
            else:
                import difflib
                text = "".join(difflib.unified_diff(
                    file_text.splitlines(True),
                    recovered_text.splitlines(True),
                    "file", "recovery", n=2))
                if len(text) > 200000:
                    text = text[:200000] + "\n…"
            recovery.glib_post(fill, text)

        def on_expanded(*_args):
            if expander.get_expanded() and not state["started"]:
                state["started"] = True
                recovery.SAVE_EXECUTOR.submit(compute)

        expander.connect("notify::expanded", on_expanded)
        return expander

    def _on_recovery_response(self, response, entry, recovered_text):
        store = self.recovery.store
        self.recovery_dialog = None
        LOGGER.info("recovery response: %s", response)
        match response:
            case "restore":
                self.restore_recovered_text(entry, recovered_text)
            case "both":
                window = MainWindow(self.get_application())
                group = Gtk.WindowGroup.new()
                group.add_window(window)
                window.load_recovered_text(recovered_text)
                window.present()
                self.recovery.submit(store.archive, entry.doc_id)
            case "discard":
                # Kept in the snapshot history, not deleted.
                self.recovery.submit(store.archive, entry.doc_id)
            case _:
                # "later": leave the copy untouched; offered again next time.
                if entry.doc_id == self.recovery.doc_id:
                    # Move it out of this window's slot, so new recovery
                    # copies or a save do not replace or remove it.
                    self.recovery.submit(store.hold, entry.doc_id)

    def restore_recovered_text(self, entry, text):
        """Put the recovered text in the buffer as an unsaved change. It is
        a single undoable step, so Ctrl+Z goes back to the file's text."""
        buffer = self.textview.get_buffer()
        with helpers.user_action(buffer):
            buffer.delete(buffer.get_start_iter(), buffer.get_end_iter())
            buffer.insert(buffer.get_start_iter(), text)
        if self.current.gfile is None:
            # Untitled: keep using the same recovery slot.
            self.recovery.reset(None, doc_id=entry.doc_id)
        self.recovery.notify_changed()
        if entry.doc_id == self.recovery.doc_id:
            self.recovery.mark_recovered_current()
        else:
            # A copy kept for later: it lives on in the history, and this
            # window protects the text from now on under its own slot.
            self.recovery.submit(self.recovery.store.archive, entry.doc_id)
            self.recovery.flush()
        self.did_change = True
        self.update_headerbar_title(True, self.current.gfile is not None)
        self.snapshot_restored = True
        self.reveal_headerbar_bottombar()
        buffer.place_cursor(buffer.get_start_iter())

    def load_recovered_text(self, text):
        """Show recovered text as a new, unsaved, untitled document."""
        self.recovery.reset(None)
        self.textview.get_buffer().set_text(text)
        self.did_change = True
        self.update_headerbar_title(True, False)
        self.recovery.flush()

    def check_change(self,
                     callback = None):
        """Show dialog to prevent loss of unsaved changes
        """

        if self.did_change:
            dialog = Adw.AlertDialog.new(_("Save Changes?"),
                                         _("“%s” contains unsaved changes. " +
                                           "If you don’t save, " +
                                           "all your changes will be " +
                                           "permanently lost.") % self.current.title
                                         )
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("close", _("Discard"))
            dialog.add_response("save", _("Save"))
            dialog.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response("save")
            dialog.set_close_response("cancel")

            def on_response(message_dialog, response):
                match response:
                    case "cancel":
                        return
                    case "close":
                        callback(self)
                    case "save":
                        # If the saving fails, retry
                        self.save_document(callback=callback)

            dialog.connect("response", on_response)

            dialog.present(self)
        else:
            if callback is not None:
                callback(self)

    def new_document(self, *args, **kwargs):
        """create new document in the same window
        """
        def callback(self):
            if self.did_change:
                # The user chose to discard: keep the text in the recovery
                # history anyway (see recovery.RecoveryStore.archive).
                self.recovery.archive_current()
            if self.text_changed_handler_id:
                self.textview.get_buffer().disconnect(self.text_changed_handler_id)
            self.textview.clear()
            self.text_changed_handler_id = self._connections.connect(
                self.textview.get_buffer(), 'changed', self.on_text_changed)

            self.did_change = False
            self.snapshot_restored = False
            self.current.gfile = None
            self.current.eol = "\n"
            self.current.encoding = "UTF-8"
            self.recovery.reset(None)
            self.preview_security_handler.set_file_security_level(PreviewSecurity.UNRESTRICTED)
            self.update_headerbar_title(False, False)

        self.check_change(callback)

    def reload_preview(self, reshow=False):
        self.preview_handler.reload(reshow=reshow)

    def open_export(self, _action, value):
        """open the export dialog
        """
        text = bytes(self.textview.get_text(), "utf-8")

        export_format = value.get_string()

        export_dialog = ExportDialog(self.current, export_format, text)
        export_dialog.export(self)

    def open_advanced_export(self, *args, **kwargs):
        """open the advanced export dialog
        """
        text = bytes(self.textview.get_text(), "utf-8")

        export_dialog = AdvancedExportDialog(self.current, text)
        export_dialog.present(self)

    def convert_dialogue(self, *_args):
        """Review and convert dialogue hyphens to rayas, in the selection
        (whole paragraphs) or in the whole document."""
        buffer = self.textview.get_buffer()
        selection = None
        bounds = buffer.get_selection_bounds()
        if bounds:
            selection = (bounds[0].get_offset(), bounds[1].get_offset())
        dialog = DialogueReviewDialog(buffer, selection)
        dialog.connect('applied', self._on_dialogue_applied)
        self.dialogue_dialog = dialog
        dialog.connect('closed', self._on_dialogue_dialog_closed)
        dialog.present(self)
        dialog.start()

    def _on_dialogue_dialog_closed(self, *_args):
        self.dialogue_dialog = None

    def _on_dialogue_applied(self, _dialog, count):
        if count < 0:
            message = _("The text changed while reviewing. Nothing was converted.")
        else:
            message = _("Paragraphs converted: {n}").format(n=count)
        toast = Adw.Toast.new(message)
        toast.set_timeout(3)
        self.editor.toast_overlay.add_toast(toast)

    def show_hemingway_toast(self, *args):
        if self.textview.buffer.hemingway_mode:
            # Only show the first three times
            count = self.settings.get_int("hemingway-toast-count")
            if count >= 3:
                return
            count += 1
            self.settings.set_int("hemingway-toast-count", count)

            self.editor.toast_overlay.add_toast(self.hemingway_toast)

    def show_hemingway_help(self, *args):
        hemingway_dialog = Gtk.Builder.new_from_resource("/app/enye/Enye/ui/AboutHemingway.ui")\
                           .get_object("dialog")
        hemingway_dialog.present(self)

    @Gtk.Template.Callback()
    def reveal_headerbar_bottombar(self, *args):
        self.editor.reveal_bottombar()

        if not self.headerbar_revealer.get_reveal_child():
            self.headerbar_revealer.set_reveal_child(True)
            self.editor.scrolledwindow.remove_css_class("no-headerbar")

    def hide_headerbar_bottombar(self):
        if self.headerbars_breakpointbin.get_current_breakpoint() == self.headerbars_breakpoint:
            return

        if self.searchbar.search_mode_enabled or\
           self.discard_infobar.get_revealed() or\
           self.snapshot_restored:
            return

        if self.headerbar_revealer.get_reveal_child():
            self.headerbar_revealer.set_reveal_child(False)
            self.editor.scrolledwindow.add_css_class("no-headerbar")

        self.editor.hide_bottombar()

    # TODO: this has to go
    def update_headerbar_title(self,
                               is_unsaved: bool = False,
                               has_subtitle: bool = True):
        """update headerbar title and subtitle
        """

        if is_unsaved:
            prefix = "• "
            # TODO: this doesn't really belong here
            App().inhibitor.inhibit(Gtk.ApplicationInhibitFlags.LOGOUT)
        else:
            prefix = ""
            App().inhibitor.uninhibit()

        title = prefix + self.current.title

        if has_subtitle:
            subtitle = self.current.path
        else:
            subtitle = ""

        # This runs on every keystroke: only touch the widgets when
        # something changed (each set relayouts the header bar).
        if getattr(self, "_title_state", None) == (title, subtitle):
            return
        self._title_state = (title, subtitle)
        self.set_title(title)
        self.subtitle = subtitle
        self.headerbar.set_tooltip_text(subtitle)

    def do_close_request(self, *args):
        LOGGER.info('close request called')

        if self.close_anyway:
            self._finish_close()
            return False

        # called if check_change decides we can throw away the contents of the textview
        def callback(window):
            if window.did_change:
                # "Discard" in the dialog: the real file is not touched and
                # the text is kept in the recovery history.
                window.recovery.archive_current()
            window.close_anyway = True
            window._finish_close()

        if self.did_change:
            # Protect the newest text while the dialog is shown (the session
            # may end or the app be killed meanwhile).
            self.recovery.flush()
        self.check_change(callback)
        return True

    def _finish_close(self):
        """Destroy the window and stop everything that works for it.

        Upstream only called run_dispose(), and from a direct call whose
        return value nobody read, so the window was never destroyed: GTK's
        list of toplevels kept every closed window alive for the rest of the
        session (about 3 MB for a 75 KB document) and, if its preview had
        been shown, its WebKit web process too (140 MB or more each)."""
        if self._closed:
            return
        self._closed = True
        self.editor.stats_handler.on_destroy()
        self.recovery.shutdown()
        if self.file_monitor is not None:
            self.file_monitor.cancel()
        self._connections.disconnect_all()
        # Enye's widgets drop the handlers that refer back up the tree (a
        # closed window was never freed: see connections.py).
        released = set()
        for root in (self, self.headerbar, self.headerbar_narrow):
            self._release_widgets(root, released)
        # The "fullscreen" and "preview" GPropertyActions hold a reference
        # to this window and are kept in its own action map: a reference
        # cycle that GTK's dispose does not break.
        for name in self.list_actions():
            self.remove_action(name)
        # Leave GTK's toplevel list and the application (gtk_window_close()
        # would be ignored here: we may be inside this window's
        # close-request emission)...
        self.destroy()
        # ...and break the window's internal reference cycles: dispose
        # unparents its widgets and emits "destroy" (the preview handler
        # then terminates its web process).
        self.run_dispose()

    @classmethod
    def _release_widgets(cls, widget, released):
        """Call release() on the Enye widgets in this widget's subtree."""
        child = widget.get_first_child()
        while child is not None:
            cls._release_widgets(child, released)
            child = child.get_next_sibling()
        if (not widget.__class__.__module__.startswith("gi.") and hasattr(widget, "release")
                and widget not in released):
            released.add(widget)
            widget.release()

    def do_dispose(self):
        # Stop recovery timers. A copy being written is completed by the
        # worker; nothing here waits for it.
        self.recovery.shutdown()
        super().do_dispose()

#@dataclass
class File(GObject.Object):
    """Class for keeping track of files, their attributes, and their methods"""

    __gtype_name__ = "EnyeFile"

    security_level = GObject.Property(type=int, default=PreviewSecurity.ASK)
    _gfile = None

    @GObject.Property(type=GObject.Object, default=None)
    def gfile(self):
        return self._gfile

    @gfile.setter
    def gfile(self, file):
        if file:
            if file.is_native():
                self.path = file.get_parent().get_path()
                self.base_path = file.get_parent().get_path()
                
            else:
                self.path = file.get_parent().get_uri()
                self.base_path = "/"

            try:
                file_info = file.query_info("standard",
                                            Gio.FileQueryInfoFlags.NONE,
                                            None)
                self.title = file_info.get_attribute_as_string(
                    "standard::display-name")
            except GLib.Error:
                # Save As to a new local file: it is only created by the
                # atomic save.
                self.title = file.get_basename() or _("New File")
        else:
            self.title = _("New File")
            self.base_path = "/"

        self.name = self.title
        if self.name.endswith(".md"):
            self.name = self.name[:-3]
        self._gfile = file

    def __init__(self, gfile=None, encoding="UTF-8"):
        super().__init__()
        self._settings = Settings.new()
        self.gfile = gfile
        self.encoding = encoding
        self.eol = "\n"
        self.path = ""
        self.base_path = "/"
        self.title = _("New File")
        self.name = ""
        self.security_level = PreviewSecurity.ASK

    def do_dispose(self):
        self.gfile = None
        super().do_dispose()
