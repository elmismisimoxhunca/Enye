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
"""Spell checking that never blocks the main loop.

Why not libspelling's ``SpellingTextBufferAdapter``
---------------------------------------------------
libspelling 0.4.8 marks mistakes with a buffer tag. After each check it
removes the tag over every checked range and applies it again
(``spelling-engine.c: spelling_engine_job_finished()``), and
``spelling_engine_invalidate_all()`` (language change, enabling, "add to
dictionary", "ignore") removes it from the whole buffer. Its tag sets
``underline``, which GTK counts as size-affecting, so every pass relayouts
the paragraphs, and with many tag toggles ``gtk_text_buffer_get_text`` gets
slower too. On a 1 MB document this blocked the main loop for about 1 s on
every language switch, toggle and select-all + delete.

Design
------
* No buffer tags at all. Misspellings are drawn as squiggles by
  ``SpellChecker.snapshot()``, called from the text view's
  ``snapshot_layer`` (ABOVE_TEXT). The buffer, its layout and
  ``get_text`` cost are untouched by spell checking.
* Results are keyed by *paragraph text*: ``text -> ((start, end), ...)`` in
  characters. Edits need no offset bookkeeping; a changed paragraph simply
  has new text and is checked again. Only the paragraphs on screen are ever
  checked (plus the one being edited), so the cost does not grow with the
  document size.
* Dictionary lookups, dictionary loading, suggestions, "add" and "ignore"
  run on one process-wide worker thread (``_Worker``). The main thread never
  calls into enchant/hunspell, so it never waits on a dictionary lock or a
  50 ms Spanish dictionary load. The worker keeps a word -> bool cache per
  language, so a paragraph edited while typing is usually re-checked on the
  main thread from the cache alone (no lookups, about 0.1 ms).
* Geometry (where to draw) is computed with ``get_iter_location`` only for
  visible misspellings, cached per paragraph as a ``Gsk.Path`` relative to
  the paragraph's top, and re-used across frames.

Public surface used by the rest of Enye (kept compatible with the old
``Spelling.Checker`` / ``Spelling.TextBufferAdapter`` usage):

* ``language`` property, ``get_language()``, ``set_language(code)`` and
  ``notify::language`` (main_window stores it as file metadata).
* ``enabled`` property (bound to the ``spellcheck`` setting).
* ``get_menu_model()`` and ``action_group`` (``spelling.*`` actions: correct,
  add, ignore, enabled, language) for the context menu.
"""

import collections
import gettext
import logging
import re
import threading
import time

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gsk', '4.0')
gi.require_version('Spelling', '1')

from gi.repository import Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk, Spelling
from enye.connections import Connections

LOGGER = logging.getLogger('enye')

# Reuse libspelling's translations for the menu labels.
def _(msg):
    return gettext.dgettext('libspelling', msg)


MAX_CORRECTIONS = 5
# Work done by the worker before it hands results back (seconds).
WORKER_SLICE_S = 0.008
# Paragraphs longer than this are checked in pieces on the worker only.
MAX_SYNC_PARAGRAPH = 4000
# Cache bounds (memory). Both caches are keyed by paragraph text, and every
# keystroke makes a new version of the edited paragraph, so without a bound
# on their size they fill with stale versions: typing in a 6000-character
# paragraph with many misspellings added ~50 KB per keystroke. Entries are
# evicted oldest first (stale versions are the oldest), down to half the
# limits; what is on screen is kept.
MAX_PARAGRAPH_CACHE = 4000
MAX_PARAGRAPH_COST = 4_000_000        # bytes, estimated by _paragraph_cost
MAX_GEOMETRY_CACHE = 600
MAX_GEOMETRY_COST = 4_000_000         # bytes, estimated by _geometry_cost
MAX_WORD_CACHE = 300000
# Main-thread time per frame for computing squiggle positions; the rest is
# done in the next frames (squiggles of huge all-wrong regions fill in over a
# few frames instead of one long frame).
GEOMETRY_BUDGET_S = 0.002
GEOMETRY_CONTINUE_MS = 120
KEYSTROKE_GEOMETRY_BUDGET_S = 0.0015
# Paragraphs near an edit get a finer layout check for this long.
FINGERPRINT_AFTER_EDIT_S = 3.0
MAX_LINE_CACHE = 2000
CURSOR_SETTLE_MS = 150
# The word being typed is not marked until typing pauses this long.
TYPING_HIDE_S = 1.5
DEFAULT_COLOR = "#e01b24"
SQUIGGLE_W = 4
SQUIGGLE_H = 3

# ---- tokenizer --------------------------------------------------------------

_LETTER = r"[^\W\d_]"
_WCHAR = r"(?:[^\W_]|[̀-ͯ])"
WORD_RE = re.compile(_LETTER + _WCHAR + r"*(?:['’]" + _WCHAR + r"+)*")
# Spans that are not prose: inline code, URLs, e-mail addresses, HTML tags and
# entities, link targets, reference definitions, footnote markers, inline math.
SKIP_RE = re.compile(
    r"`+[^`]*`+"
    r"|\b(?:https?|ftp|file|mailto):\S+"
    r"|\bwww\.\S+"
    r"|[\w.+-]+@[\w-]+\.[\w.]+"
    r"|</?[A-Za-z][^>\n]*>"
    r"|&#?\w+;"
    r"|\]\([^)\n]*\)"
    r"|\]\[[^\]\n]*\]"
    r"|^\s{0,3}\[[^\]\n]+\]:\s*\S+"
    r"|\[\^[^\]\n]*\]"
    r"|\$\$?[^$\n]+\$\$?"
    r"|\{[#.][^}\n]*\}"
)
_SKIP_HINT = re.compile(r"[`:/@<&\]\[$\{]")
_DIGIT_RE = re.compile(r"\d")


