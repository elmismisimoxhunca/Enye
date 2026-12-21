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

import math
from pathlib import Path

import gi

from .helpers import get_media_path

gi.require_version('WebKit', '6.0')
from gi.repository import GObject, WebKit
from enye import helpers


# The preview's web process grows by about 1 MB per page load (every
# rendered edit is a load_html) and WebKit only starts giving memory back
# when the system runs short: in a long session with the preview shown it
# went from 150 MB to 350 MB in 10 minutes. A context of our own lets us
# set a lower memory limit, so it frees its caches much earlier
# (conservatively at a third of the limit, strictly at a half; it is never
# killed): with these settings it stays between 140 and 215 MB.
PREVIEW_MEMORY_LIMIT_MB = 300
PREVIEW_MEMORY_POLL_S = 5.0
_context = None


def _web_context():
    global _context  # pylint: disable=global-statement
    if _context is None:
        settings = WebKit.MemoryPressureSettings.new()
        settings.set_memory_limit(PREVIEW_MEMORY_LIMIT_MB)
        settings.set_poll_interval(PREVIEW_MEMORY_POLL_S)
        _context = WebKit.WebContext(memory_pressure_settings=settings)
    return _context


# The preview never touches the network: every http(s)/ws request goes to a
# proxy on a closed local port and fails at once, without a DNS lookup or a
# connection anywhere else. pandoc's default HTML template loaded
# https://polyfill.io/... (taken over in 2024 to serve malicious JavaScript)
# into this page, which has script message handlers into Enye; and a load
# waiting on the network kept the preview spinning for 30 s when the
# network stalled. Links the user clicks still open in the browser
# (decide-policy, helpers.launch_uri); local files (images, MathJax) load
# as before. An ephemeral session also keeps no cookies or disk cache.
OFFLINE_PROXY = "http://127.0.0.1:1"
_session = None


def _network_session():
    global _session  # pylint: disable=global-statement
    if _session is None:
        _session = WebKit.NetworkSession.new_ephemeral()
        _session.set_proxy_settings(WebKit.NetworkProxyMode.CUSTOM,
                                    WebKit.NetworkProxySettings.new(OFFLINE_PROXY, None))
    return _session


class PreviewWebView(WebKit.WebView):
    """A WebView that provides read/write access to scroll.

    It does so using JavaScript, by continuously monitoring it while loaded.
    The alternative is using a WebExtension and C-bindings (see reference),
    but that is more complicated implementation-wise,
    as well as build-wise until we start building with Meson.

    Reference: https://github.com/aperezdc/webkit2gtk-python-webextension-example
    """

    __gsignals__ = {
        "rendered": (GObject.SIGNAL_RUN_LAST, None, ()),
    }

    scroll_scale_ = 0

    top_margin_ = 0

    @GObject.Property(type=float)
    def scroll_scale(self):
        return self.scroll_scale_

    @scroll_scale.setter
    def scroll_scale(self, value):
        if not math.isclose(value, self.scroll_scale_, rel_tol=1e-5):
            self.scroll_scale_ = value
            self.evaluate_javascript(f"observer.setScrollScale({value})", -1, None, None, None, None)
            self.notify("scroll_scale")

    @GObject.Property(type=float)
    def top_margin(self):
        return self.top_margin_

    @top_margin.setter
    def top_margin(self, value):
        if value != self.top_margin_:
            self.top_margin_ = value
        # sync the default 34px height with textview's
        self.evaluate_javascript(
            """
            (function() {
                let scale = observer.getScroll;
                document.documentElement.style.setProperty("--topbars-height", "%spx");
                observer.setScrollScale(scale);
            })();
            """ % (34 + value),
        -1, None, None, None, None
        )
        self.notify("top_margin")

    def __init__(self):
        super().__init__(web_context=_web_context(),
                         network_session=_network_session())

        self.connect("decide-policy", self.on_decide_policy)

        self.scroll_scale = 0

        script = WebKit.UserScript.new(
            Path(get_media_path("/media/js/scroll.js")).read_text(),
            WebKit.UserContentInjectedFrames.TOP_FRAME,
            WebKit.UserScriptInjectionTime.START,
            None, None
        )
        self.content_manager = self.get_user_content_manager()
        self.content_manager.add_script(script)
        self.content_manager.connect("script-message-received::scrollChanged", self.on_webview_scroll)
        self.content_manager.connect("script-message-received::rendered", self.on_rendered)
        self.content_manager.register_script_message_handler("scrollChanged", None)
        self.content_manager.register_script_message_handler("rendered", None)

    def release(self):
        """Disconnect every handler (closed window): see
        PreviewHandler._release_web_view."""
        manager = self.content_manager
        if manager is None:
            return
        for name in ("scrollChanged", "rendered"):
            manager.unregister_script_message_handler(name, None)
        GObject.signal_handlers_destroy(manager)
        GObject.signal_handlers_destroy(self)
        self.content_manager = None

    def on_webview_scroll(self, content_manager, value):
        if value.is_number():
            if not math.isclose(value.to_double(), self.scroll_scale_, rel_tol=1e-4):
                self.scroll_scale_ = value.to_double()
                self.notify("scroll_scale")

    def on_decide_policy(self, _web_view, decision, decision_type):
        if decision_type == WebKit.PolicyDecisionType.NAVIGATION_ACTION and \
                decision.get_navigation_action().is_user_gesture():
            helpers.launch_uri(decision.get_navigation_action().get_request().get_uri())
            decision.ignore()       # Do not follow the link in the WebView
            return True
        return False

    def on_rendered(self, *args, **kwargs):
        self.emit("rendered")
