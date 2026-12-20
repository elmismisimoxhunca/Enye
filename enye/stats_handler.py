from gettext import gettext as _
from gettext import ngettext

from gi.repository import Gio, GLib, Gtk

from enye.settings import Settings
from enye.stats_counter import StatsCounter

# The document is recounted once the text has been quiet for this long
# (milliseconds), so the count is exact shortly after typing stops, and
# during a long burst of typing at most every DOCUMENT_BURST_INTERVAL, so
# it keeps moving without recounting on every keystroke.  Counting itself
# happens on a worker thread; see stats_counter.py.  Small documents
# count in a few milliseconds, so they can wait less.
DOCUMENT_QUIET = 150
DOCUMENT_QUIET_SMALL = 50
SMALL_DOCUMENT = 200000
DOCUMENT_BURST_INTERVAL = 1000
SELECTION_DELAY = 100
# After the text stops changing for this long, the whole text is read once
# more and sent to the worker, as a safety net for the incremental updates.
RESYNC_DELAY = 1500
# Showing a new count is not free: a label whose text changes makes GTK
# re-measure and re-allocate the whole window (1.5-3 ms of main-thread time
# per keystroke on a long document, tests/perf). While the user types, the
# label is therefore refreshed when typing pauses for LABEL_PAUSE ms, and at
# least every LABEL_MAX ms during continuous typing. Counting itself keeps
# its own cadence on the worker thread.
LABEL_PAUSE = 300
LABEL_MAX = 2000
# Edits further apart than this (characters) are sent separately.
DIRTY_GAP = 4096
# A change covering more than this fraction of the document is sent whole.
WHOLE_TEXT_FRACTION = 0.5