def skip_spans(text):
    """[(start, end)] of the non-prose spans of ``text``."""
    if _SKIP_HINT.search(text):
        return [m.span() for m in SKIP_RE.finditer(text)]
    return []


def tokenize(text, start=0, end=None, skips=None):
    """Yield (start, end, word) for every word of ``text`` worth checking
    (character offsets), optionally only in text[start:end]."""
    if skips is None:
        skips = skip_spans(text)
    k = 0
    if end is None:
        end = len(text)
    for m in WORD_RE.finditer(text, start, end):
        s, e = m.span()
        if skips:
            while k < len(skips) and skips[k][1] <= s:
                k += 1
            if k < len(skips) and skips[k][0] < e:
                continue
        word = m.group()
        if _DIGIT_RE.search(word):
            continue
        yield s, e, word


def common_affixes(a, b):
    """(prefix, suffix) lengths shared by strings a and b, not overlapping
    (binary search on slices: C-speed comparisons)."""
    n = min(len(a), len(b))
    lo, hi = 0, n
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[:mid] == b[:mid]:
            lo = mid
        else:
            hi = mid - 1
    prefix = lo
    lo, hi = 0, n - prefix
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[len(a) - mid:] == b[len(b) - mid:]:
            lo = mid
        else:
            hi = mid - 1
    return prefix, lo


_SPACE_RE = re.compile(r"\s")


def update_misspellings(old_text, old_ranges, text, cache):
    """Misspellings of ``text``, an edit of ``old_text`` whose misspellings
    are ``old_ranges``: only the words around the edit are tokenized and
    looked up in ``cache`` (word -> bool).

    Returns (ranges, complete); complete is False when a word of the edited
    region is not in the cache (it is then treated as correct)."""
    prefix, suffix = common_affixes(old_text, text)
    delta = len(text) - len(old_text)
    # Words never contain white space: widen the edit to the white space
    # around it.
    ws = max(text.rfind(" ", 0, prefix), text.rfind("\t", 0, prefix)) + 1
    m = _SPACE_RE.search(text, len(text) - suffix)
    we = m.start() if m else len(text)
    skips = skip_spans(text)
    if skips or _SKIP_HINT.search(old_text):
        # Non-prose spans (code, links) must be the same outside the window,
        # and none may cross its edges.
        def outside(spans, lo, hi, shift):
            out = []
            for a, b in spans:
                if b <= lo:
                    out.append((a, b))
                elif a >= hi:
                    out.append((a + shift, b + shift))
                elif a < lo or b > hi:
                    return None
            return out
        new_outside = outside(skips, ws, we, 0)
        old_outside = outside(skip_spans(old_text), ws, we - delta, delta)
        if new_outside is None or old_outside is None or new_outside != old_outside:
            ranges = []
            complete = True
            for s, e, w in tokenize(text, skips=skips):
                ok = cache.get(w)
                if ok is None:
                    complete = False
                elif not ok:
                    ranges.append((s, e))
            return tuple(ranges), complete
    out = [r for r in old_ranges if r[1] <= ws]
    complete = True
    for s, e, w in tokenize(text, ws, we, skips):
        ok = cache.get(w)
        if ok is None:
            complete = False
        elif not ok:
            out.append((s, e))
    old_we = we - delta
    out.extend((s + delta, e + delta) for s, e in old_ranges if s >= old_we)
    return tuple(out), complete


def find_misspellings(text, is_correct):
    """Return ((start, end), ...) of the misspelled words of ``text``.
    ``is_correct(word)`` answers from a dictionary."""
    return tuple((s, e) for s, e, w in tokenize(text) if not is_correct(w))


def cached_misspellings(text, cache):
    """Like find_misspellings, only from a word -> bool cache. Returns None
    if some word is not in the cache."""
    out = []
    for s, e, w in tokenize(text):
        ok = cache.get(w)
        if ok is None:
            return None
        if not ok:
            out.append((s, e))
    return tuple(out)


class BoundedCache:
    """A dict bounded by its number of entries and by an estimate of its
    memory use (``cost``, given for each entry). ``trim(keep)`` evicts the
    oldest entries but ``keep`` until both are at half their limits."""

    __slots__ = ("_data", "_costs", "cost", "max_entries", "max_cost")

    def __init__(self, max_entries, max_cost):
        self._data = {}
        self._costs = {}
        self.cost = 0
        self.max_entries = max_entries
        self.max_cost = max_cost

    def get(self, key, default=None):
        return self._data.get(key, default)

    def __contains__(self, key):
        return key in self._data

    def __len__(self):
        return len(self._data)

    def __iter__(self):
        return iter(self._data)

    def items(self):
        return self._data.items()

    def put(self, key, value, cost):
        if key in self._data:
            del self._data[key]          # re-inserted as the newest
            self.cost -= self._costs.pop(key)
        self._data[key] = value
        self._costs[key] = cost
        self.cost += cost

    def remove(self, key):
        if key in self._data:
            del self._data[key]
            self.cost -= self._costs.pop(key)

    def clear(self):
        self._data.clear()
        self._costs.clear()
        self.cost = 0

    def full(self):
        return len(self._data) > self.max_entries or self.cost > self.max_cost

    def trim(self, keep=()):
        n_target, cost_target = self.max_entries // 2, self.max_cost // 2
        for key in list(self._data):
            if len(self._data) <= n_target and self.cost <= cost_target:
                break
            if key not in keep:
                self.remove(key)

    def filter(self, predicate):
        """Keep only the entries whose key satisfies ``predicate``."""
        for key in [k for k in self._data if not predicate(k)]:
            self.remove(key)


def _paragraph_cost(text, ranges):
    # str (1 byte per char for Latin-1 text) + dict slot, plus a 2-tuple of
    # ints per misspelled word.
    return 100 + len(text) + 120 * len(ranges or ())


