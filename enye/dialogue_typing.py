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

"""Spanish dialogue dashes as you type (setting "spanish-dialogue-dashes").

The buffer tells us about every typed character (``on_typed``). Only a
character typed right after a hyphen (or punctuation after "— ") can
trigger a conversion, so the per-keystroke cost is one comparison for
almost every key. Candidates are checked and converted in an idle callback,
as an ordinary edit of their own (one undo step each), never inside the
insert-text handler. The rule itself is enye.dialogue.live_edit.

Undoing a conversion restores the hyphen, and that hyphen is never
converted again.
"""

import logging

from gi.repository import GLib

from enye import dialogue
from enye import markup_engine as engine
from enye.helpers import user_action

LOGGER = logging.getLogger('enye')

_PUNCT = set('.,;:?!…')
# After the styling engine's first slice (PRIORITY_HIGH_IDLE), which brings
# the edited line's state up to date, and before GTK re-wraps and paints.
_PRIORITY = GLib.PRIORITY_HIGH_IDLE + 5
_RETRY_MS = 30
_MAX_RETRIES = 300          # about 9 s while the styling engine is busy
_KEEP_MARKS = 16


class DialogueTyping:

    def __init__(self, buffer, markup):
        self.buffer = buffer
        self.markup = markup
        self.enabled = False
        self._pending = []           # (mark after the typed character, retries)
        self._source = None
        self._editing = False
        self._recent = []            # marks at the start of recent conversions
        self._suppressed = []        # marks before hyphens the user restored
        self.conversions = 0         # for tests

    # ------------------------------------------------------------------
    # Called from EnyeTextBuffer.do_insert_text, after the insertion.

    def on_typed(self, end_iter, text):
        """``text`` was just typed and ends at ``end_iter``."""
        if self._editing:
            return
        c = text[0]
        # Cheap pre-check: is the character before the typed one a hyphen,
        # or is this punctuation typed after "— "?
        it = end_iter.copy()
        if not it.backward_chars(len(text) + 1):
            return
        prev = it.get_char()
        if prev != '-':
            if not (prev == ' ' and c in _PUNCT):
                return
            it.backward_char()
            if it.get_char() != dialogue.RAYA:
                return
        at = end_iter.copy()
        at.backward_chars(len(text) - 1)          # right after the typed char
        mark = self.buffer.create_mark(None, at, True)
        self._pending.append((mark, 0))
        self._schedule(_PRIORITY)

    def on_undo_done(self):
        """After an undo: conversions that were undone restore a hyphen at
        their start; remember it so it is never converted again."""
        buffer = self.buffer
        for mark in list(self._recent):
            if mark.get_deleted():
                self._recent.remove(mark)
                continue
            it = buffer.get_iter_at_mark(mark)
            if it.get_char() == '-' or (it.get_char() == ' ' and self._dash_after(it)):
                self._recent.remove(mark)
                self._suppressed.append(mark)
        while len(self._suppressed) > _KEEP_MARKS:
            self._drop(self._suppressed.pop(0))

    def stop(self):
        if self._source is not None:
            GLib.source_remove(self._source)
            self._source = None
        for mark, _ in self._pending:
            self._drop(mark)
        for mark in self._recent + self._suppressed:
            self._drop(mark)
        self._pending = []
        self._recent = []
        self._suppressed = []

    # ------------------------------------------------------------------

    @staticmethod
    def _dash_after(it):
        nxt = it.copy()
        nxt.forward_char()
        return nxt.get_char() == '-'

    def _drop(self, mark):
        if not mark.get_deleted():
            self.buffer.delete_mark(mark)

    def _schedule(self, priority, delay_ms=0):
        if self._source is not None:
            return
        if delay_ms:
            self._source = GLib.timeout_add(delay_ms, self._run, priority=priority)
        else:
            self._source = GLib.idle_add(self._run, priority=priority)

    def _run(self):
        self._source = None
        pending, self._pending = self._pending, []
        retry = []
        for mark, tries in pending:
            if mark.get_deleted():
                continue
            if retry:
                # Keep the typing order: a later candidate may depend on an
                # earlier one ("- Hola - " needs the opening raya first).
                retry.append((mark, tries))
                continue
            result = self._check(mark) if self.enabled else False
            if result is None and tries < _MAX_RETRIES:
                retry.append((mark, tries + 1))
            else:
                self._drop(mark)
        if retry:
            self._pending = retry + self._pending
            self._schedule(GLib.PRIORITY_DEFAULT_IDLE, _RETRY_MS)
        elif self._pending:
            self._schedule(_PRIORITY)
        return False

    def _line_ok(self, line_no, text):
        """True if the line may be converted, False if never, None if the
        styling engine has not caught up yet."""
        if '|' in text:
            return False                       # pipe tables
        state = self.markup.known_state(line_no)
        if state is None:
            return None
        return state[0] == engine.M_NORMAL

    def _check(self, mark):
        """Convert at ``mark`` if the rule applies. Returns True/False, or
        None to retry later."""
        buffer = self.buffer
        it = buffer.get_iter_at_mark(mark)
        line_no = it.get_line()
        col = it.get_line_offset()
        start = it.copy()
        start.set_line_offset(0)
        end = it.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        line = buffer.get_slice(start, end, True)
        prev_line = None
        if line_no > 0:
            _, prev_start = buffer.get_iter_at_line(line_no - 1)
            prev_end = prev_start.copy()
            if not prev_end.ends_line():
                prev_end.forward_to_line_end()
            prev_line = buffer.get_slice(prev_start, prev_end, True)
        edit = dialogue.live_edit(line, col, prev_line)
        if edit is None:
            return False
        ok = self._line_ok(line_no, line)
        if ok is None:
            return None
        if not ok:
            return False
        s, e, replacement = edit
        # A hyphen the user restored with undo stays.
        for m in self._suppressed:
            if not m.get_deleted():
                sit = buffer.get_iter_at_mark(m)
                if sit.get_line() == line_no and s <= sit.get_line_offset() <= e - 1:
                    return False
        self._apply(line_no, s, e, replacement)
        return True

    def _apply(self, line_no, s, e, replacement):
        buffer = self.buffer
        self._editing = True
        try:
            with user_action(buffer):
                _, si = buffer.get_iter_at_line_offset(line_no, s)
                _, ei = buffer.get_iter_at_line_offset(line_no, e)
                with buffer._temp_disable_hemingway():
                    buffer.delete(si, ei)
                _, si = buffer.get_iter_at_line_offset(line_no, s)
                if replacement:
                    buffer.insert(si, replacement)
                _, si = buffer.get_iter_at_line_offset(line_no, s)
                self._recent.append(buffer.create_mark(None, si, True))
                while len(self._recent) > _KEEP_MARKS:
                    self._drop(self._recent.pop(0))
            self.conversions += 1
        finally:
            self._editing = False
