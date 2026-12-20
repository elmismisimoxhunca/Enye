# Copyright (C) 2022, Manuel Genovés <manuel.genoves@gmail.com>
#               2019, Gonçalo Silva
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
import threading
import time
from enum import IntEnum, auto
from gettext import gettext as _

import gi

from enye.preview_layout_switcher import PreviewLayout
from enye.preview_security import PreviewSecurity
from enye.settings import Settings

gi.require_version('WebKit', '6.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, GLib, Gtk, WebKit, GObject

from enye import child_processes, config
from enye.preview_converter import PreviewConverter
from enye.preview_web_view import PreviewWebView
from enye import gpu_warmup, helpers

logger = logging.getLogger('enye')

# If a load has not rendered after this long, the preview shows an error page
# with a Retry button instead of an endless spinner; an unresponsive web
# process is terminated (it runs out of process, so the editor itself never
# freezes). Known cause: WebKit bug 325185 (an infinite loop in the web
# process on fontconfig caches with family-less entries, upstream #693/#687).
LOAD_TIMEOUT_S = 30
GPU_WARM_UP_MAX_S = 3



def warm_up_gpus():
    """Wake suspended GPUs in a worker thread before the web view is created.

    At its first load_html, WebKitGTK 2.54 opens the DRM primary nodes
    (/dev/dri/card*) synchronously on the main thread. On hybrid-graphics
    laptops the discrete GPU is usually runtime-suspended, and that open()
    blocks until the GPU has resumed: measured 1.05-1.22 s for nouveau, a
    freeze of the editor the first time the preview is shown
    (WEBKIT_WEB_RENDER_DEVICE_FILE does not avoid it). Opening every DRM
    node here first, off the main thread, makes WebKit's open() instant (see
    PreviewHandler._gpu_ready). GDK's own dmabuf/Vulkan probing no longer
    wakes the GPU: gpu_warmup hides suspended GPUs from the Vulkan loader at
    startup. Opening a DRM node needs no privileges and changes nothing.

    When no GPU is suspended there is nothing to wait for, and the returned
    event is already set."""
    done = threading.Event()
    if not any(gpu.suspended for gpu in gpu_warmup.list_gpus()):
        done.set()
        return done

    def warm():
        try:
            nodes = [n for n in os.listdir("/dev/dri")
                     if n.startswith("renderD") or n.startswith("card")]
        except OSError:
            nodes = []
        for node in nodes:
            try:
                os.close(os.open(os.path.join("/dev/dri", node),
                                 os.O_RDWR | os.O_CLOEXEC))
            except OSError:
                pass
        done.set()

    child_processes.start_worker(warm, name="gpu-warm-up")
    return done

class Step(IntEnum):
    CONVERT_HTML = auto()
    LOAD_WEBVIEW = auto()
    RENDER = auto()


class PreviewHandler:
    """Handles showing/hiding the preview, and allows the user to toggle between modes.

    The rendering itself is handled by `PreviewRendered`. This class handles conversion/loading and
    connects it all together (including synchronization, ie. text changes, scroll)."""

    def __init__(self, window, text_view, panels):
        self.window = window.weak_ref(self.on_main_window_closed)
        self.text_view = text_view.weak_ref()
        self.panels = panels.weak_ref()

        self.web_view = None
        self.web_view_pending_html = None

        self.preview_converter = PreviewConverter()

        self.text_changed_handler_id = None

        self.settings = Settings.new()
        self.scroll_handler_id = None

        self.loading = False
        self.shown = False
        self.preview_visible = self.settings.get_boolean("preview-active")

        self.snapshot = False

        # True between show() and hide(): results that arrive while the
        # preview is hidden are dropped instead of re-enabling it.
        self.active = False
        self._web_process_crashes = []
        self._load_timeout_id = None
        self._error_page = None
        self._gpu_wait_start = 0
        self._gpu_warm_up = None

        self.window().connect("notify::title", self.on_window_title_changed)
        self.window().connect("destroy", self.on_main_window_destroyed)

    def show(self):
        self.active = True
        # Connect before the first conversion so edits made while it runs
        # are not lost (upstream converted twice to catch them).
        if not self.text_changed_handler_id:
            self.text_changed_handler_id = \
                self.text_view().get_buffer().connect("changed-debounced", self.__show)
        self.__show()
        self.panels().revealed = True

    def __show(self, html=None, step=Step.CONVERT_HTML, *args):

        if self.window().current.security_level not in [PreviewSecurity.RESTRICTED, PreviewSecurity.UNRESTRICTED]:
            return

        if step == Step.CONVERT_HTML:
            # First step: convert text to HTML.
            buf = self.text_view().get_buffer()

            secure_preview = self.window().current.security_level == PreviewSecurity.RESTRICTED

            self.preview_converter.convert(
                buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False),
                secure_preview,
                self.window().current.base_path,
                self.__show, Step.LOAD_WEBVIEW)

        elif step == Step.LOAD_WEBVIEW:
            # Second step: load HTML.
            if not self.active:
                return
            if not self.web_view and not self._gpu_ready(html):
                return
            if not self.web_view:
                self.web_view = PreviewWebView()
                self.web_view.get_settings().set_allow_universal_access_from_file_urls(True)
                self.web_view.get_settings().set_enable_developer_extras(config.PROFILE == '.Devel')

                # Show preview once the load is finished
                self.web_view.connect_after("load-changed", self.on_load_changed)
                self.web_view.connect("rendered", self.on_rendered)

                # All links will be opened in default browser, but local files are opened in apps.
                self.web_view.connect("decide-policy", self.on_click_link)

                self.web_view.connect("context-menu", self.on_right_click)

                self.web_view.connect("load-failed", self.on_load_failed)
                self.web_view.connect("web-process-terminated",
                                      self.on_web_process_terminated)

                # Bind the windows topbar height to the webview's top margin
                self.window().connect("notify::topbars-height", self._update_preview_top_margin)

            # only make a new screenshot if the preview is fully loaded and rendered
            if self.web_view.get_estimated_load_progress() == 1 and not self.loading:
                self.web_view.get_snapshot(
                    WebKit.SnapshotRegion.VISIBLE, WebKit.SnapshotOptions.NONE,
                    None, self.update_webview_snapshot)

            # stop syncing the scroll scale
            if self.scroll_handler_id:
                self.scroll_handler_id.unbind()
                self.scroll_handler_id = None

            if self.loading:
                self.web_view_pending_html = html
            else:
                self.loading = True
                self._arm_load_timeout()
                self.web_view.load_html(html, "file://localhost/")

        elif step == Step.RENDER:
            # Last step: show the preview.
            if self.active:
                self.preview_visible = True

    def reload(self, *_widget, reshow=False):
        if self.preview_visible:
            if reshow:
                self.hide()
            self.show()

    def refresh_preview(self, *args, **kwargs):
        if self.panels().revealed and not self.preview_visible:
            self.preview_visible = True
        if self.preview_visible:
            self.__show()

    def load_webview(self):
        if not self.window().preview_stack.get_child_by_name("webview"):
            self.window().preview_stack.add_named(self.web_view, "webview")
        self.window().preview_stack.set_visible_child(self.web_view)

    def hide(self, *args, **kwargs):
        self.active = False
        self._disarm_load_timeout()
        # Kill a running conversion and drop queued/pending results.
        self.preview_converter.cancel()
        self.web_view_pending_html = None

        if self.preview_visible:
            self.preview_visible = False
            self.panels().revealed = False

        if self.text_changed_handler_id:
            self.text_view().get_buffer().disconnect(self.text_changed_handler_id)
            self.text_changed_handler_id = None

        if self.scroll_handler_id:
            self.scroll_handler_id.unbind()
            self.scroll_handler_id = None

        if self.loading:
            self.loading = False
            self.panels().revealed = False

    def update_webview_snapshot(self, web_view, result):
        try:
            self.snapshot = web_view.get_snapshot_finish(result)
            self.window().webview_snapshot.set_paintable(self.snapshot)
        except Exception as e:
            logger.debug(e)

    def on_load_changed(self, web_view, event):
        if event == WebKit.LoadEvent.STARTED:
            if self.snapshot:
                # we need to change the transition to none to not bleed the loading underneath
                self.window().preview_stack.set_transition_type(Gtk.StackTransitionType.NONE)
                self.window().preview_stack.set_visible_child(self.window().webview_snapshot)
                self.window().preview_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
            self.shown = False
        elif event == WebKit.LoadEvent.FINISHED:
            self._load_done()

    def _load_done(self):
        self.loading = False
        if self.web_view_pending_html is not None:
            # Take it before loading: __show() may store it again as pending
            # (upstream cleared it afterwards and lost that update).
            html, self.web_view_pending_html = self.web_view_pending_html, None
            self.__show(html=html, step=Step.LOAD_WEBVIEW)

    def on_load_failed(self, _web_view, _event, uri, error):
        # Loading a new HTML string cancels the previous load; that is not an error.
        if not error.matches(WebKit.NetworkError.quark(), WebKit.NetworkError.CANCELLED):
            logger.warning("Preview load failed (%s): %s", uri, error.message)
        self._load_done()
        return False

    def on_web_process_terminated(self, _web_view, reason):
        # Without this the preview stayed "loading" forever after a crash.
        logger.warning("Preview web process terminated: %s", reason)
        self.loading = False
        self._disarm_load_timeout()
        if reason == WebKit.WebProcessTerminationReason.TERMINATED_BY_API:
            return      # we killed it (load timeout); the error page is shown
        now = time.monotonic()
        self._web_process_crashes = [t for t in self._web_process_crashes if now - t < 60]
        self._web_process_crashes.append(now)
        if self.active and len(self._web_process_crashes) <= 3:
            self.__show()
        elif self.active:
            self._show_error_page()

    def _gpu_ready(self, html):
        """Before the web view is created: start the GPU warm-up and return
        False (retrying later, at most GPU_WARM_UP_MAX_S) until it is done.
        It must run right before the web view is created: a GPU woken during
        a long conversion has gone back to sleep 5 s later."""
        if self._gpu_warm_up is None:
            self._gpu_warm_up = warm_up_gpus()
            self._gpu_wait_start = time.monotonic()
        if self._gpu_warm_up.is_set() or \
                time.monotonic() - self._gpu_wait_start > GPU_WARM_UP_MAX_S:
            return True
        self.web_view_pending_html = html

        def retry():
            if self.web_view_pending_html is not None and not self.web_view:
                html, self.web_view_pending_html = self.web_view_pending_html, None
                self.__show(html=html, step=Step.LOAD_WEBVIEW)
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(50, retry)
        return False

    def _arm_load_timeout(self):
        self._disarm_load_timeout()
        self._load_timeout_id = GLib.timeout_add_seconds(LOAD_TIMEOUT_S,
                                                         self._on_load_timeout)

    def _disarm_load_timeout(self):
        if self._load_timeout_id is not None:
            GLib.source_remove(self._load_timeout_id)
            self._load_timeout_id = None

    def _on_load_timeout(self):
        self._load_timeout_id = None
        if not self.active or not self.web_view:
            return GLib.SOURCE_REMOVE
        responsive = self.web_view.get_is_web_process_responsive()
        logger.warning("Preview did not render in %d s (web process responsive: %s)",
                       LOAD_TIMEOUT_S, responsive)
        self.loading = False
        self.web_view_pending_html = None
        if not responsive:
            # Kills only WebKit's helper process; the next load starts a new one.
            self.web_view.terminate_web_process()
        self._show_error_page()
        return GLib.SOURCE_REMOVE

    def _show_error_page(self):
        stack = self.window().preview_stack
        if self._error_page is None:
            button = Gtk.Button(label=_("Retry"), halign=Gtk.Align.CENTER)
            button.add_css_class("pill")
            button.connect("clicked", self._on_retry)
            self._error_page = Adw.StatusPage(
                icon_name="dialog-warning-symbolic",
                title=_("The Preview Is Not Responding"),
                description=_("The preview took too long to render. "
                              "Your text is not affected."),
                child=button)
            stack.add_named(self._error_page, "preview-error")
        self.shown = False
        stack.set_visible_child(self._error_page)

    def _on_retry(self, *_args):
        self.window().preview_stack.set_visible_child(self.window().preview_spinner)
        self.loading = False
        self.__show()

    def on_rendered(self, web_view):
        if not self.active:
            return
        self._disarm_load_timeout()

        # sync scroll before showing again the preview
        if self.settings.get_boolean("sync-scroll") and not self.scroll_handler_id:
            self.scroll_handler_id = self.text_view().bind_property("scroll-scale",
                self.web_view, "scroll-scale",
                GObject.BindingFlags.DEFAULT
                | GObject.BindingFlags.SYNC_CREATE
                | GObject.BindingFlags.BIDIRECTIONAL,
            )
        if not self.shown:
            self.load_webview()
            self.shown = True

        self.__show(step=Step.RENDER)
        # update top margin
        self._update_preview_top_margin()

    def on_window_title_changed(self, *args, **kwargs):
        self.panels().panel_window_title = self.window().get_title() + " - " + _("Preview")

    def on_main_window_destroyed(self, *args):
        self.active = False
        self._disarm_load_timeout()
        self.preview_converter.stop()
        self._release_web_view()

    def _release_web_view(self):
        """End the web view's web process. Python reference cycles may keep
        the closed window's widgets (and this web view) alive, but not its
        web process: each one kept 140 MB or more per closed window."""
        web_view, self.web_view = self.web_view, None
        self.snapshot = None
        if web_view is None:
            return
        # Handlers first: no "web process terminated" warning or recovery.
        GObject.signal_handlers_destroy(web_view)
        try:
            web_view.terminate_web_process()
        except GLib.Error as error:
            logger.debug("terminating the preview's web process: %s", error)
        parent = web_view.get_parent()
        if parent is not None and hasattr(parent, "remove"):
            parent.remove(web_view)
        # Break the Python reference cycles through signal handlers (web
        # view -> handler -> bound method -> web view) so the web view is
        # finalized: only then does WebKit end the helper processes it
        # started for it (bwrap, xdg-dbus-proxy).
        web_view.release()

    def on_main_window_closed(self, *args):
        self.preview_converter.stop()
        if self.panels().panel_window:
            self.panels().panel_window.destroy()
            self.panels().panel_window = None

    @staticmethod
    def on_click_link(web_view, decision, _decision_type):
        if web_view.get_uri().startswith(("http://", "https://", "www.")):
            helpers.launch_uri(web_view.get_uri())
            decision.ignore()
            return True

    @staticmethod
    def on_right_click(web_view, context_menu, _hit_test):
        # disable some context menu option
        for item in context_menu.get_items():
            if item.get_stock_action() in [WebKit.ContextMenuAction.RELOAD,
                                           WebKit.ContextMenuAction.GO_BACK,
                                           WebKit.ContextMenuAction.GO_FORWARD,
                                           WebKit.ContextMenuAction.STOP]:
                context_menu.remove(item)

    def _get_preview_top_margin(self):
        if self.panels().layout in [PreviewLayout.HALF_WIDTH, PreviewLayout.FULL_WIDTH]:
            return self.window().topbars_height
        else:
            return 0

    def _update_preview_top_margin(self, *args, **kwargs):
        self.web_view.top_margin = self._get_preview_top_margin()