def _geometry_cost(text, ranges):
    # The key's text plus, per misspelled word, its render nodes (texture
    # node, repeat node, maybe a container; C structures and wrappers).
    return 200 + len(text) + 600 * len(ranges or ())


# ---- worker -----------------------------------------------------------------

class _Worker:
    """The only thread that talks to libspelling/enchant after start-up.

    Requests come from the main thread; results go back with
    GLib.idle_add. Control requests (load, add, ignore, suggest) run in order
    before paragraph checks; paragraph checks run newest first (what is on
    screen now matters more than what was on screen a second ago)."""

    _instance = None

    @classmethod
    def get(cls):
        if cls._instance is None or not cls._instance.thread.is_alive():
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        # Enchant is not thread safe: everything that touches the provider
        # from the main thread happens here, before the worker starts.
        self.provider = Spelling.Provider.get_default()
        self.default_code = self.provider.get_default_code() or ""
        self.languages = []
        model = self.provider.list_languages()
        for i in range(model.get_n_items()):
            lang = model.get_item(i)
            self.languages.append((lang.get_code(), lang.get_name(),
                                   lang.get_group() or ""))
        self.cond = threading.Condition()
        self.control = collections.deque()
        self.checks = []
        self.dictionaries = {}
        self.thread = threading.Thread(target=self._run, name="enye-spell",
                                       daemon=True)
        self.thread.start()

    # main thread
    def submit(self, fn, *args):
        with self.cond:
            self.control.append((fn, args))
            self.cond.notify()

    def submit_check(self, client, gen, texts):
        with self.cond:
            self.checks.append((client, gen, texts))
            self.cond.notify()

    def forget(self, client):
        with self.cond:
            self.checks = [c for c in self.checks if c[0] is not client]

    # worker thread
    def dictionary(self, code):
        if not code:
            return None
        if code not in self.dictionaries:
            try:
                self.dictionaries[code] = self.provider.load_dictionary(code)
            except Exception:  # pylint: disable=broad-except
                LOGGER.exception("loading dictionary %s", code)
                self.dictionaries[code] = None
        return self.dictionaries[code]

    def _run(self):
        while True:
            with self.cond:
                while not self.control and not self.checks:
                    self.cond.wait()
                if self.control:
                    job = self.control.popleft()
                    batch = None
                else:
                    job = None
                    batch = self.checks.pop()
            try:
                if job is not None:
                    job[0](self, *job[1])
                else:
                    self._check(*batch)
            except Exception:  # pylint: disable=broad-except
                LOGGER.exception("spell worker")
            # Don't keep the last client (and its closed window) alive
            # while waiting.
            job = batch = None

    def _check(self, client, gen, texts):
        state = client.worker_state(gen)
        if state is None:
            return
        dictionary, words = state
        if dictionary is None:
            return

        def is_correct(word):
            ok = words.get(word)
            if ok is None:
                ok = bool(dictionary.contains_word(word, -1))
                words[word] = ok
            return ok

        results = []
        t0 = time.monotonic()
        pending = list(texts)
        still_wanted = getattr(client, "still_wanted", None)
        while pending:
            text = pending.pop()
            if still_wanted is not None and not still_wanted(text):
                # A newer version of the paragraph was requested meanwhile
                # (typing in a long paragraph): don't check this one.
                continue
            results.append((text, find_misspellings(text, is_correct)))
            if time.monotonic() - t0 > WORKER_SLICE_S and pending:
                # Hand back what is done; the rest goes back on the stack
                # (behind anything newer).
                with self.cond:
                    self.checks.insert(max(0, len(self.checks) - 1),
                                       (client, gen, pending))
                break
            # Let the main thread take the GIL between paragraphs.
            time.sleep(0)
        GLib.idle_add(client.on_results, gen, results,
                      priority=GLib.PRIORITY_DEFAULT_IDLE)


# ---- main-thread controller ---------------------------------------------------

def _timed(method):
    """Accumulate the main-thread time spent in ``method`` in
    stats["main_ms"] (cheap; used by the tests to attribute per-keystroke
    cost to spell checking)."""
    def wrapper(self, *args):
        t0 = time.perf_counter()
        try:
            return method(self, *args)
        finally:
            self.stats["main_ms"] += (time.perf_counter() - t0) * 1000
    wrapper.__name__ = method.__name__
    wrapper.__doc__ = method.__doc__
    return wrapper


