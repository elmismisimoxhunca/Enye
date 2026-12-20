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

"""Incremental Markdown styling of a GtkTextBuffer.

Design (see markup_engine for the styling rules):

* For every line we cache its *entry state* (``self.states``) and whether
  it starts a styling unit (``self.ustart``). The lists are spliced on every
  insertion/deletion so that indices always match buffer lines.
* An edit creates a *task*: "restyle from the unit containing the line
  before the edit, at least through the last edited line, then continue
  until the newly computed state matches the cached one". Tasks hold their
  position in GtkTextMarks, so they survive later edits.
* Tasks run on the main thread in an idle handler with a time budget, so
  nothing proportional to the document size ever runs in one go. A typical
  keystroke restyles exactly one line (paragraph). Opening a fenced code
  block at the top of a 1 MB file restyles the rest of the document in
  small slices between frames.
* Only the tags of the affected lines are touched, so GTK only relayouts
  those lines (Apostrophe removed and re-applied every tag of the whole
  document on every keystroke and cursor move).
* There are no worker processes and no pipes: nothing can block the main
  loop waiting for another process.
"""

import collections
import time

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from enye import helpers  # noqa: E402
from enye import markup_engine as engine  # noqa: E402


# Coverage of a line by the engine's tags: {tag_key: ((start, end), ...)}
# with sorted, merged, non-empty intervals in line offsets; _INF stands for
# engine.EOL (up to the start of the next line, terminator included).
_INF = 1 << 40


def _merge(intervals):
    out = []
    for s, e in sorted(intervals):
        if s >= e:
            continue
        if out and s <= out[-1][1]:
            if e > out[-1][1]:
                out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
    return tuple(out)


def _coverage(spans):
    """Coverage of a span tuple (as returned by the engine) or of an
    already computed coverage dict."""
    if isinstance(spans, dict):
        return spans
    acc = {}
    for key, s, e in spans:
        acc.setdefault(key, []).append((s, _INF if e == engine.EOL else e))
    return {key: _merge(v) for key, v in acc.items()}


def _cover_insert(cov, o, n, inherited):
    """Coverage after inserting n characters at offset o; the inserted
    characters carry the tag keys in ``inherited``."""
    out = {}
    for key, ivs in cov.items():
        acc = []
        for s, e in ivs:
            if e <= o:
                acc.append((s, e))
            elif s >= o:
                acc.append((s + n, e if e >= _INF else e + n))
            else:
                acc.append((s, o))
                acc.append((o + n, e if e >= _INF else e + n))
        out[key] = acc
    for key in inherited:
        out.setdefault(key, []).append((o, o + n))
    return {key: m for key, m in ((k, _merge(v)) for k, v in out.items()) if m}


def _cover_delete(cov, a, b):
    """Coverage after deleting the characters at offsets [a, b)."""
    d = b - a

    def move(p):
        if p >= _INF:
            return p
        return p if p <= a else (a if p <= b else p - d)
    out = {}
    for key, ivs in cov.items():
        m = _merge((move(s), move(e)) for s, e in ivs)
        if m:
            out[key] = m
    return out


def _subtract(a, b):
    """Intervals of a not covered by b (both merged and sorted)."""
    out = []
    j = 0
    for s, e in a:
        cur = s
        while j < len(b) and b[j][1] <= cur:
            j += 1
        k = j
        while k < len(b) and b[k][0] < e:
            if b[k][0] > cur:
                out.append((cur, b[k][0]))
            cur = max(cur, b[k][1])
            k += 1
        if cur < e:
            out.append((cur, e))
    return out


class _Task:
    __slots__ = ('start', 'end', 'state')

    def __init__(self, start, end, state=None):
        self.start = start    # GtkTextMark at the start line (left gravity)
        self.end = end        # GtkTextMark: scan at least through this line
        self.state = state    # entry state carried over from a paused scan


