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

"""Runs document and selection statistics on one worker thread.

Upstream Apostrophe sent the whole document through a multiprocessing pipe
to a worker process on every keystroke.  That broke on Python 3.14 (upstream
issue #669), left orphaned processes behind when the app was killed, and
recounted the whole document every time.  Here a single thread keeps its own
copy of the text, updated from small deltas (see ``update_text``), and
counts it with the incremental ``StatsEngine``.  The main thread only queues
requests; results come back through ``GLib.idle_add``.  ``stop`` ends the
thread and waits for it; the thread is also a daemon, so it can never keep
the process alive.
"""

import logging
import threading
import time

from gi.repository import GLib

from enye.stats_counter_worker import StatsEngine

LOGGER = logging.getLogger("enye")

# The worker gives the GIL away at least this often (in seconds), so the
# main loop never waits long for it while a count runs.
_YIELD_INTERVAL = 0.002


class _Stopped(Exception):
    pass


class StatsCounter:
    """Counts statistics of a text kept in sync with an editor buffer.

    All public methods are called from the main thread.  Callbacks are
    invoked on the main loop with (characters, words, sentences,
    paragraphs, (hours, minutes, seconds))."""

    def __init__(self, document_callback, selection_callback,
                 resync_callback=None):
        self._document_callback = document_callback
        self._selection_callback = selection_callback
        self._resync_callback = resync_callback

        self._condition = threading.Condition()
        # Protected by the condition:
        self._updates = []            # pending text updates, in order
        self._document_requested = False
        self._selection_request = None
        self._stopping = False

        self._stopped = False
        self._last_yield = 0.0
        self._thread = threading.Thread(target=self._run,
                                        name="enye-stats", daemon=True)
        self._thread.start()

    # -- Main thread API ---------------------------------------------------

    def set_text(self, text):
        """Replace the whole text."""
        self._queue_update(("set", text))

    def update_text(self, start, middle, suffix_length, new_length):
        """Replace everything between the first ``start`` characters and the
        last ``suffix_length`` characters with ``middle``.

        ``new_length`` is the expected length of the result: if it doesn't
        match, the update is dropped and ``resync_callback`` is called so
        the caller sends the whole text again."""
        self._queue_update(("delta", start, middle, suffix_length,
                            new_length))

    def count_document(self):
        with self._condition:
            self._document_requested = True
            self._condition.notify()

    def count_selection(self, start, end):
        """Count characters start to end of the current text."""
        with self._condition:
            self._selection_request = ("range", start, end)
            self._condition.notify()

    def count_selection_text(self, text):
        """Count the given text as the selection."""
        with self._condition:
            self._selection_request = ("text", text)
            self._condition.notify()

    def stop(self, timeout=2.0):
        """Stop the worker thread and wait for it.  Idempotent."""
        if self._stopped:
            return
        self._stopped = True
        with self._condition:
            self._stopping = True
            self._updates = []
            self._condition.notify()
        self._thread.join(timeout)
        if self._thread.is_alive():
            LOGGER.warning("statistics thread still busy after %.1f s; it "
                           "will exit at its next checkpoint", timeout)

    def is_alive(self):
        return self._thread.is_alive()

    def _queue_update(self, update):
        with self._condition:
            self._updates.append(update)
            self._condition.notify()

    # -- Worker thread -----------------------------------------------------

    def _checkpoint(self):
        if self._stopping:
            raise _Stopped()
        now = time.monotonic()
        if now - self._last_yield > _YIELD_INTERVAL:
            # Releases the GIL so that a waiting main thread can take it.
            time.sleep(0)
            self._last_yield = time.monotonic()

    def _run(self):
        # One engine for both: a selection is mostly made of the same
        # pieces as the document, so it is counted from the same caches.
        engine = StatsEngine(self._checkpoint)
        text = ""
        valid = True
        # The text of the last document count: an unchanged text (say,
        # after the resync that follows a pause) isn't counted again.
        counted = None

        while True:
            with self._condition:
                while not (self._stopping or self._updates
                           or self._document_requested
                           or self._selection_request):
                    self._condition.wait()
                if self._stopping:
                    return
                updates, self._updates = self._updates, []
                selection = self._selection_request
                self._selection_request = None
                document = self._document_requested
                self._document_requested = False

            for update in updates:
                if update[0] == "set":
                    text = update[1]
                    valid = True
                elif valid:
                    _, start, middle, suffix_length, new_length = update
                    end = len(text) - suffix_length
                    if (start + len(middle) + suffix_length != new_length
                            or start > end or end > len(text)):
                        valid = False
                        GLib.idle_add(self._on_desync)
                    else:
                        text = text[:start] + middle + text[end:]

            try:
                if selection is not None:
                    if selection[0] == "text":
                        result = engine.count(selection[1], "selection")
                        GLib.idle_add(self._deliver,
                                      self._selection_callback, result)
                    elif valid:
                        start, end = sorted(selection[1:])
                        result = engine.count(text[start:end], "selection")
                        GLib.idle_add(self._deliver,
                                      self._selection_callback, result)

                if document and valid and text != counted:
                    result = engine.count(text)
                    counted = text
                    GLib.idle_add(self._deliver,
                                  self._document_callback, result)
            except _Stopped:
                return
            except Exception:  # pylint: disable=broad-except
                # Statistics must never take the editor down with them.
                LOGGER.exception("statistics worker failed; continuing")
                engine.clear()
                counted = None

    # -- Back on the main loop ---------------------------------------------

    def _deliver(self, callback, result):
        if not self._stopped:
            callback(result)
        return GLib.SOURCE_REMOVE

    def _on_desync(self):
        if not self._stopped and self._resync_callback:
            self._resync_callback()
        return GLib.SOURCE_REMOVE