class SpellChecker(GObject.Object):
    """Spell checking for one EnyeTextView. See the module docstring."""

    __gtype_name__ = "EnyeSpellChecker"

    enabled = GObject.Property(type=bool, default=True)

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.buffer = view.get_buffer()
        self.worker = _Worker.get()
        self._language = self.worker.default_code
        self._suppressed = False
        self._stopped = False

        self._gen = 0                 # bumps on language/dictionary change
        self._words = {}              # word -> bool, shared with the worker
        self._dictionary = None       # set by the worker once loaded
        self._loaded_gen = -1
        # text -> ((start, end), ...)
        self._paragraphs = BoundedCache(MAX_PARAGRAPH_CACHE, MAX_PARAGRAPH_COST)
        self._requested = set()       # texts sent to the worker (this gen)
        # (text, layout key) -> _Geometry
        self._geometry = BoundedCache(MAX_GEOMETRY_CACHE, MAX_GEOMETRY_COST)
        self._line_geometry = {}      # line -> (text, _Geometry), last frame
        self._continue_timer = 0
        self._line_text = {}          # line -> text (None: not prose)
        self._drawn = {}              # text -> ranges drawn in the last frame
        self._budget_left = 0.0
        self._reveal_timer = 0
        self._edit_line = -1          # line of the last edit
        self._edit_time = 0.0
        self._cursor_word = None      # (line, start, end) hidden while typing
        self._cursor_timer = 0
        self._color = Gdk.RGBA()
        self._color.parse(DEFAULT_COLOR)
        self._squiggle = None
        self._texture_key = None
        self._code_block_tag = None
        self.target = None            # (line, start, end, word) for the menu
        self._suggest_serial = 0
        self.stats = collections.Counter()
        self.frame_times = collections.deque(maxlen=5000)

        self._build_actions()
        self._load(self._language)

        # Handlers on the buffer and the view: disconnected by stop(), or
        # they keep this checker, and through it the view, alive.
        self._connections = Connections()
        self._connections.connect(self.buffer, "changed", self._on_changed)
        self._connections.connect(self.buffer, "insert-text", self._on_insert_text)
        self._connections.connect(self.buffer, "delete-range", self._on_delete_range)
        self._connections.connect(self.buffer, "notify::cursor-position", self._on_cursor_moved)
        self._connections.connect(self.buffer, "notify::style-scheme", self._update_color)
        self._update_color()
        self.connect("notify::enabled", self._on_enabled_changed)

        click = Gtk.GestureClick.new()
        click.set_button(Gdk.BUTTON_SECONDARY)
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._connections.connect(click, "pressed", self._on_secondary_press)
        view.add_controller(click)

    # ---- compatibility with Spelling.Checker ------------------------------

    @GObject.Property(type=str)
    def language(self):
        return self._language

    @language.setter
    def language(self, code):
        self.set_language(code)

    def get_language(self):
        return self._language

    def set_language(self, code):
        code = code or ""
        if code == self._language:
            return
        self._language = code
        self._load(code)
        self._lang_action.set_state(GLib.Variant("s", code))
        self.notify("language")

    def list_languages(self):
        """[(code, name, group)] of the installed dictionaries."""
        return self.worker.languages

    # ---- state --------------------------------------------------------------

    @property
    def active(self):
        return self.enabled and not self._suppressed and not self._stopped

    def set_suppressed(self, suppressed):
        """Hide spell checking without changing the user setting (focus
        mode)."""
        suppressed = bool(suppressed)
        if suppressed != self._suppressed:
            self._suppressed = suppressed
            self._refresh_menu_state()
            self.view.queue_draw()

    def _on_enabled_changed(self, *_args):
        self._enabled_action.set_state(GLib.Variant("b", self.enabled))
        self._refresh_menu_state()
        self.view.queue_draw()

    def stop(self, *_args):
        self._stopped = True
        self.worker.forget(self)
        self._connections.disconnect_all()
        # The menu's actions call back into this checker.
        for name in self.action_group.list_actions():
            self.action_group.remove_action(name)
        for timer in ("_continue_timer", "_cursor_timer", "_reveal_timer"):
            if getattr(self, timer):
                GLib.source_remove(getattr(self, timer))
                setattr(self, timer, 0)
        # Free the caches (a closed window may stay alive in reference
        # cycles). The worker no longer reads _words once _stopped is set.
        self._paragraphs.clear()
        self._geometry.clear()
        self._line_geometry = {}
        self._line_text = {}
        self._drawn = {}
        self._requested = set()
        self._words = {}

    def is_idle(self):
        """True when no check is outstanding (tests)."""
        return not self._requested and self._loaded_gen == self._gen

    def _invalidate_results(self):
        self._paragraphs.clear()
        self._requested = set()
        self._geometry.clear()
        self.view.queue_draw()

    def _load(self, code):
        self._gen += 1
        gen = self._gen
        self._words = {}
        self._dictionary = None
        self._invalidate_results()

        def load(worker):
            dictionary = worker.dictionary(code)
            GLib.idle_add(self._on_loaded, gen, dictionary)

        self.worker.submit(load)

    def _on_loaded(self, gen, dictionary):
        if gen == self._gen:
            self._dictionary = dictionary
            self._loaded_gen = gen
            if dictionary is None and self._language:
                LOGGER.warning("No dictionary for %r: spell checking off", self._language)
            self.view.queue_draw()
        return GLib.SOURCE_REMOVE

    def worker_state(self, gen):
        """(worker thread) dictionary and word cache for ``gen``."""
        if gen != self._gen or self._stopped:
            return None
        return self._dictionary, self._words

    @_timed
    def on_results(self, gen, results):
        if gen != self._gen or self._stopped:
            return GLib.SOURCE_REMOVE
        if len(self._words) > MAX_WORD_CACHE:
            self._words.clear()
        redraw = False
        drawn = self._drawn
        visible = None
        for text, ranges in results:
            self._store_ranges(text, ranges)
            self._requested.discard(text)
            if redraw:
                continue
            if text in drawn:
                # Drawn from partial results (the paragraph being typed):
                # redraw only if something besides the hidden word changed.
                cursor_word = self._cursor_word
                shown = drawn[text]
                if ranges != shown and tuple(
                        r for r in ranges
                        if cursor_word is None or r != cursor_word[1:]) != shown:
                    redraw = True
            elif ranges:
                if visible is None:
                    visible = set(self._line_text.values())
                redraw = text in visible
        if self._paragraphs.full():
            # Keep what is on screen (no flash of unchecked text).
            self._paragraphs.trim(set(self._line_text.values()))
        self.stats["results"] += len(results)
        if redraw:
            self.stats["result_redraws"] += 1
            self.view.queue_draw()
        return GLib.SOURCE_REMOVE

    def _store_ranges(self, text, ranges):
        self._paragraphs.put(text, ranges, _paragraph_cost(text, ranges))

    def still_wanted(self, text):
        """(worker thread) False once a check of ``text`` is no longer
        needed. A set lookup: safe without a lock (a stale answer only
        checks a paragraph once too often, or drops a check that is
        requested again at the next frame)."""
        return text in self._requested

    def _request(self, texts):
        texts = [t for t in texts if t not in self._requested]
        if texts:
            self._requested.update(texts)
            self.worker.submit_check(self, self._gen, texts)

    # ---- buffer signals -----------------------------------------------------

    @_timed
    def _on_changed(self, buffer):
        cursor = buffer.get_iter_at_mark(buffer.get_insert())
        self._edit_line = cursor.get_line()
        self._edit_time = time.monotonic()
        self._budget_left = KEYSTROKE_GEOMETRY_BUDGET_S

    def _shift_lines(self, line, removed, added):
        """Lines line..line+removed were replaced by line..line+added."""
        if not self._line_text and not self._line_geometry:
            return
        delta = added - removed
        for name in ("_line_text", "_line_geometry"):
            cache = getattr(self, name)
            if len(cache) > MAX_LINE_CACHE:
                setattr(self, name, {})
                continue
            new = {}
            for k, v in cache.items():
                if k < line:
                    new[k] = v
                elif k > line + removed:
                    new[k + delta] = v
                elif name == "_line_geometry" and k == line:
                    # Kept so an edited paragraph can reuse the positions of
                    # the words before the edit.
                    new[k] = v
            setattr(self, name, new)

    @_timed
    def _on_insert_text(self, _buffer, location, text, _length):
        self._shift_lines(location.get_line(), 0, text.count("\n"))

    @_timed
    def _on_delete_range(self, _buffer, start, end):
        self._shift_lines(start.get_line(), end.get_line() - start.get_line(), 0)

    @_timed
    def _on_cursor_moved(self, *_args):
        if self._cursor_word is not None:
            # The hidden word under the cursor may be shown now.
            self.view.queue_draw()
        if self._cursor_timer:
            GLib.source_remove(self._cursor_timer)
        self._cursor_timer = GLib.timeout_add(CURSOR_SETTLE_MS, self._on_cursor_settled,
                                              priority=GLib.PRIORITY_LOW)

    @_timed
    def _on_cursor_settled(self):
        self._cursor_timer = 0
        if self.active:
            it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
            self._set_target(it)
        return GLib.SOURCE_REMOVE

    def _reveal(self):
        self._reveal_timer = 0
        if self._cursor_word is not None:
            self.view.queue_draw()
        return GLib.SOURCE_REMOVE

    def _texture(self):
        scale = max(1, self.view.get_scale_factor())
        key = (self._color.to_string(), scale)
        if self._texture_key != key:
            self._squiggle = squiggle_texture(self._color, scale)
            self._texture_key = key
            self._geometry.clear()
            self._line_geometry = {}
        return self._squiggle

    def _update_color(self, *_args):
        color = Gdk.RGBA()
        color.parse(DEFAULT_COLOR)
        scheme = self.buffer.get_style_scheme()
        style = scheme.get_style("def:misspelled-word") if scheme else None
        if style is not None and style.props.underline_color_set:
            parsed = Gdk.RGBA()
            if parsed.parse(style.props.underline_color):
                color = parsed
        self._color = color
        self.view.queue_draw()

    # ---- drawing --------------------------------------------------------------

    def _line_texts(self, first, last):
        cache = self._line_text
        buf = self.buffer
        out = []
        for line in range(first, last + 1):
            text = cache.get(line, False)
            if text is False:
                ok, start = buf.get_iter_at_line(line)
                if not ok:
                    break
                end = start.copy()
                if not end.ends_line():
                    end.forward_to_line_end()
                text = buf.get_slice(start, end, True)
                if self._in_code_block(start):
                    text = None
                cache[line] = text
            out.append((line, text))
        return out

    def _in_code_block(self, it):
        tag = self._code_block_tag
        if tag is None:
            tag = self.buffer.get_tag_table().lookup("code_block")
            if tag is None:
                return False
            self._code_block_tag = tag
        return it.has_tag(tag)

    def _ranges_for(self, line, text, sync):
        ranges = self._paragraphs.get(text)
        if ranges is not None or not sync:
            return ranges
        # The paragraph being edited: update its previous results right
        # now, looking up only the words around the edit in the word cache
        # (no dictionary calls on the main thread), so squiggles in it do
        # not blink while typing.
        previous = self._line_geometry.get(line)
        old_text = previous[0] if previous else None
        old_ranges = self._paragraphs.get(old_text) if old_text is not None else None
        if old_ranges is not None:
            ranges, complete = update_misspellings(old_text, old_ranges, text, self._words)
        elif len(text) <= MAX_SYNC_PARAGRAPH:
            ranges = cached_misspellings(text, self._words)
            complete = ranges is not None
        else:
            ranges, complete = None, False
        if complete:
            self._store_ranges(text, ranges)
            self.stats["sync"] += 1
            return ranges
        if old_text is not None and old_text != text:
            # Superseded by this version: the worker may skip it.
            self._requested.discard(old_text)
        self._request([text])
        # Meanwhile (a word not looked up yet, usually the one being typed)
        # show what is known.
        return ranges

    def snapshot(self, snapshot):
        """Draw the squiggles. Called from the view's snapshot_layer
        (ABOVE_TEXT); the snapshot is in buffer coordinates."""
        if not self.active or self._loaded_gen != self._gen or self._dictionary is None:
            self._cursor_word = None
            return
        t0 = time.perf_counter()
        now = time.monotonic()
        # While typing, the positions budget is per keystroke (however many
        # frames it causes); the rest is computed when typing pauses.
        typing_now = now - self._edit_time < GEOMETRY_CONTINUE_MS / 1000
        budget = min(GEOMETRY_BUDGET_S, self._budget_left) if typing_now else GEOMETRY_BUDGET_S
        deadline = t0 + budget
        view = self.view
        rect = view.get_visible_rect()
        first = view.get_line_at_y(rect.y)[0].get_line()
        last = view.get_line_at_y(rect.y + rect.height)[0].get_line()
        layout_key = (rect.width, view.get_left_margin(), view.get_right_margin(),
                      getattr(view, "font_size", 0))

        cursor = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        cursor_line = cursor.get_line()
        cursor_off = cursor.get_line_offset()
        typing = time.monotonic() - self._edit_time < TYPING_HIDE_S
        hide_cursor_word = typing and self._edit_line == cursor_line
        self._cursor_word = None

        missing = []
        edited = (self._edit_line, cursor_line) if typing else ()
        todo = []
        drawn = {}
        for line, text in self._line_texts(first, last):
            if not text:
                continue
            ranges = self._ranges_for(line, text, line in edited)
            if ranges is None:
                missing.append(text)
                continue
            drawn[text] = ranges
            if not ranges:
                self._line_geometry[line] = (text, None)
                continue
            hide = None
            if hide_cursor_word and line == cursor_line:
                for s, e in ranges:
                    if s <= cursor_off <= e:
                        hide = (s, e)
                        self._cursor_word = (line, s, e)
                        drawn[text] = tuple(r for r in ranges if r != hide)
                        break
            todo.append((line, text, ranges, hide))
        # The edited paragraph first: it is where the user looks.
        todo.sort(key=lambda item: item[0] != cursor_line)

        incomplete = False
        line_geometry = self._line_geometry
        texture = self._texture()
        nodes = []
        recent = (self._edit_line - 2, self._edit_line + 2) if typing or \
            time.monotonic() - self._edit_time < FINGERPRINT_AFTER_EDIT_S else (0, -1)
        for line, text, ranges, hide in todo:
            ok, line_iter = self.buffer.get_iter_at_line(line)
            y, height = view.get_line_yrange(line_iter)
            if recent[0] <= line <= recent[1]:
                # Styling is applied to edited paragraphs after the edit and
                # can move words without changing the text or the height.
                fingerprint = self._fingerprint(line_iter, height)
            else:
                fingerprint = (height,)
            key = (text, layout_key)
            geom = self._geometry.get(key)
            if geom is None or geom.fingerprint[0] != height or (
                    len(fingerprint) > 1 and len(geom.fingerprint) > 1
                    and geom.fingerprint != fingerprint):
                geom = _Geometry(fingerprint)
                previous = line_geometry.get(line)
                if previous is not None and previous[1] is not None and previous[0] != text:
                    self._reuse_prefix(geom, previous, line_iter, text)
                self._geometry.put(key, geom, _geometry_cost(text, ranges))
            line_geometry[line] = (text, geom)
            if not geom.fill(self, line_iter, y, ranges, deadline, texture):
                incomplete = True
            if len(fingerprint) > len(geom.fingerprint):
                geom.fingerprint = fingerprint
            node = geom.node(ranges, hide)
            if node is None:
                continue
            nodes.append(Gsk.TransformNode.new(
                node, Gsk.Transform.new().translate(Graphene.Point().init(0, y))))
            self.stats["strokes"] += 1
        if nodes:
            snapshot.append_node(Gsk.ContainerNode.new(nodes))
        if typing_now:
            self._budget_left = max(0.0, self._budget_left - (time.perf_counter() - t0))
        if self._geometry.full():
            self._geometry.trim({(text, layout_key) for _l, text, _r, _h in todo})
        if incomplete:
            # Continue when typing pauses (each frame pushes it back).
            if self._continue_timer:
                GLib.source_remove(self._continue_timer)
            self._continue_timer = GLib.timeout_add(GEOMETRY_CONTINUE_MS, self._continue)
        if self._cursor_word is not None and not self._reveal_timer:
            # Show the hidden word once typing has paused.
            self._reveal_timer = GLib.timeout_add(TYPING_HIDE_S * 1000 + 50, self._reveal)
        self._drawn = drawn
        if missing:
            self._request(missing)
        elapsed = (time.perf_counter() - t0) * 1000
        self.stats["frames"] += 1
        self.stats["snapshot_ms"] += elapsed
        self.stats["main_ms"] += elapsed
        self.stats["snapshot_max_ms"] = max(self.stats["snapshot_max_ms"], elapsed)
        self.frame_times.append(elapsed)

    def _continue(self):
        self._continue_timer = 0
        self.view.queue_draw()
        return GLib.SOURCE_REMOVE

    def _fingerprint(self, line_iter, height):
        """Changes when the paragraph's layout changes (styling applied
        after an edit, wrapping): its height and where its last character
        is drawn."""
        it = line_iter.copy()
        if not it.ends_line():
            it.forward_to_line_end()
        loc = self.view.get_iter_location(it)
        return (height, loc.x, loc.y)

    def _reuse_prefix(self, geom, previous, line_iter, text):
        """An edited paragraph keeps the positions of the words that end
        before the display line above the edit (they cannot have moved)."""
        old_text, old = previous
        n = min(len(old_text), len(text))
        p = 0
        while p < n and old_text[p] == text[p]:
            p += 1
        if p == 0 or not old.segments:
            return
        it = line_iter.copy()
        it.set_line_offset(p)
        view = self.view
        view.backward_display_line_start(it)
        view.backward_display_line(it)
        view.backward_display_line_start(it)
        if it.get_line() != line_iter.get_line():
            return
        boundary = it.get_line_offset()
        for rng, segs in old.segments.items():
            if rng[1] <= boundary:
                geom.segments[rng] = segs
        self.stats["reused"] += len(geom.segments)

    def word_segments(self, line_iter, line_y, s, e):
        """((x0, x1, bottom), ...) under the characters s..e of the
        paragraph at line_iter, relative to the paragraph top."""
        view = self.view
        it = line_iter.copy()
        it.set_line_offset(s)
        a = view.get_iter_location(it)
        it.set_line_offset(e - 1)
        b = view.get_iter_location(it)
        if a.y == b.y:
            return ((a.x, b.x + b.width, a.y + a.height - line_y),)
        # The word wraps across display lines: one segment per line.
        segments = []
        x0, box, prev = a.x, a, a
        for off in range(s + 1, e):
            it.set_line_offset(off)
            c = view.get_iter_location(it)
            if c.y != box.y:
                segments.append((x0, prev.x + prev.width, box.y + box.height - line_y))
                x0, box = c.x, c
            prev = c
        segments.append((x0, b.x + b.width, box.y + box.height - line_y))
        return tuple(segments)

    # ---- context menu -----------------------------------------------------

    def _build_actions(self):
        group = Gio.SimpleActionGroup()
        self.action_group = group

        def add(name, callback, param=None, state=None):
            if state is not None:
                action = Gio.SimpleAction.new_stateful(name, param, state)
            else:
                action = Gio.SimpleAction.new(name, param)
            action.connect("activate", callback)
            group.add_action(action)
            return action

        self._correct_action = add("correct", self._on_correct, GLib.VariantType("s"))
        self._add_action = add("add", self._on_add)
        self._ignore_action = add("ignore", self._on_ignore)
        self._enabled_action = add("enabled", self._on_enabled_action, None,
                                   GLib.Variant("b", self.enabled))
        self._lang_action = add("language", self._on_language_action,
                                GLib.VariantType("s"), GLib.Variant("s", self._language))
        self._add_action.set_enabled(False)
        self._ignore_action.set_enabled(False)

        self._corrections = Gio.Menu()
        self.menu = Gio.Menu()
        section = Gio.Menu()
        section.append_section(None, self._corrections)
        add_item = Gio.MenuItem.new(_("Add to Dictionary"), "spelling.add")
        add_item.set_attribute_value("hidden-when", GLib.Variant("s", "action-disabled"))
        ignore_item = Gio.MenuItem.new(_("Ignore"), "spelling.ignore")
        ignore_item.set_attribute_value("hidden-when", GLib.Variant("s", "action-disabled"))
        check_item = Gio.MenuItem.new(_("Check Spelling"), "spelling.enabled")
        check_item.set_attribute_value("role", GLib.Variant("s", "check"))
        section.append_item(add_item)
        section.append_item(ignore_item)
        section.append_item(check_item)
        section.append_submenu(_("Languages"), self._languages_menu())
        self.menu.append_section(None, section)

    def _languages_menu(self):
        menu = Gio.Menu()
        langs = self.list_languages()
        groups = collections.OrderedDict()
        for code, name, group in langs:
            groups.setdefault(group, []).append((code, name))
        multi = len([g for g in groups if g]) > 1
        for group, items in groups.items():
            target = menu
            if multi and group:
                target = Gio.Menu()
                menu.append_submenu(group, target)
            for code, name in items:
                item = Gio.MenuItem.new(name, None)
                item.set_action_and_target_value("spelling.language", GLib.Variant("s", code))
                target.append_item(item)
        return menu

    def get_menu_model(self):
        return self.menu

    def _refresh_menu_state(self):
        if not self.active:
            self._show_target(None, None)

    @_timed
    def _on_secondary_press(self, gesture, _n_press, x, y):
        if not self.active:
            return
        bx, by = self.view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, x, y)
        found, it = self.view.get_iter_at_location(bx, by)
        if found:
            self._set_target(it)

    def word_at(self, it):
        """(line, start, end, word) of the checkable word at iter, or None."""
        line = it.get_line()
        ok, start = self.buffer.get_iter_at_line(line)
        end = start.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        text = self.buffer.get_slice(start, end, True)
        off = it.get_line_offset()
        for s, e, w in tokenize(text):
            if s <= off <= e:
                return line, s, e, w
            if s > off:
                break
        return None

    def _set_target(self, it):
        found = self.word_at(it)
        if found is None:
            self._show_target(None, None)
            return
        word = found[3]
        ok = self._words.get(word)
        if ok is None:
            # Not looked up yet: ask the worker (suggest checks first).
            pass
        elif ok:
            self._show_target(None, None)
            return
        self._show_target(found, [])
        self._suggest_serial += 1
        serial = self._suggest_serial
        gen = self._gen

        def suggest(worker):
            state = self.worker_state(gen)
            if state is None or state[0] is None:
                return
            dictionary, words = state
            correct = words.get(word)
            if correct is None:
                correct = bool(dictionary.contains_word(word, -1))
                words[word] = correct
            corrections = [] if correct else list(dictionary.list_corrections(word, -1) or [])
            GLib.idle_add(self._on_suggestions, gen, serial, found, correct, corrections)

        self.worker.submit(suggest)

    @_timed
    def _on_suggestions(self, gen, serial, found, correct, corrections):
        if gen != self._gen or serial != self._suggest_serial:
            return GLib.SOURCE_REMOVE
        self._show_target(None if correct else found, corrections)
        return GLib.SOURCE_REMOVE

    def _show_target(self, found, corrections):
        self.target = found
        enabled = found is not None and self.active
        self._add_action.set_enabled(enabled)
        self._ignore_action.set_enabled(enabled)
        corrections = (corrections or [])[:MAX_CORRECTIONS] if enabled else []
        current = [self._corrections.get_item_attribute_value(i, "target").get_string()
                   for i in range(self._corrections.get_n_items())]
        if current == corrections:
            return
        self._corrections.remove_all()
        for word in corrections:
            item = Gio.MenuItem.new(word, None)
            item.set_action_and_target_value("spelling.correct", GLib.Variant("s", word))
            self._corrections.append_item(item)

    def _target_iters(self):
        """Iters of the target word if it is still in the buffer unchanged."""
        if self.target is None:
            return None
        line, s, e, word = self.target
        ok, start = self.buffer.get_iter_at_line_offset(line, s)
        if not ok:
            return None
        end = start.copy()
        end.forward_chars(e - s)
        if start.get_line() != line or self.buffer.get_slice(start, end, True) != word:
            return None
        return start, end

    def _on_correct(self, _action, param):
        iters = self._target_iters()
        if iters is None:
            return
        start, end = iters
        self.buffer.begin_user_action()
        self.buffer.delete(start, end)
        self.buffer.insert(start, param.get_string())
        self.buffer.end_user_action()
        self._show_target(None, None)

    def _word_accepted(self, word, method):
        """Add or ignore ``word``: the dictionary call runs on the worker;
        here only the caches are updated."""
        gen = self._gen

        def run(worker):
            state = self.worker_state(gen)
            if state is None or state[0] is None:
                return
            getattr(state[0], method)(word)
            state[1][word] = True
            GLib.idle_add(self._after_accept, gen)

        self._words[word] = True
        self._paragraphs.filter(lambda t: word not in t)
        self._geometry.clear()
        self._requested = set()
        self._show_target(None, None)
        self.worker.submit(run)
        self.view.queue_draw()

    def _after_accept(self, gen):
        if gen == self._gen:
            self.view.queue_draw()
        return GLib.SOURCE_REMOVE

    def _on_add(self, *_args):
        if self.target is not None:
            self._word_accepted(self.target[3], "add_word")

    def _on_ignore(self, *_args):
        if self.target is not None:
            self._word_accepted(self.target[3], "ignore_word")

    def _on_enabled_action(self, action, _param):
        self.enabled = not self.enabled

    def _on_language_action(self, action, param):
        self.set_language(param.get_string())

    # ---- tests --------------------------------------------------------------

    def visible_misspellings(self):
        """[(line, start, end, word)] drawn for the visible lines (tests)."""
        view = self.view
        rect = view.get_visible_rect()
        first = view.get_line_at_y(rect.y)[0].get_line()
        last = view.get_line_at_y(rect.y + rect.height)[0].get_line()
        out = []
        for line, text in self._line_texts(first, last):
            if not text:
                continue
            for s, e in self._paragraphs.get(text, ()):
                out.append((line, s, e, text[s:e]))
        return out


