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

"""The "Convert Dialogue Dashes…" command and its review dialog.

The document (or the selected paragraphs) is scanned in a worker thread
(enye.dialogue.scan_document is pure Python on a snapshot of the text);
the dialog lists every proposed change with its context and a checkbox.
Confident changes are checked, ambiguous ones are not and say why. The
list is a GtkListView, so thousands of changes cost only the visible rows.

Applying is one undo step. Changed paragraphs are replaced in a few large
edits (consecutive changed paragraphs are merged into one region), so a
megabyte of dialogue is a handful of buffer operations, not thousands.
"""

import threading
import weakref
from gettext import gettext as _

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from enye import dialogue  # noqa: E402
from enye.helpers import user_action  # noqa: E402


def reason_label(code):
    labels = {
        'list': _("May be a list item"),
        'lowercase': _("Starts with a lowercase letter"),
        'bullet': _("Starts with a bullet"),
        'no-context': _("No dialogue nearby"),
        'speech-continuation': _("A dash may start a new utterance"),
        'markup': _("Contains Markdown markup"),
    }
    return labels.get(code, code)


class DialogueChange(GObject.Object):
    __gtype_name__ = "EnyeDialogueChange"

    def __init__(self, proposal):
        super().__init__()
        self.proposal = proposal
        self._checked = proposal.confident
        self.owner = None              # weakref to the dialog

    @GObject.Property(type=bool, default=False)
    def checked(self):
        return self._checked

    @checked.setter
    def checked(self, value):
        value = bool(value)
        if value == self._checked:
            return
        self._checked = value
        owner = self.owner() if self.owner is not None else None
        if owner is not None:
            owner._on_item_toggled(value)


# Largest region (characters) replaced in one buffer edit when applying.
MERGE_LIMIT = 256 * 1024


def plan_edits(text, proposals):
    """Group the chosen proposals into a few (start, end, new_text) edits
    of ``text``, last first. Proposals whose paragraphs are separated only
    by unchanged text are merged while the region stays under MERGE_LIMIT."""
    props = sorted(proposals, key=lambda p: p.start)
    edits = []
    cur = None
    for p in props:
        if cur is not None and p.end - cur[0] <= MERGE_LIMIT:
            cur[2].append(text[cur[1]:p.start])
            cur[2].append(p.new)
            cur[1] = p.end
        else:
            if cur is not None:
                edits.append((cur[0], cur[1], ''.join(cur[2])))
            cur = [p.start, p.end, [p.new]]
    if cur is not None:
        edits.append((cur[0], cur[1], ''.join(cur[2])))
    edits.reverse()
    return edits


def apply_proposals_to_buffer(buffer, proposals, snapshot):
    """Apply ``proposals`` (computed on ``snapshot``) as one undo step.
    Returns the number applied, or -1 (nothing applied) if the buffer text
    is no longer the snapshot."""
    start, end = buffer.get_bounds()
    if buffer.get_char_count() != len(snapshot) or \
            buffer.get_text(start, end, True) != snapshot:
        return -1
    edits = plan_edits(snapshot, proposals)
    if not edits:
        return 0
    cursor = buffer.get_iter_at_mark(buffer.get_insert()).get_offset()
    shift = 0
    for s, e, new in edits:
        if e <= cursor:
            shift += len(new) - (e - s)
    with user_action(buffer):
        for s, e, new in edits:
            si = buffer.get_iter_at_offset(s)
            ei = buffer.get_iter_at_offset(e)
            with buffer._temp_disable_hemingway():
                buffer.delete(si, ei)
            buffer.insert(buffer.get_iter_at_offset(s), new)
    buffer.place_cursor(buffer.get_iter_at_offset(max(0, cursor + shift)))
    return len(proposals)


