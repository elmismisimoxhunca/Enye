# -*- Mode: Python; coding: utf-8; indent-tabs-mode: nil; tab-width: 4 -*-
# BEGIN LICENSE
# Copyright (C) 2019, Wolf Vollprecht <w.vollprecht@gmail.com>
#               2021, Manuel Genovés <manuel.genoves@gmail.com>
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

"""Manages all the export operations and dialogs
"""

# pylint: disable=no-member

import logging
import os
from gettext import gettext as _
import shutil

from zipfile import ZipFile
import json

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk, Gio, GLib, GObject, Adw

from enye import child_processes, helpers
from enye.settings import Settings
from enye.theme_switcher import Theme

LOGGER = logging.getLogger('enye')


class Format(GObject.Object):

    def __init__(self, name, ext, to, engine, **kwargs):
        super().__init__(**kwargs)
        self.name: str = name
        self.ext: str = ext
        self.to: str = to
        self.engine: None | str = engine

    @property
    def has_pages(self):
        return self.to in {"pdf", "odt", "docx", "latex"}

    @property
    def has_slides(self):
        return self.to == "beamer"

    @property
    def is_html(self):
        return self.to == "html5"

    @property
    def has_syntax(self):
        return self.ext in {"html", "tex", "docx", "pdf"}

    @property
    def is_presentation(self):
        return self.to in {"beamer", "revealjs", "dzslides"}

    @property
    def requires_texlive(self):
        return self.ext in {"tex", "pdf"} and self.engine != "typst"


class ExportDialog:

    __gtype_name__ = "ExportDialog"

    formats = {
        "pdf":
        {
            "name": "PDF",
            "extension": "pdf",
            "to": "pdf",
            "mimetype": "application/pdf",
            "args": ["--pdf-engine=typst",
                     "--variable=papersize:a4",
                     "-V", "template=%s" % helpers.get_media_path('/pandoc_templates/typst.typ')]
        },
        "html":
        {
            "name": "HTML",
            "extension": "html",
            "to": "html5",
            "mimetype": "text/html",
            "args": ["--embed-resources",
                     "--standalone",
                     "--css=%s" % Theme.get_current().web_css,
                     "--math-method=mathjax"]
        },
        "odt":
        {
            "name": "ODT",
            "extension": "odt",
            "to": "odt",
            "mimetype": "application/vnd.oasis.opendocument.text",
            "args": ["--variable=papersize:a4"]
        }
    }

    def __init__(self, file, _format, text):
        self.file = file
        self.format = _format
        self.text = text

        self.dialog = Gtk.FileChooserNative.new(
                        _("Export"),
                        None,
                        Gtk.FileChooserAction.SAVE,
                        _("Export to %s") %
                        self.formats[self.format]["name"],
                        _("Cancel"))

        dialog_filter = Gtk.FileFilter.new()
        dialog_filter.set_name(self.formats[self.format]["name"])
        dialog_filter.add_mime_type(self.formats[self.format]["mimetype"])
        self.dialog.add_filter(dialog_filter)

        self.dialog.set_current_name(
            file.name + '.' + self.formats[self.format]["extension"])

        # / is the base path when the current file has not been saved
        if file.base_path != "/":
            self.dialog.set_current_folder(Gio.File.new_for_path(file.base_path))

    def export(self, window):
        def on_error(message):
            helpers.show_detailed_error(
                window,
                _("Enye experienced an error while trying to export:"),
                message
            )

        def on_response(dialog, response):
            if response != Gtk.ResponseType.ACCEPT:
                return
            file = self.dialog.get_file()
            fmt = self.formats[self.format]["to"]
            args = self.formats[self.format]["args"].copy()

            args.append("--metadata=base_path:%s" % self.file.base_path)
            args.append("--lua-filter=%s" % helpers.get_media_path('/lua/relative_to_absolute.lua'))

            export_async(self.text, file, fmt, args, on_error=on_error)

        self.dialog.connect("response", on_response)
        self.dialog.show()


