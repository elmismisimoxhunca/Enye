import html
import logging
import threading

from gi.repository import GLib

from enye import child_processes, helpers
from enye.settings import Settings
from enye.theme_switcher import Theme

LOGGER = logging.getLogger('enye')

# A conversion that takes longer than this is killed and reported.
PANDOC_TIMEOUT_S = 120


class PreviewConverter:
    """Converts markdown to html using a background thread.

    Requests are coalesced: only the newest pending request is converted
    (older pending ones are dropped), results of superseded requests are
    never delivered, and ``cancel()``/``stop()`` kill a running pandoc.
    Everything that touches GTK or GSettings (theme, input format) is read on
    the main thread in ``convert()``; the worker only runs pandoc.
    """

    def __init__(self):
        super().__init__()

        self._cond = threading.Condition()
        self._pending = None
        self._generation = 0
        self._stopped = False
        self._cancel = None
        self._worker = child_processes.start_worker(self.__do_convert,
                                                    name="preview-converter")

    def convert(self, text, secure_preview, base_path, callback, *user_data):
        """Converts text to html, calling callback (on the main thread) when done.

        The callback argument contains the result."""

        if secure_preview:
            fr = "markdown-raw_html"
        else:
            fr = Settings.new().get_value('input-format').get_string() or "markdown"

        theme = Theme.get_current()
        args = ['--metadata=pagetitle:""',
                '--standalone',
                '--math-method=mathjax',
                '--wrap=none',
                '--css=' + theme.web_css,
                '--metadata=base_path:' + base_path,
                '--lua-filter=' +
                helpers.get_media_path('/lua/relative_to_absolute.lua')]

        if theme.name == "dark":
            args.append('--highlight-style=breezedark')

        with self._cond:
            if self._stopped:
                return
            self._generation += 1
            self._pending = (self._generation, text, fr, args, callback, user_data)
            self._cond.notify()

    def cancel(self):
        """Drop the pending request, kill the running conversion and never
        deliver the result of any request made before this call."""
        with self._cond:
            self._generation += 1
            self._pending = None
            cancel = self._cancel
        if cancel is not None:
            cancel.cancel()

    def stop(self):
        """Stops the background worker.
        PreviewConverter shouldn't be used after this."""

        with self._cond:
            self._stopped = True
            self._cond.notify()
        self.cancel()

    def _is_current(self, generation):
        with self._cond:
            return not self._stopped and generation == self._generation

    def _deliver(self, generation, callback, result, user_data):
        # Runs on the main thread.
        if self._is_current(generation):
            callback(result, *user_data)
        return GLib.SOURCE_REMOVE

    def __do_convert(self):
        while True:
            with self._cond:
                while self._pending is None and not self._stopped:
                    self._cond.wait()
                if self._stopped:
                    return
                generation, text, fr, args, callback, user_data = self._pending
                self._pending = None
                cancel = self._cancel = child_processes.CancelToken()

            try:
                result = child_processes.pandoc(text, to="html5", fr=fr, args=args,
                                                timeout=PANDOC_TIMEOUT_S,
                                                cancel=cancel)
            except child_processes.Cancelled:
                continue
            except (child_processes.ChildError, OSError) as e:
                # Previously an exception here killed the worker thread and
                # the preview silently stopped updating forever.
                LOGGER.warning("Preview conversion failed: %s", e)
                result = error_html(str(e))
            finally:
                with self._cond:
                    self._cancel = None

            if self._is_current(generation):
                GLib.idle_add(self._deliver, generation, callback, result, user_data)


def error_html(message):
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>"
            "<pre style='white-space: pre-wrap'>%s</pre></body></html>"
            % html.escape(message))