class MarkupHandler:
    TAG_NAME_ITALIC = 'italic'
    TAG_NAME_BOLD = 'bold'
    TAG_NAME_BOLD_ITALIC = 'bold_italic'
    TAG_NAME_STRIKETHROUGH = 'strikethrough'
    TAG_NAME_CENTER = 'center'
    TAG_NAME_WRAP_NONE = 'wrap_none'
    TAG_NAME_PLAIN_TEXT = 'plain_text'
    TAG_NAME_GRAY_TEXT = 'gray_text'
    TAG_NAME_LINK_COLOR_TEXT = 'link_color_text'
    TAG_NAME_CODE_TEXT = 'code_text'
    TAG_NAME_CODE_BLOCK = 'code_block'
    TAG_NAME_UNFOCUSED_TEXT = 'unfocused_text'
    TAG_NAME_MARGIN_INDENT = 'margin_indent'

    # Time budget for one slice of restyling work on the main thread.
    # Tests may lower it to exercise pausing/resuming at every unit.
    BUDGET_S = 0.004
    # Priority of the first slice after an edit. It must run before
    # GtkTextView's first_validate_callback (GTK_PRIORITY_RESIZE - 2 =
    # G_PRIORITY_HIGH_IDLE + 8), which re-wraps the invalid paragraphs on
    # screen, and before layout and paint (GDK_PRIORITY_REDRAW =
    # G_PRIORITY_HIGH_IDLE + 20). Otherwise GTK shapes the edited paragraph
    # with stale tags, the slice changes them, and GTK shapes it again.
    PRIORITY_EDIT = GLib.PRIORITY_HIGH_IDLE
    # Priority of follow-up slices: after painting, so long rescans never
    # delay frames or input.
    PRIORITY_BACKGROUND = GLib.PRIORITY_DEFAULT_IDLE

    def __init__(self, textview):
        self.textview = textview
        self.text_buffer = self.textview.get_buffer()
        buffer = self.text_buffer

        # Tags (same appearance as Apostrophe).
        self.tag_italic = buffer.create_tag(self.TAG_NAME_ITALIC,
                                            weight=Pango.Weight.NORMAL,
                                            style=Pango.Style.ITALIC)
        self.tag_bold = buffer.create_tag(self.TAG_NAME_BOLD,
                                          weight=Pango.Weight.BOLD,
                                          style=Pango.Style.NORMAL)
        self.tag_bold_italic = buffer.create_tag(self.TAG_NAME_BOLD_ITALIC,
                                                 weight=Pango.Weight.BOLD,
                                                 style=Pango.Style.ITALIC)
        self.tag_strikethrough = buffer.create_tag(self.TAG_NAME_STRIKETHROUGH,
                                                   strikethrough=True)
        self.tag_center = buffer.create_tag(self.TAG_NAME_CENTER,
                                            justification=Gtk.Justification.CENTER)
        self.tag_wrap_none = buffer.create_tag(self.TAG_NAME_WRAP_NONE,
                                               wrap_mode=Gtk.WrapMode.NONE,
                                               pixels_above_lines=0,
                                               pixels_below_lines=0)
        self.tag_plain_text = buffer.create_tag(self.TAG_NAME_PLAIN_TEXT,
                                                weight=Pango.Weight.NORMAL,
                                                style=Pango.Style.NORMAL,
                                                strikethrough=False,
                                                justification=Gtk.Justification.LEFT)
        self.tag_gray_text = buffer.create_tag(self.TAG_NAME_GRAY_TEXT,
                                               foreground='gray',
                                               weight=Pango.Weight.NORMAL,
                                               style=Pango.Style.NORMAL)
        self.tag_link_color_text = buffer.create_tag(self.TAG_NAME_LINK_COLOR_TEXT,
                                                     foreground='lightblue',
                                                     weight=Pango.Weight.NORMAL,
                                                     style=Pango.Style.ITALIC)
        self.tag_code_text = buffer.create_tag(self.TAG_NAME_CODE_TEXT,
                                               weight=Pango.Weight.NORMAL,
                                               style=Pango.Style.NORMAL,
                                               strikethrough=False)
        self.tag_code_block = buffer.create_tag(self.TAG_NAME_CODE_BLOCK,
                                                weight=Pango.Weight.NORMAL,
                                                style=Pango.Style.NORMAL,
                                                strikethrough=False,
                                                indent=self.get_margin_indent(0, 1)[1])
        # Focus mode. Colour only: a tag that sets weight/style forces GTK
        # to re-wrap every paragraph it touches, and this one covers the
        # whole document. (Apostrophe also reset weight/style here; Enye
        # keeps bold text bold, just grayed out, outside the focused
        # sentence.)
        self.tag_unfocused_text = buffer.create_tag(self.TAG_NAME_UNFOCUSED_TEXT,
                                                    foreground='gray')

        self._fixed_tags = {
            engine.T_ITALIC: self.tag_italic,
            engine.T_BOLD: self.tag_bold,
            engine.T_BOLD_ITALIC: self.tag_bold_italic,
            engine.T_STRIKE: self.tag_strikethrough,
            engine.T_CENTER: self.tag_center,
            engine.T_WRAP_NONE: self.tag_wrap_none,
            engine.T_GRAY: self.tag_gray_text,
            engine.T_LINK: self.tag_link_color_text,
            engine.T_CODE: self.tag_code_text,
            engine.T_CODE_BLOCK: self.tag_code_block,
        }
        # Every tag the engine may apply; all of them are cleared from a
        # line whose tags are unknown before it is restyled.
        self._markup_tags = list(self._fixed_tags.values())
        self._key_of_tag = {tag: key for key, tag in self._fixed_tags.items()}

        # Kept for compatibility with code that looks tags up by name.
        self.tags_markup = {name: (lambda args, t=tag: t)
                            for name, tag in self._fixed_tags.items()}
        self.tags_markup[self.TAG_NAME_PLAIN_TEXT] = lambda args: self.tag_plain_text
        self.tags_markup[self.TAG_NAME_MARGIN_INDENT] = \
            lambda args: self.get_margin_indent_tag(*args)

        # Margin and indents.
        # A baseline margin is set to allow negative offsets for formatting
        # headers, lists, etc.
        self.tags_margins_indents = {}
        self.baseline_margin = 0
        self.char_width = 0
        self.update_margins_indents()

        # Style.
        self.on_style_updated()

        # Incremental state.
        self.states = [engine.START]
        self.ustart = [True]
        # Spans currently applied to each line (tuple), or None when the
        # line's tags are unknown (edited text may have inherited tags from
        # its neighbours). Lines whose new spans equal the cached ones are
        # not touched at all: any tag call makes GTK re-layout the line.
        self.spans = [()]
        self._tasks = []
        self._op_stack = []
        self._idle_id = None
        self._stopped = False

        # Focus mode.
        self._focus_start = None
        self._focus_end = None
        self._focus_active = False
        self._focus_idle_id = None

        # Statistics for tests and the stall recorder.
        self.stats = {'units': 0, 'slices': 0, 'resyncs': 0,
                      'lines_tagged': 0, 'busy_s': 0.0, 'max_slice_s': 0.0}
        # Durations of the most recent styling slices (seconds).
        self.slice_times = collections.deque(maxlen=20000)

        self._handlers = [
            buffer.connect('insert-text', self._on_insert_before),
            buffer.connect_after('insert-text', self._on_insert_after),
            buffer.connect('delete-range', self._on_delete_before),
            buffer.connect_after('delete-range', self._on_delete_after),
        ]

        if buffer.get_char_count() or buffer.get_line_count() != 1:
            self._resync()

    # ------------------------------------------------------------------
    # Appearance

    def on_style_updated(self, *_):
        style_context = self.textview.get_style_context()
        (found, color) = style_context.lookup_color('code_bg_color')
        if not found:
            (_, color) = style_context.lookup_color('background_color')
        self.tag_code_text.set_property("background", color.to_string())
        self.tag_code_block.set_property(
            "paragraph-background", color.to_string())
        (found, color) = style_context.lookup_color('link_fg_color')
        if not found:
            (_, color) = style_context.lookup_color('lightblue')
        self.tag_link_color_text.set_property("foreground", color.to_string())

    # Margin and indent are cumulative. They differ in two ways:
    # * Margin is always in the beginning,
    # which means it effectively only affects the first line
    # of multi-line text. Indent is applied to every line.
    # * Margin level can be negative, as a baseline margin exists
    # from which it can be subtracted.
    # Indent is always positive, or 0.
    def get_margin_indent_tag(self, margin_level, indent_level):
        level = (margin_level, indent_level)
        tag = self.tags_margins_indents.get(level)
        if tag is None:
            margin, indent = self.get_margin_indent(margin_level, indent_level)
            tag = self.text_buffer.create_tag(
                "margin_indent_{}_{}".format(margin_level, indent_level),
                left_margin=margin, indent=indent)
            self.tags_margins_indents[level] = tag
            self._markup_tags.append(tag)
            self._key_of_tag[tag] = ('margin', margin_level, indent_level)
        return tag

    def get_margin_indent(self, margin_level, indent_level,
                          baseline_margin=None, char_width=None):
        if baseline_margin is None:
            baseline_margin = self.textview.get_left_margin()
        if char_width is None:
            char_width = helpers.get_char_width(self.textview)
        margin = max(baseline_margin + char_width * margin_level, 0)
        indent = char_width * indent_level
        return margin, indent

    def update_margins_indents(self):
        baseline_margin = self.textview.get_left_margin()
        char_width = helpers.get_char_width(self.textview)

        # Bail out if neither the baseline margin nor character width change
        if baseline_margin == self.baseline_margin and char_width == self.char_width:
            return
        self.baseline_margin = baseline_margin
        self.char_width = char_width

        # Adjust tab size
        tab_array = Pango.TabArray.new(1, True)
        tab_array.set_tab(0, Pango.TabAlign.LEFT, 4 * char_width)
        self.textview.set_tabs(tab_array)

        # Adjust margins and indents
        for level, tag in self.tags_margins_indents.items():
            margin, indent = self.get_margin_indent(
                *level, baseline_margin, char_width)
            tag.set_properties(left_margin=margin, indent=indent)
        self.tag_code_block.set_property(
            'indent', self.get_margin_indent(0, 1, baseline_margin, char_width)[1])

    def _tag_for(self, key):
        tag = self._fixed_tags.get(key)
        if tag is None:
            tag = self.get_margin_indent_tag(key[1], key[2])
        return tag

    # ------------------------------------------------------------------
    # Public API (kept compatible with Apostrophe's MarkupHandler)

    def apply(self):
        """Bring styling and focus mode up to date.

        Cheap: styling is already maintained incrementally, so this only
        refreshes focus mode and makes sure pending work is scheduled."""
        if self._stopped:
            return
        self.update_focus()
        if self._tasks:
            self._schedule(self.PRIORITY_EDIT)

    def stop(self, *_):
        if self._stopped:
            return
        self._stopped = True
        if self._idle_id is not None:
            GLib.source_remove(self._idle_id)
            self._idle_id = None
        if self._focus_idle_id is not None:
            GLib.source_remove(self._focus_idle_id)
            self._focus_idle_id = None
        for handler in self._handlers:
            if self.text_buffer.handler_is_connected(handler):
                self.text_buffer.disconnect(handler)
        self._handlers = []
        for task in self._tasks:
            self._delete_task_marks(task)
        self._tasks = []
        # Per-line caches: not needed any more (a closed window may stay
        # alive in reference cycles).
        self.states = [engine.START]
        self.ustart = [True]
        self.spans = [()]
        self.slice_times.clear()

    def is_idle(self):
        """True when every line is styled for the current text."""
        return not self._tasks

    # Lines known_state() may walk to compute a state the restyle has not
    # reached yet: one get_slice of the region plus about 1.5 µs a line, so
    # 2000 lines stay around 3 ms. Further behind, it answers None and the
    # caller retries once the restyle has caught up: no main-thread work in
    # proportion to the document (a whole 1 MB novel would be ~75 ms).
    KNOWN_STATE_MAX_LINES = 2000

    def known_state(self, line):
        """The entry state of ``line`` for the current text, or None if it
        cannot be had (the line is the second line of a setext header, or
        the pending restyle is too far behind).

        Lines before the first pending restyle have valid cached states;
        from there the state is advanced with the engine's light block-state
        transition (enye.dialogue.advance_state)."""
        states = self.states
        n = len(states)
        if self._stopped or line >= n:
            return None
        first = n
        for task in self._tasks:
            first = min(first, self._line_of_mark(task.start))
        if line < first and states[line] is not None and self.ustart[line] is True:
            return states[line]
        k = min(line, first)
        floor = max(0, line - self.KNOWN_STATE_MAX_LINES)
        while k > floor and (states[k] is None or self.ustart[k] is not True):
            k -= 1
        if k > 0 and (states[k] is None or self.ustart[k] is not True):
            return None
        state = states[k] if states[k] is not None else engine.START
        from enye.dialogue import advance_state
        buffer = self.text_buffer
        _, start = buffer.get_iter_at_line(k)
        if line + 1 < n:
            _, end = buffer.get_iter_at_line(line + 1)
            if not end.ends_line():
                end.forward_to_line_end()
        else:
            end = buffer.get_end_iter()
        lines = engine.split_lines(buffer.get_slice(start, end, True))
        i = 0
        target = line - k
        while i < target:
            nxt = lines[i + 1] if i + 1 < len(lines) else None
            step, state = advance_state(state, k + i, lines[i], nxt)
            i += step
        return state if i == target else None

    def flush(self):
        """Finish all pending styling synchronously (tests, export)."""
        while self._tasks:
            self._run(deadline=None)

    # ------------------------------------------------------------------
    # Tracking edits

    def _on_insert_before(self, buffer, location, text, _length):
        self._op_stack.append((location.get_line(),
                               engine.count_line_breaks(text),
                               buffer.get_char_count() == 0))

    def _on_insert_after(self, buffer, location, text, _length):
        if not self._op_stack:
            self._resync()
            return
        line, breaks, was_empty = self._op_stack.pop()
        if self._stopped:
            return
        delta = buffer.get_line_count() - len(self.states)
        if delta != breaks or line + breaks >= buffer.get_line_count():
            # Could not account for the edit exactly (e.g. a "\r" followed
            # by an inserted "\n" merges into one line break, or a buffer
            # subclass changed the text). Restyle everything, in slices.
            self._resync()
            return
        # Text inserted into an empty buffer (loading a file) has no tags.
        known = () if was_empty else None
        if delta:
            self.states[line + 1:line + 1] = [None] * delta
            self.ustart[line + 1:line + 1] = [None] * delta
            self.spans[line + 1:line + 1] = [known] * delta
            self.spans[line] = known
        elif was_empty or self.spans[line] is None:
            self.spans[line] = known
        else:
            # Typing inside a line: the tags now in the buffer are the old
            # ones shifted, plus whatever the inserted characters inherited
            # from the toggles around them. Track that exactly, so the
            # restyle only touches tags that really change (usually none).
            n = len(text)
            start = location.copy()
            start.backward_chars(n)
            # has_tag(), not get_tags(): PyGObject 3.50 leaks 48 bytes for
            # every empty list returned (plain text: most keystrokes).
            inherited = [key for tag, key in self._key_of_tag.items()
                         if start.has_tag(tag)]
            self.spans[line] = _cover_insert(
                _coverage(self.spans[line]), start.get_line_offset(), n,
                inherited)
        if self._focus_active:
            self._unfocus_lines(line, line + delta)
        self._add_task(line, line + delta)

    def _on_delete_before(self, buffer, start, end):
        self._op_stack.append((start.get_line(), end.get_line(),
                               start.get_line_offset(), end.get_line_offset()))

    def _on_delete_after(self, buffer, start, end):
        if not self._op_stack:
            self._resync()
            return
        first, last, a, b = self._op_stack.pop()
        if self._stopped:
            return
        delta = len(self.states) - buffer.get_line_count()
        if delta != last - first or first >= buffer.get_line_count():
            self._resync()
            return
        if delta:
            del self.states[first + 1:first + 1 + delta]
            del self.ustart[first + 1:first + 1 + delta]
            del self.spans[first + 1:first + 1 + delta]
            self.spans[first] = None if buffer.get_char_count() else ()
        elif not buffer.get_char_count():
            self.spans[first] = ()
        elif self.spans[first] is not None:
            # Deleting inside a line keeps the tags of the other characters.
            self.spans[first] = _cover_delete(
                _coverage(self.spans[first]), a, b)
        self._add_task(first, first)

    def _resync(self):
        """Forget everything and restyle the whole document (in slices)."""
        if self._stopped:
            return
        self.stats['resyncs'] += 1
        n = self.text_buffer.get_line_count()
        self.states = [None] * n
        self.ustart = [None] * n
        self.spans = [None] * n
        self.states[0] = engine.START
        self.ustart[0] = True
        for task in self._tasks:
            self._delete_task_marks(task)
        self._tasks = []
        buffer = self.text_buffer
        start = buffer.create_mark(None, buffer.get_start_iter(), True)
        end = buffer.create_mark(None, buffer.get_end_iter(), True)
        self._tasks.append(_Task(start, end, engine.START))
        if self._focus_active:
            self._unfocus_lines(0, n - 1)
        self._schedule(self.PRIORITY_EDIT)

    def _add_task(self, first, last):
        buffer = self.text_buffer
        # A unit's styling depends on the line after it (a setext underline,
        # or the blank line a thematic break needs), so an edit on line L can
        # change the unit that starts on L - 1: restyle from there.
        # _run_task walks further back to the start of that line's unit.
        first = max(0, first - 1)
        _, start_iter = buffer.get_iter_at_line(first)
        _, end_iter = buffer.get_iter_at_line(last)
        start = buffer.create_mark(None, start_iter, True)
        end = buffer.create_mark(None, end_iter, True)
        self._tasks.append(_Task(start, end))
        self._schedule(self.PRIORITY_EDIT)

    def _delete_task_marks(self, task):
        buffer = self.text_buffer
        if not task.start.get_deleted():
            buffer.delete_mark(task.start)
        if not task.end.get_deleted():
            buffer.delete_mark(task.end)

    # ------------------------------------------------------------------
    # Running tasks

    def _schedule(self, priority):
        if self._idle_id is None and not self._stopped:
            self._idle_id = GLib.idle_add(self._on_idle, priority=priority)

    def _on_idle(self):
        self._idle_id = None
        if self._stopped:
            return False
        budget = self.BUDGET_S
        t0 = time.perf_counter()
        self._run(deadline=t0 + budget if budget is not None else None)
        dt = time.perf_counter() - t0
        self.stats['busy_s'] += dt
        if dt > self.stats['max_slice_s']:
            self.stats['max_slice_s'] = dt
        self.slice_times.append(dt)
        if self._tasks:
            self._schedule(self.PRIORITY_BACKGROUND)
        return False

    def _run(self, deadline):
        """Run tasks, newest first, until done or out of time."""
        self.stats['slices'] += 1
        while self._tasks:
            task = self._tasks[-1]
            finished = self._run_task(task, deadline)
            if finished:
                if task in self._tasks:
                    self._tasks.remove(task)
                self._delete_task_marks(task)
            if deadline is not None and time.perf_counter() >= deadline:
                return

    def _line_of_mark(self, mark):
        return self.text_buffer.get_iter_at_mark(mark).get_line()

    def _line_text(self, line):
        buffer = self.text_buffer
        _, start = buffer.get_iter_at_line(line)
        end = start.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        return buffer.get_slice(start, end, True)

    def _run_task(self, task, deadline):
        """Restyle units starting at the task position.

        Returns True when the task is complete."""
        states = self.states
        ustart = self.ustart
        start_iter = self.text_buffer.get_iter_at_mark(task.start)
        line = start_iter.get_line()
        carried = task.state
        if carried is not None and not start_iter.starts_line():
            # An edit removed the line start we paused at. That edit has its
            # own (newer) task, which runs first and absorbs this one; if we
            # get here anyway, fall back to the cached states.
            carried = None
        if carried is None:
            # Walk back to a line whose entry state is known and that starts
            # a unit. Lines before an edit keep valid cached states, so this
            # only moves when several edits happened before the task ran.
            while line > 0 and (ustart[line] is not True or states[line] is None):
                line -= 1
        state = carried if carried is not None else states[line]
        if state is None:  # only possible at line 0
            state = engine.START

        end_line = self._line_of_mark(task.end)
        n_lines = len(states)
        text = self._line_text(line)
        next_text = self._line_text(line + 1) if line + 1 < n_lines else None
        first = True

        while True:
            # Absorb other tasks that start inside what we are about to do.
            if len(self._tasks) > 1:
                end_line = self._absorb(task, line, end_line)

            if not first:
                # Converged: the rest of the document is styled for a state
                # identical to the one we would compute.
                if (line > end_line and ustart[line] is True
                        and states[line] == state):
                    return True
            first = False

            if (line + 1 < n_lines and next_text is not None
                    and engine.SETEXT_UNDERLINE.match(next_text) is not None):
                after_text = self._line_text(line + 2) if line + 2 < n_lines else None
            else:
                after_text = None

            k, spans, next_state = engine.style_unit(state, line, text, next_text)
            self._apply_unit(line, k, spans, text if k == 1 else None)
            states[line] = state
            ustart[line] = True
            if k == 2:
                states[line + 1] = None
                ustart[line + 1] = False
            self.stats['units'] += 1

            line += k
            state = next_state
            if line >= n_lines:
                return True
            if k == 1:
                text = next_text
                next_text = self._line_text(line + 1) if line + 1 < n_lines else None
            else:
                text = after_text
                next_text = self._line_text(line + 1) if line + 1 < n_lines else None

            if deadline is not None and time.perf_counter() >= deadline:
                # Pause: remember where we are. The state there goes into the
                # line caches rather than the task, so that if a newer task
                # restyles across this line first (e.g. makes it the
                # underline of a setext header), resuming starts from that
                # newer result instead of a stale carried state.
                buffer = self.text_buffer
                _, it = buffer.get_iter_at_line(line)
                buffer.move_mark(task.start, it)
                states[line] = state
                ustart[line] = True
                task.state = None
                if end_line < line:
                    buffer.move_mark(task.end, it)
                return False

    def _absorb(self, task, line, end_line):
        """Merge other tasks whose start line is <= line into ``task``."""
        for other in list(self._tasks):
            if other is task:
                continue
            other_start = self._line_of_mark(other.start)
            task_start = self._line_of_mark(task.start)
            if task_start <= other_start <= line:
                end_line = max(end_line, self._line_of_mark(other.end))
                self._tasks.remove(other)
                self._delete_task_marks(other)
        if end_line != self._line_of_mark(task.end):
            _, it = self.text_buffer.get_iter_at_line(end_line)
            self.text_buffer.move_mark(task.end, it)
        return end_line

    def _apply_unit(self, line, k, spans, text):
        buffer = self.text_buffer
        cache = self.spans
        n_lines = len(cache)
        for i in range(k):
            ln = line + i
            new = tuple(spans[i])
            old = cache[ln]
            if old == new:
                continue  # unchanged: no buffer call, no relayout
            _, start = buffer.get_iter_at_line(ln)
            if ln + 1 < n_lines:
                _, end = buffer.get_iter_at_line(ln + 1)
            else:
                end = buffer.get_end_iter()
            if old is None:
                # Unknown tags (edited line): clear all of ours, including
                # on the line terminator.
                if not start.equal(end):
                    for tag in self._markup_tags:
                        buffer.remove_tag(tag, start, end)
                for key, s, e in new:
                    tag = self._tag_for(key)
                    _, s_iter = buffer.get_iter_at_line_offset(ln, s)
                    if e == engine.EOL:
                        e_iter = end
                    else:
                        _, e_iter = buffer.get_iter_at_line_offset(ln, e)
                    buffer.apply_tag(tag, s_iter, e_iter)
            else:
                # Known tags: change only what differs. Every tag call on a
                # size-affecting tag makes GTK re-wrap the paragraph.
                have = _coverage(old)
                want = _coverage(new)
                changed = False
                for key in set(have) | set(want):
                    h = have.get(key, ())
                    w = want.get(key, ())
                    if h == w:
                        continue
                    tag = self._tag_for(key)
                    for s, e in _subtract(h, w):
                        buffer.remove_tag(tag, *self._span_iters(ln, s, e, end))
                    for s, e in _subtract(w, h):
                        buffer.apply_tag(tag, *self._span_iters(ln, s, e, end))
                    changed = True
                if not changed:
                    cache[ln] = new
                    continue
            cache[ln] = new
            self.stats['lines_tagged'] += 1

    def _span_iters(self, ln, s, e, line_end):
        buffer = self.text_buffer
        _, s_iter = buffer.get_iter_at_line_offset(ln, s)
        if e >= _INF:
            return s_iter, line_end
        _, e_iter = buffer.get_iter_at_line_offset(ln, e)
        return s_iter, e_iter

    # ------------------------------------------------------------------
    # Focus mode: everything but the current sentence is grayed out.
    # Only the old and the new sentence are touched on each update.

    def set_focus_mode(self, active):
        buffer = self.text_buffer
        start, end = buffer.get_bounds()
        if active and not self._focus_active:
            self._focus_active = True
            buffer.apply_tag(self.tag_unfocused_text, start, end)
            self._focus_start = self._focus_end = None
            self.update_focus()
        elif not active and self._focus_active:
            self._focus_active = False
            buffer.remove_tag(self.tag_unfocused_text, start, end)
            self._clear_focus_marks()

    def _clear_focus_marks(self):
        buffer = self.text_buffer
        for mark in (self._focus_start, self._focus_end):
            if mark is not None and not mark.get_deleted():
                buffer.delete_mark(mark)
        self._focus_start = self._focus_end = None

    def _unfocus_lines(self, first, last):
        buffer = self.text_buffer
        _, start = buffer.get_iter_at_line(first)
        _, end = buffer.get_iter_at_line(last)
        if not end.ends_line():
            end.forward_to_line_end()
        buffer.apply_tag(self.tag_unfocused_text, start, end)
        # The current sentence may now be grayed out: refresh it once the
        # edit (and any follow-up edits in the same main loop iteration)
        # is complete.
        if self._focus_idle_id is None:
            self._focus_idle_id = GLib.idle_add(self._idle_update_focus,
                                                priority=self.PRIORITY_EDIT)

    def _idle_update_focus(self):
        self._focus_idle_id = None
        self.update_focus(force=True)
        return False

    def update_focus(self, force=False):
        if not self._focus_active or self._stopped:
            return
        buffer = self.text_buffer
        start, end = buffer.get_current_sentence_bounds()
        if self._focus_start is not None and not force:
            old_start = buffer.get_iter_at_mark(self._focus_start)
            old_end = buffer.get_iter_at_mark(self._focus_end)
            if old_start.equal(start) and old_end.equal(end):
                return
        if self._focus_start is not None:
            old_start = buffer.get_iter_at_mark(self._focus_start)
            old_end = buffer.get_iter_at_mark(self._focus_end)
            buffer.apply_tag(self.tag_unfocused_text, old_start, old_end)
            buffer.move_mark(self._focus_start, start)
            buffer.move_mark(self._focus_end, end)
        else:
            self._focus_start = buffer.create_mark(None, start, True)
            self._focus_end = buffer.create_mark(None, end, False)
        buffer.remove_tag(self.tag_unfocused_text, start, end)