class _Geometry:
    """Squiggles of one paragraph, relative to its top: one render node per
    misspelled word (repeat nodes of a small texture: cheap for every
    renderer), kept until the paragraph's text or layout changes."""

    __slots__ = ("fingerprint", "segments", "_node_key", "_node")

    def __init__(self, fingerprint):
        self.fingerprint = fingerprint
        self.segments = {}       # (start, end) -> render node or None
        self._node_key = None
        self._node = None

    def fill(self, checker, line_iter, line_y, ranges, deadline, texture):
        """Compute missing word nodes until the deadline; True when done."""
        segments = self.segments
        n = 0
        for rng in ranges:
            if rng in segments:
                continue
            if n % 8 == 0 and time.perf_counter() > deadline:
                checker.stats["geometry_words"] += n
                return False
            segments[rng] = _word_node(
                checker.word_segments(line_iter, line_y, rng[0], rng[1]), texture)
            n += 1
        checker.stats["geometry_words"] += n
        return True

    def node(self, ranges, hide):
        segments = self.segments
        key = (len(segments), hide, ranges)
        if key == self._node_key:
            return self._node
        nodes = [node for node in map(segments.get, ranges) if node is not None]
        if hide is not None and segments.get(hide) is not None:
            nodes.remove(segments[hide])
        self._node = Gsk.ContainerNode.new(nodes) if nodes else None
        self._node_key = key
        return self._node