@Gtk.Template(resource_path='/app/enye/Enye/ui/Export.ui')
class AdvancedExportDialog(Adw.Dialog):

    __gtype_name__ = "AdvancedExportDialog"

    formats_list = Gtk.Template.Child()

    split_view = Gtk.Template.Child()
    options_page = Gtk.Template.Child()
    formats_page = Gtk.Template.Child()

    # #### --option properties-- #####
    sw_standalone = Gtk.Template.Child()
    sw_absolute = Gtk.Template.Child()
    sw_toc = Gtk.Template.Child()
    sw_numbers = Gtk.Template.Child()

    cmb_page_size = Gtk.Template.Child()

    cmb_slide_size = Gtk.Template.Child()

    sw_self_contained = Gtk.Template.Child()

    sw_syntax_highlighting = Gtk.Template.Child()
    cmb_syntax_highlighting = Gtk.Template.Child()

    sw_incremental_bullets = Gtk.Template.Child()
    # #### ---------------------- #####

    formats = Gio.ListStore.new(Format)

    page_sizes = ['A4', 'Letter']
    slide_sizes = ['4:3', '16:9']
    syntax_styles = ['pygments',
                     'kate',
                     'monochrome',
                     'espresso',
                     'zenburn',
                     'haddock',
                     'tango']

    def __init__(self, file, text, **kwargs):
        super().__init__(**kwargs)

        self.file = file
        self.text = text
        self.revealjs = helpers.get_media_path('/libs/reveal.js')

        if not self.formats:
            with open(helpers.get_media_path("/media/formats.json")) as f:
                _formats_list = json.load(f)
            for _i, format in enumerate(_formats_list):
                self.formats.append(Format(format["name"],
                                           format["ext"],
                                           format["to"],
                                           format.get("engine", None)))

        self.formats_list.bind_model(self.formats, self.row_constructor, None)
        self.formats_list.select_row(self.formats_list.get_row_at_index(0))

        page_sizes_list = helpers.liststore_from_list(self.page_sizes)
        self.cmb_page_size.set_model(page_sizes_list)

        slide_sizes_list = helpers.liststore_from_list(self.slide_sizes)
        self.cmb_slide_size.set_model(slide_sizes_list)

        syntax_styles_list = helpers.liststore_from_list(self.syntax_styles)
        self.cmb_syntax_highlighting.set_model(syntax_styles_list)

    def update_title(self):
        name = self.formats_list.get_selected_row().item.name
        self.set_title(_("Export to {}").format(name))

    @GObject.Property(type=bool, default=False)
    def show_page_size_options(self):
        return self.formats_list.get_selected_row().item.has_pages

    @GObject.Property(type=bool, default=False)
    def show_slide_size_options(self):
        return self.formats_list.get_selected_row().item.has_slides

    @GObject.Property(type=bool, default=False)
    def show_html_options(self):
        return self.formats_list.get_selected_row().item.is_html

    @GObject.Property(type=bool, default=False)
    def show_syntax_options(self):
        return self.formats_list.get_selected_row().item.has_syntax and self.formats_list.get_selected_row().item.engine != "typst"

    @GObject.Property(type=bool, default=False)
    def show_presentation_options(self):
        return self.formats_list.get_selected_row().item.is_presentation

    @GObject.Property(type=bool, default=False)
    def show_texlive_warning(self):
        is_tex = self.formats_list.get_selected_row().item.requires_texlive
        texlive_installed = helpers.exist_executable("pdftex")

        return is_tex and not texlive_installed

    @GObject.Property(type=str, default="options")
    def options_page_name(self):
        name = "texlive_warning" if self.show_texlive_warning else "options"
        return name

    @GObject.Property(type=bool, default=False)
    def exports_multiple_files(self):
        return self.formats_list.get_selected_row().item.to == "revealjs"

    def row_constructor(self, item, _user_data):
        row = Gtk.ListBoxRow.new()
        row.item = item

        label = Gtk.Label.new()
        label.set_label(item.name)
        label.set_xalign(0)
        label.set_wrap(True)

        row.set_child(label)

        return row

    @Gtk.Template.Callback()
    def on_format_selected(self, _widget, _row):
        self.split_view.set_show_content(True)

        self.notify("show_page_size_options")
        self.notify("show_slide_size_options")
        self.notify("show_html_options")
        self.notify("show_syntax_options")
        self.notify("show_presentation_options")
        self.notify("show_texlive_warning")
        self.notify("options_page_name")
        self.update_title()

    @Gtk.Template.Callback()
    def export(self, widget):
        self.retrieve_args()

        parent = self.get_root()

        def on_error(message):
            helpers.show_error(
                parent,
                _("An error happened while trying to export:\n\n{err_msg}")
                .format(err_msg=message))

        def on_response(dialog, response):
            # Upstream read the chosen folder before checking the response,
            # so cancelling a reveal.js export raised AttributeError.
            if response != Gtk.ResponseType.ACCEPT:
                self.close()
                return

            copy_dir = None
            if self.exports_multiple_files:
                folder = export_dialog.get_file()
                if self.revealjs:
                    copy_dir = (self.revealjs, os.path.join(folder.get_path(), 'reveal.js'))
                export_file = folder.get_child(self.file.name + '.' +
                                self.formats_list.get_selected_row().item.ext)
            else:
                export_file = export_dialog.get_file()

            fmt = self.formats_list.get_selected_row().item.to
            args = self.retrieve_args()

            export_async(self.text, export_file, fmt, args, on_error=on_error,
                         copy_dir=copy_dir)
            self.close()

        if self.exports_multiple_files:
            export_dialog = Gtk.FileChooserNative.new(
                _("Export"), None, Gtk.FileChooserAction.SELECT_FOLDER,
                _("Select folder"), _("Cancel"))
        else:
            export_dialog = Gtk.FileChooserNative.new(
                _("Export"), None,  Gtk.FileChooserAction.SAVE,
                _("Export to %s") %
                self.formats_list.get_selected_row().item.name, _("Cancel"))

            export_dialog.set_current_name(
                self.file.name + '.' +
                self.formats_list.get_selected_row().item.ext)

        # / is the base path when the current file has not been saved
        if self.file.base_path != "/":
            export_dialog.set_current_folder(Gio.File.new_for_path(self.file.base_path))

        export_dialog.set_modal(True)
        export_dialog.set_transient_for(self.get_root())
        export_dialog.connect("response", on_response)
        export_dialog.show()

    def retrieve_args(self):
        args = []

        if self.formats_list.get_selected_row().item.ext == "pdf":
            args.append(f"--pdf-engine={self.formats_list.get_selected_row().item.engine}")
            if self.formats_list.get_selected_row().item.engine == "typst":
                args.extend(['-V', 'template=%s' % helpers.get_media_path('/pandoc_templates/typst.typ')])

        if self.sw_standalone.get_active():
            args.append("--standalone")
        if self.sw_absolute.get_active():
            args.append("--metadata=base_path:%s" % self.file.base_path)
            args.append("--lua-filter=%s" % helpers.get_media_path('/lua/relative_to_absolute.lua'))
        if self.sw_toc.get_active():
            args.append("--toc")
        if self.sw_numbers.get_active():
            args.append("--number-sections")

        if (self.show_page_size_options and
           self.cmb_page_size.get_selected() == 0):
            if ((fmt := self.formats_list.get_selected_row().item.to) in
               {"pdf", "latex", "context"}):
                args.append("--variable=papersize:a4")
            elif fmt in ("odt", "docx"):
                args.append("--reference-doc=" + helpers.get_media_path(
                    "/reference_files/reference-a4." + fmt))

        if (self.show_slide_size_options and
            self.cmb_slide_size.get_selected() == 1):
            if ((fmt := self.formats_list.get_selected_row().item.to) == "beamer"):
                args.append("--variable=classoption:aspectratio=169")

        if self.show_html_options:
            args.append("--css=%s" % Theme.get_current().web_css)
            args.append("--math-method=mathjax")
            if self.sw_self_contained.get_active():
                args.append("--embed-resources")
                args.append("--standalone")

        if self.show_syntax_options:
            if self.sw_syntax_highlighting.get_enable_expansion():
                selected_style = self.cmb_syntax_highlighting.get_selected_item().get_string()
                args.append("--highlight-style={}".format(selected_style))

        if self.show_presentation_options:
            if self.sw_incremental_bullets.get_active():
                args.append("--incremental")

        if self.formats_list.get_selected_row().item.to == "revealjs" and self.revealjs:
            args.extend(["-V", "revealjs-url=reveal.js"])

        return args