class StatsHandler:
    """Shows a default statistic on the stats button,
    and allows the user to toggle which one."""

    # Must match the order/index defined in gschema.xml
    CHARACTERS = 0
    WORDS = 1
    SENTENCES = 2
    PARAGRAPHS = 3
    READ_TIME = 4

    def __init__(self, stats_button, stats_button_short, text_view):
        super().__init__()

        self.stats_button = stats_button
        self.stats_button_short = stats_button_short
        
        self._destroy_id = self.stats_button.connect("destroy", self.on_destroy)

        self.text_view = text_view
        self.buffer = text_view.get_buffer()

        self.characters = 0
        self.words = 0
        self.sentences = 0
        self.paragraphs = 0
        self.read_time = (0, 0, 0)

        self.selected_characters = 0
        self.selected_words = 0
        self.selected_sentences = 0
        self.selected_paragraphs = 0
        self.selected_read_time = (0, 0, 0)

        self.settings = Settings.new()

        self.stats_counter = StatsCounter(self.update_stats,
                                          self.update_selection_stats,
                                          self._on_counter_desync)

        # What changed since the worker's copy of the text was last updated:
        # the first _dirty_start characters and the last _dirty_suffix
        # characters are untouched.  None when nothing changed.
        self._dirty_start = None
        self._dirty_suffix = None
        # True when get_text() doesn't return every character of the buffer
        # (invisible text, embedded widgets or images): offsets into the
        # buffer then don't index the text, so it is always read whole.
        self._whole_text_only = False
        self._changed_since_resync = False

        self._document_timer = None
        self._selection_timer = None
        self._resync_timer = None
        self._destroyed = False
        self._had_selection = False
        self._last_change = 0
        self._label_timer = None
        self._label_shown_at = 0
        self._burst_start = 0

        self._handler_ids = [
            self.buffer.connect("insert-text", self.on_insert_text),
            self.buffer.connect("delete-range", self.on_delete_range),
            self.buffer.connect("changed", self.on_text_changed),
            # we don't have a better way to check when a selection changes
            # size so we listen to the cursor position and then check if
            # there's a selection
            self.buffer.connect("notify::cursor-position",
                                self.on_text_selected),
        ]

        self._send_whole_text()
        self.stats_counter.count_document()

        self.popover = Gtk.PopoverMenu.new_from_model(Gio.Menu())
        self.popover.set_halign(Gtk.Align.END)
        self.popover.set_margin_end(6)
        self.popover.set_margin_bottom(6)
        self.popover.set_has_arrow(False)
        self.stats_button.set_popover(self.popover)
        self._popover_closed_id = self.popover.connect('closed', self.on_popover_closed)

        self.stats_button.set_direction(Gtk.ArrowType.UP)
        self.stats_button.set_create_popup_func(self.on_stats_button_clicked)

        self.popover_short = Gtk.PopoverMenu.new_from_model(Gio.Menu())
        self.popover_short.set_halign(Gtk.Align.END)
        self.popover_short.set_margin_end(6)
        self.popover_short.set_margin_bottom(6)
        self.popover_short.set_has_arrow(False)
        self.stats_button_short.set_popover(self.popover_short)
        self._popover_short_closed_id = self.popover_short.connect('closed', self.on_popover_closed)

        self.stats_button_short.set_direction(Gtk.ArrowType.UP)
        self.stats_button_short.set_create_popup_func(self.on_stats_button_short_clicked)

        self.update_default_stat()

    def on_stats_button_clicked(self, *args, **kwargs):
        menu = Gio.Menu()
        stats = self.settings.props.settings_schema.get_key(
            "stat-default").get_range()[1]
        for i, stat in enumerate(stats):
            menu_item = Gio.MenuItem.new(self.get_text_for_stat(i), None)
            menu_item.set_action_and_target_value(
                "app.stat_default", GLib.Variant.new_string(stat))
            menu.append_item(menu_item)

        self.popover.set_menu_model(menu)

    def on_stats_button_short_clicked(self, *args, **kwargs):
        menu = Gio.Menu()
        stats = self.settings.props.settings_schema.get_key(
            "stat-default").get_range()[1]
        for i, stat in enumerate(stats):
            menu_item = Gio.MenuItem.new(self.get_text_for_stat(i), None)
            menu.append_item(menu_item)

        self.popover_short.set_menu_model(menu)

    def on_popover_closed(self, _popover):
        self.text_view.grab_focus()

    # -- Following the buffer ------------------------------------------------
    #
    # Everything here runs on the main thread for every keystroke, so it
    # only records offsets and (re)arms timers.  The text itself is read
    # when a timer fires, and only the part that changed.

    def on_insert_text(self, buf, location, _text, _length):
        offset = location.get_offset()
        self._mark_dirty(offset, offset, buf.get_char_count())

    def on_delete_range(self, buf, start, end):
        self._mark_dirty(start.get_offset(), end.get_offset(),
                         buf.get_char_count())

    def _mark_dirty(self, start, end, length):
        """Record that buffer characters start to end (offsets before the
        change, in a buffer of the given length) are about to change."""
        if self._dirty_start is not None:
            dirty_end = length - self._dirty_suffix
            if (start > dirty_end + DIRTY_GAP
                    or end < self._dirty_start - DIRTY_GAP):
                # An edit far from the previous ones (the cursor jumped):
                # send what changed so far now, while it is small, rather
                # than everything in between later.
                self._send_changes()
        suffix = length - end
        if self._dirty_start is None:
            self._dirty_start = start
            self._dirty_suffix = suffix
        else:
            self._dirty_start = min(self._dirty_start, start)
            self._dirty_suffix = min(self._dirty_suffix, suffix)

    def on_text_changed(self, _buf):
        # Per keystroke only a timestamp; the timers below check it when
        # they fire and wait longer if typing went on.
        now = GLib.get_monotonic_time() // 1000
        self._last_change = now
        self._changed_since_resync = True
        if self._document_timer is None:
            self._burst_start = now
            self._document_timer = GLib.timeout_add(
                self._document_quiet(), self._on_document_timer)
        if self._resync_timer is None:
            self._resync_timer = GLib.timeout_add(RESYNC_DELAY,
                                                  self._on_resync_timer)

    def _document_quiet(self):
        if self.buffer.get_char_count() < SMALL_DOCUMENT:
            return DOCUMENT_QUIET_SMALL
        return DOCUMENT_QUIET

    def on_text_selected(self, buf, *args):
        if buf.get_has_selection():
            self._had_selection = True
            if self._selection_timer is None:
                self._selection_timer = GLib.timeout_add(
                    SELECTION_DELAY, self._on_selection_timer)
        else:
            if self._selection_timer is not None:
                GLib.source_remove(self._selection_timer)
                self._selection_timer = None
            # The label only changes when a selection goes away, not on
            # every cursor move.
            if self._had_selection:
                self._had_selection = False
                self.update_default_stat()

    def _send_changes(self):
        """Bring the worker's copy of the text up to date."""
        if self._dirty_start is None:
            return
        buf = self.buffer
        length = buf.get_char_count()
        start = self._dirty_start
        suffix = self._dirty_suffix
        end = length - suffix
        self._dirty_start = self._dirty_suffix = None
        if (self._whole_text_only or start > end
                or end - start > length * WHOLE_TEXT_FRACTION):
            self._send_whole_text()
            return
        middle = buf.get_text(buf.get_iter_at_offset(start),
                              buf.get_iter_at_offset(end), False)
        self.stats_counter.update_text(start, middle, suffix, length)

    def _send_whole_text(self):
        buf = self.buffer
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        self._whole_text_only = len(text) != buf.get_char_count()
        self._dirty_start = self._dirty_suffix = None
        self.stats_counter.set_text(text)

    def _on_document_timer(self):
        now = GLib.get_monotonic_time() // 1000
        quiet_at = self._last_change + self._document_quiet()
        burst_end = self._burst_start + DOCUMENT_BURST_INTERVAL
        if now < quiet_at and now < burst_end:
            # Still typing: wait for a pause, or for the burst interval.
            self._document_timer = GLib.timeout_add(
                min(quiet_at, burst_end) - now, self._on_document_timer)
            return GLib.SOURCE_REMOVE
        self._document_timer = None
        self._send_changes()
        self.stats_counter.count_document()
        return GLib.SOURCE_REMOVE

    def _on_selection_timer(self):
        self._selection_timer = None
        buf = self.buffer
        if not buf.get_has_selection():
            return GLib.SOURCE_REMOVE
        start, end = buf.get_selection_bounds()
        if self._whole_text_only:
            self.stats_counter.count_selection_text(
                buf.get_text(start, end, False))
        else:
            self._send_changes()
            self.stats_counter.count_selection(start.get_offset(),
                                               end.get_offset())
        return GLib.SOURCE_REMOVE

    def _on_resync_timer(self):
        """Typing paused: send the whole text once, so that even an update
        the incremental path missed can't leave the counts wrong.  (The
        worker doesn't recount when the text is what it already has.)"""
        now = GLib.get_monotonic_time() // 1000
        if now < self._last_change + RESYNC_DELAY:
            self._resync_timer = GLib.timeout_add(
                self._last_change + RESYNC_DELAY - now,
                self._on_resync_timer)
            return GLib.SOURCE_REMOVE
        self._resync_timer = None
        if self._changed_since_resync:
            self._changed_since_resync = False
            self._send_whole_text()
            self.stats_counter.count_document()
        return GLib.SOURCE_REMOVE

    def _on_counter_desync(self):
        self._send_whole_text()
        self.stats_counter.count_document()

    def get_text_for_stat(self, stat):
        if stat == self.CHARACTERS:
            if self.text_view.get_buffer().get_has_selection():
                return _("{:n} of {:n} Characters").format(self.selected_characters, self.characters)
            else:
                return ngettext("{:n} Character", "{:n} Characters", self.characters).format(self.characters)
        elif stat == self.WORDS:
            if self.text_view.get_buffer().get_has_selection():
                return _("{:n} of {:n} Words").format(self.selected_words, self.words)
            else:
                return ngettext("{:n} Word", "{:n} Words", self.words).format(self.words)
        elif stat == self.SENTENCES:
            if self.text_view.get_buffer().get_has_selection():
                return _("{:n} of {:n} Sentences").format(self.selected_sentences, self.sentences)
            else:
                return ngettext("{:n} Sentence", "{:n} Sentences", self.sentences).format(self.sentences)
        elif stat == self.PARAGRAPHS:
            if self.text_view.get_buffer().get_has_selection():
                return _("{:n} of {:n} Paragraphs").format(self.selected_paragraphs, self.paragraphs)
            else:
                return ngettext("{:n} Paragraph", "{:n} Paragraphs", self.paragraphs).format(self.paragraphs)
        elif stat == self.READ_TIME:
            if self.text_view.get_buffer().get_has_selection():
                return _("{:d}:{:02d}:{:02d} of {:d}:{:02d}:{:02d} Read Time").format(*self.selected_read_time, *self.read_time)
            else:
                return _("{:d}:{:02d}:{:02d} Read Time").format(*self.read_time)
        else:
            raise ValueError("Unknown stat {}".format(stat))

    def update_stats(self, stats):
        (self.characters,
         self.words,
         self.sentences,
         self.paragraphs,
         self.read_time) = stats
        self._show_count_when_typing_pauses()

    def _show_count_when_typing_pauses(self):
        if self._destroyed:
            return GLib.SOURCE_REMOVE
        now = GLib.get_monotonic_time() // 1000
        pause_at = self._last_change + LABEL_PAUSE
        if now < pause_at and now - self._label_shown_at < LABEL_MAX:
            if self._label_timer is None:
                self._label_timer = GLib.timeout_add(
                    max(1, min(pause_at, self._label_shown_at + LABEL_MAX) - now),
                    self._on_label_timer)
            return GLib.SOURCE_REMOVE
        self.update_default_stat(False)
        return GLib.SOURCE_REMOVE

    def _on_label_timer(self):
        self._label_timer = None
        return self._show_count_when_typing_pauses()

    def update_selection_stats(self, stats):
        (self.selected_characters,
         self.selected_words,
         self.selected_sentences,
         self.selected_paragraphs,
         self.selected_read_time) = stats
        self.update_default_stat(False)

    def update_default_stat(self, close_popover=True):
        stat = self.settings.get_enum("stat-default")
        text = self.get_text_for_stat(stat)
        self._label_shown_at = GLib.get_monotonic_time() // 1000
        if self._label_timer is not None:
            GLib.source_remove(self._label_timer)
            self._label_timer = None
        # set_label always re-measures the window, even for the same text.
        if text != self.stats_button.get_label():
            self.stats_button.set_label(text)
        if close_popover and self.popover:
            self.popover.popdown()

    def on_destroy(self, _widget=None):
        """Stop counting.  Called on window close and on widget destroy;
        safe to call more than once."""
        if self._destroyed:
            return
        self._destroyed = True
        for timer in (self._document_timer, self._selection_timer,
                      self._resync_timer, self._label_timer):
            if timer is not None:
                GLib.source_remove(timer)
        self._document_timer = self._selection_timer = None
        self._resync_timer = self._label_timer = None
        for handler_id in self._handler_ids:
            self.buffer.disconnect(handler_id)
        self._handler_ids = []
        # The buttons and popovers live as long as the editor: their
        # handlers would keep this object, and the text view, alive.
        if self.stats_button.handler_is_connected(self._destroy_id):
            self.stats_button.disconnect(self._destroy_id)
        self.popover.disconnect(self._popover_closed_id)
        self.popover_short.disconnect(self._popover_short_closed_id)
        self.stats_button.set_create_popup_func(None)
        self.stats_button_short.set_create_popup_func(None)
        self.stats_counter.stop()