def _word_node(segments, texture):
    nodes = []
    for x0, x1, bottom in segments:
        if x1 - x0 < 1:
            continue
        top = bottom - SQUIGGLE_H - 0.5
        tile = Graphene.Rect().init(x0, top, SQUIGGLE_W, SQUIGGLE_H)
        nodes.append(Gsk.RepeatNode.new(
            Graphene.Rect().init(x0, top, x1 - x0, SQUIGGLE_H),
            Gsk.TextureNode.new(texture, tile), tile))
    if not nodes:
        return None
    return nodes[0] if len(nodes) == 1 else Gsk.ContainerNode.new(nodes)


def squiggle_texture(color, scale):
    """SQUIGGLE_W x SQUIGGLE_H (logical px) tile of a wavy 1 px line, at
    ``scale`` device pixels per logical pixel, antialiased by supersampling."""
    w, h = SQUIGGLE_W * scale, SQUIGGLE_H * scale
    sub = 4
    data = bytearray(w * h * 4)
    r, g, b, a = (round(color.red * 255), round(color.green * 255),
                  round(color.blue * 255), color.alpha)
    for py in range(h):
        for px in range(w):
            hits = 0
            for sy in range(sub):
                for sx in range(sub):
                    x = (px + (sx + 0.5) / sub) / scale
                    y = (py + (sy + 0.5) / sub) / scale
                    wave = 0.5 + abs((x % SQUIGGLE_W) - SQUIGGLE_W / 2) * (SQUIGGLE_H - 1) / (SQUIGGLE_W / 2)
                    if abs(y - wave) * 0.8 <= 0.5:
                        hits += 1
            alpha = a * hits / (sub * sub)
            i = (py * w + px) * 4
            data[i:i + 4] = bytes((round(r * alpha), round(g * alpha), round(b * alpha),
                                   round(255 * alpha)))
    return Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8A8_PREMULTIPLIED,
                                 GLib.Bytes.new(bytes(data)), w * 4)