@Gtk.Template(resource_path='/app/enye/Enye/ui/TexliveWarning.ui')
class TexliveWarning(Gtk.Stack):

    __gtype_name__ = 'TexliveWarning'
    command = Gtk.Template.Child()

    def __init__(self):
        super().__init__()
        child_name = "flatpak" if os.path.isfile("/.flatpak-info") else "distro"
        self.set_visible_child_name(child_name)

    @Gtk.Template.Callback()
    def copy(self, _widget):
        clipboard = self.get_clipboard()
        clipboard.set(self.command.get_text())


# An export that takes longer than this is killed and reported.
EXPORT_TIMEOUT_S = 600


def export(text, file, _format, args, fr="markdown", cancel=None):
    """Export the given text using the specified format, in a worker thread.
    For advanced export, this includes special flags for the enabled options.

    Keyword Arguments:
        text {str} -- Text to export (default: {""})
    """

    if _format == "html5":
        args = list(args) + ["--wrap=none"]
    child_processes.pandoc(text, to=_format, fr=fr, args=args,
                           outputfile=file.get_path(),
                           timeout=EXPORT_TIMEOUT_S, cancel=cancel)


def export_async(text, file, _format, args, on_error=None, on_done=None,
                 copy_dir=None):
    """Run export() (and the reveal.js copy) in a worker thread.

    Upstream ran pandoc on the main thread: a PDF export froze the whole UI
    for as long as pandoc/typst/LaTeX took. ``on_error(message)`` and
    ``on_done()`` are called on the main thread. The application is held
    while the export runs, so closing the window does not abort it; quitting
    Enye kills pandoc (see child_processes).
    """
    # GSettings is read here, on the main thread, not in the worker.
    fr = Settings.new().get_value('input-format').get_string() or "markdown"
    app = Gio.Application.get_default()
    if app is not None:
        app.hold()

    def finish(error):
        if app is not None:
            app.release()
        if error is not None:
            LOGGER.warning("Export failed: %s", error)
            if on_error is not None:
                on_error(error)
        elif on_done is not None:
            on_done()
        return GLib.SOURCE_REMOVE

    def work():
        error = None
        try:
            if copy_dir is not None:
                shutil.copytree(*copy_dir, dirs_exist_ok=True)
            export(text, file, _format, args, fr=fr)
        except child_processes.Cancelled:
            pass
        except (OSError, RuntimeError, shutil.Error) as e:
            error = str(e)
        except Exception as e:  # pylint: disable=broad-except
            LOGGER.exception("Export failed")
            error = str(e)
        GLib.idle_add(finish, error)

    return child_processes.start_worker(work, name="export")