class DialogueReviewDialog(Adw.Dialog):
    __gtype_name__ = "EnyeDialogueReviewDialog"

    __gsignals__ = {
        # (number of changes applied)
        'applied': (GObject.SignalFlags.RUN_LAST, None, (int,)),
    }

    def __init__(self, buffer, selection=None):
        super().__init__()
        self.buffer = buffer
        self.selection = selection
        self.snapshot = None
        self.proposals = []
        self._items = []
        self._checked = 0
        self._review = 0
        self._summary_source = None
        self._cancelled = False
        self._thread = None
        # Translated once: gettext looks the catalogue up on disk on every
        # call (about 0.6 ms), far too slow for binding rows while scrolling.
        self._line_fmt = _("Line {n}")
        self._review_label = _("Review")
        self._reason_labels = {}

        self.set_title(_("Convert Dialogue Dashes"))
        self.set_content_width(720)
        self.set_content_height(560)

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        view.add_top_bar(header)

        self.stack = Gtk.Stack()
        spinner_page = Adw.StatusPage(title=_("Scanning…"))
        spinner_page.set_child(Adw.Spinner())
        self.stack.add_named(spinner_page, "scanning")
        self.empty_page = Adw.StatusPage(
            title=_("No dialogue to convert"),
            description=_("Every dialogue paragraph already uses dialogue dashes."),
            icon_name="emblem-ok-symbolic")
        self.stack.add_named(self.empty_page, "empty")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.summary = Gtk.Label(xalign=0, wrap=True, margin_start=12,
                                 margin_end=12, margin_top=6)
        box.append(self.summary)
        self.store = Gio.ListStore.new(DialogueChange)
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', self._on_setup)
        factory.connect('bind', self._on_bind)
        factory.connect('unbind', self._on_unbind)
        self.list_view = Gtk.ListView(model=Gtk.NoSelection(model=self.store),
                                      factory=factory)
        self.list_view.add_css_class('rich-list')
        scrolled = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        scrolled.set_child(self.list_view)
        box.append(scrolled)
        self.stack.add_named(box, "list")
        view.set_content(self.stack)

        bottom = Gtk.Box(spacing=12, halign=Gtk.Align.END, margin_top=12,
                         margin_bottom=12, margin_start=12, margin_end=12)
        self.cancel_button = Gtk.Button(label=_("_Cancel"), use_underline=True)
        self.cancel_button.connect('clicked', lambda *_args: self.close())
        self.apply_button = Gtk.Button(label=_("_Apply"), use_underline=True,
                                       sensitive=False)
        self.apply_button.add_css_class('suggested-action')
        self.apply_button.connect('clicked', self._on_apply)
        bottom.append(self.cancel_button)
        bottom.append(self.apply_button)
        view.add_bottom_bar(bottom)
        self.set_child(view)
        self.connect('closed', self._on_closed)

    # ------------------------------------------------------------------
    # Scanning

    def start(self):
        """Snapshot the text and scan it in a worker thread."""
        buffer = self.buffer
        start, end = buffer.get_bounds()
        self.snapshot = buffer.get_text(start, end, True)
        self.stack.set_visible_child_name("scanning")
        snapshot, selection = self.snapshot, self.selection
        self._thread = threading.Thread(target=self._scan, args=(snapshot, selection),
                                        name="enye-dialogue-scan", daemon=True)
        self._thread.start()

    def _scan(self, snapshot, selection):
        try:
            proposals = dialogue.scan_document(snapshot, only=selection)
            items = [DialogueChange(p) for p in proposals]
        except Exception as error:  # pylint: disable=broad-except
            proposals, items = [], []
            GLib.idle_add(self._scan_failed, str(error))
            return
        GLib.idle_add(self._scan_done, proposals, items)

    def _scan_failed(self, message):
        self.empty_page.set_title(_("No dialogue to convert"))
        self.empty_page.set_description(message)
        self.stack.set_visible_child_name("empty")
        return False

    def _scan_done(self, proposals, items):
        if self._cancelled:
            return False
        self.proposals = proposals
        if not proposals:
            self.stack.set_visible_child_name("empty")
            return False
        ref = weakref.ref(self)
        for item in items:
            item.owner = ref
        self._items = items
        self._checked = sum(1 for p in proposals if p.confident)
        self._review = len(proposals) - self._checked
        self.store.splice(0, 0, items)
        self._update_summary()
        self.stack.set_visible_child_name("list")
        self.apply_button.grab_focus()
        return False

    def _on_item_toggled(self, checked):
        # A running count, and one label update per main-loop iteration:
        # binding rows while scrolling must not cost O(changes) each.
        self._checked += 1 if checked else -1
        if self._summary_source is None:
            self._summary_source = GLib.idle_add(self._update_summary)

    def _update_summary(self, *_args):
        self._summary_source = None
        n = len(self._items)
        self.summary.set_label(
            _("Changes: {total}. Selected: {checked}. To review (unchecked): {review}.")
            .format(total=n, checked=self._checked, review=self._review))
        self.apply_button.set_sensitive(self._checked > 0)
        return False

    # ------------------------------------------------------------------
    # Rows

    def _on_setup(self, _factory, item):
        row = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6,
                      margin_start=12, margin_end=12)
        check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        row.append(check)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        head = Gtk.Box(spacing=6)
        line = Gtk.Label(xalign=0)
        line.add_css_class('dim-label')
        line.add_css_class('caption')
        head.append(line)
        badge = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        badge.add_css_class('warning')
        badge.add_css_class('caption-heading')
        head.append(badge)
        texts.append(head)
        # Single-line labels: GtkListView may bind a couple of hundred rows
        # when jumping through a long list, and wrapped labels made each
        # jump cost about 200 ms of text layout.
        before = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END,
                           single_line_mode=True)
        before.add_css_class('dim-label')
        after = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END,
                          single_line_mode=True)
        texts.append(before)
        texts.append(after)
        row.append(texts)
        item.set_child(row)
        item._widgets = (row, check, line, badge, before, after)

    def _on_bind(self, _factory, item):
        change = item.get_item()
        row, check, line, badge, before, after = item._widgets
        p = change.proposal
        line.set_label(self._line_fmt.format(n=p.line + 1))
        if p.confident:
            badge.set_visible(False)
        else:
            badge.set_visible(True)
            labels = self._reason_labels
            for r in p.reasons:
                if r not in labels:
                    labels[r] = reason_label(r)
            badge.set_label(self._review_label + ": " +
                            ", ".join(labels[r] for r in p.reasons))
        before.set_label(p.before)
        after.set_label(p.after)
        row.set_tooltip_text(p.before + "\n\u2193\n" + p.after)
        check.set_active(change.checked)
        item._binding = change.bind_property(
            'checked', check, 'active',
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)

    def _on_unbind(self, _factory, item):
        binding = getattr(item, '_binding', None)
        if binding is not None:
            binding.unbind()
            item._binding = None

    # ------------------------------------------------------------------

    def chosen(self):
        return [item.proposal for item in self._items if item.checked]

    def _on_apply(self, *_args):
        applied = apply_proposals_to_buffer(self.buffer, self.chosen(), self.snapshot)
        self.emit('applied', applied)
        self.close()

    def _on_closed(self, *_args):
        self._cancelled = True
        if self._summary_source is not None:
            GLib.source_remove(self._summary_source)
            self._summary_source = None
        for item in self._items:
            item.owner = None
        self._items = []
        self.store.remove_all()
        self.proposals = []
        self.snapshot = None

