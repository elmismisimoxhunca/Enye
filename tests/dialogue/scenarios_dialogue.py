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

"""Dialogue-dash scenarios, run inside the real application by the shared
harness (see test_dialogue_gui.py). Results go to ``s.record``."""

import time

from enye_harness.inapp import wait_until


def _line(s, n):
    b = s.buffer
    _, start = b.get_iter_at_line(n)
    end = start.copy()
    if not end.ends_line():
        end.forward_to_line_end()
    return b.get_slice(start, end, True)


def _cursor_line(s):
    return _line(s, s.buffer.get_iter_at_mark(s.buffer.get_insert()).get_line())


def _instrument(typing):
    """Time DialogueTyping.on_typed (the per-keystroke part) and the idle
    conversion check."""
    times = {"on_typed": [], "run": []}
    for name in times:
        orig = getattr(typing, "_run" if name == "run" else name)

        def wrapped(*a, _orig=orig, _name=name):
            t0 = time.perf_counter()
            try:
                return _orig(*a)
            finally:
                times[_name].append((time.perf_counter() - t0) * 1000)
        setattr(typing, "_run" if name == "run" else name, wrapped)
    return times


def _stats(v):
    if not v:
        return {"n": 0, "p50": 0, "p95": 0, "max": 0}
    v = sorted(v)
    return {"n": len(v), "p50": v[len(v) // 2],
            "p95": v[min(len(v) - 1, int(len(v) * 0.95))], "max": v[-1]}


def typing(s):
    """Type dialogue at the end of the document; undo a conversion; type in
    a fenced code block."""
    typing = s.window.textview.dialogue_typing
    s.record("enabled", typing.enabled)
    times = _instrument(typing)
    yield from s.type("\n\n- Hola - dijo Juan - . ¿Vienes?", cps=25, where="end")
    yield 0.3
    s.record("aside", _cursor_line(s))

    yield from s.type("\n\n-No sé -dijo- si podré.", cps=25)
    yield 0.3
    s.record("continues", _cursor_line(s))

    yield from s.type("\n\nEs franco-alemán - dijo.", cps=25)
    yield 0.3
    s.record("narration", _cursor_line(s))

    # Undo right after a conversion restores the hyphen, for good.
    yield from s.type("\n\n- ", cps=25)
    yield 0.3
    s.record("before_undo", _cursor_line(s))
    yield from s.undo()
    yield 0.3
    s.record("after_undo", _cursor_line(s))
    yield from s.type("Lista", cps=25)
    yield 0.3
    s.record("after_undo_typed", _cursor_line(s))
    # Delete the "L" and the space and type them again: still a hyphen.
    yield from s.backspace(6, cps=25)
    yield from s.type(" Lista", cps=25)
    yield 0.3
    s.record("retyped", _cursor_line(s))

    # Inside a fenced code block: nothing changes.
    text = s.text
    pos = text.index("CODE-LINE") + len("CODE-LINE")
    yield from s.type("\n- Hola - dijo el código -.", cps=25, where=pos)
    yield 0.3
    s.record("code", _cursor_line(s))
    # Inside front matter.
    pos = s.text.index("title: Prueba") + len("title: Prueba")
    yield from s.type("\n- Hola", cps=25, where=pos)
    yield 0.3
    s.record("front", _cursor_line(s))
    # Inside a pipe table row.
    pos = s.text.index("| x - y |") + len("| x - y |")
    yield from s.type(" - Hola", cps=25, where=pos)
    yield 0.3
    s.record("table", _cursor_line(s))
    # Inline code in a dialogue paragraph.
    yield from s.type("\n\n—Usa `a - b` y -sigue", cps=25, where="end")
    yield 0.3
    s.record("inline_code", _cursor_line(s))

    s.record("conversions", typing.conversions)
    s.record("on_typed_ms", _stats(times["on_typed"]))
    s.record("run_ms", _stats(times["run"]))
    s.mark_unmodified()


def typing_disabled(s):
    yield from s.type("\n\n- Hola - dijo Juan.", cps=40, where="end")
    yield 0.3
    s.record("line", _cursor_line(s))
    s.mark_unmodified()


def command(s):
    """Convert Dialogue Dashes… on the whole document: review dialog,
    apply, one undo step. Then on a selection."""
    original = s.text
    w = s.window
    yield from s.action("win.convert_dialogue")
    yield from s.until(lambda: w.dialogue_dialog is not None and
                       w.dialogue_dialog.stack.get_visible_child_name() == "list", 30)
    d = w.dialogue_dialog
    n = d.store.get_n_items()
    items = [d.store.get_item(i) for i in range(n)]
    s.record("items", n)
    s.record("checked", sum(1 for i in items if i.checked))
    s.record("unchecked_reasons", [list(i.proposal.reasons) for i in items if not i.checked])
    s.record("summary", d.summary.get_label())
    s.record("first", [items[0].proposal.before, items[0].proposal.after])
    yield 0.3
    d.apply_button.emit("clicked")
    yield 0.5
    s.record("dialog_closed", w.dialogue_dialog is None)
    s.record("converted", s.text)
    yield from s.undo()
    yield 0.3
    s.record("undo_restores", s.text == original)
    yield from s.redo()
    yield 0.3
    s.record("redo_text", s.text)
    yield from s.undo()
    yield 0.3

    # Only the selected paragraph.
    b = s.buffer
    start = s.text.index("-Segundo")
    b.select_range(b.get_iter_at_offset(start + 3), b.get_iter_at_offset(start + 5))
    yield from s.action("win.convert_dialogue")
    yield from s.until(lambda: w.dialogue_dialog is not None and
                       w.dialogue_dialog.stack.get_visible_child_name() in ("list", "empty"), 30)
    d = w.dialogue_dialog
    s.record("sel_items", d.store.get_n_items())
    d.apply_button.emit("clicked")
    yield 0.5
    s.record("sel_text", s.text)

    # Nothing to convert: empty page, cancel.
    b.place_cursor(b.get_start_iter())
    yield from s.action("win.convert_dialogue")
    yield from s.until(lambda: w.dialogue_dialog is not None and
                       w.dialogue_dialog.stack.get_visible_child_name() != "scanning", 30)
    s.record("after_all_page", w.dialogue_dialog.stack.get_visible_child_name())
    w.dialogue_dialog.close()
    yield 0.3
    s.mark_unmodified()


class GapMeter:
    """Largest main-loop gap per phase (5 ms heartbeat)."""

    def __init__(self, GLib):
        self.last = time.monotonic()
        self.max_gap = 0.0
        self.id = GLib.timeout_add(5, self._beat, priority=GLib.PRIORITY_HIGH)

    def _beat(self):
        now = time.monotonic()
        self.max_gap = max(self.max_gap, now - self.last)
        self.last = now
        return True

    def take(self):
        gap = max(self.max_gap, time.monotonic() - self.last)
        self.last = time.monotonic()
        self.max_gap = 0.0
        return round(gap * 1000, 1)


def big(s):
    """1 MB of dialogue: scan, list, apply and undo without a stall."""
    w = s.window
    gaps = {}
    meter = GapMeter(s.GLib)
    meter.take()
    yield 1.0
    gaps["idle_before"] = meter.take()
    t0 = time.perf_counter()
    yield from s.action("win.convert_dialogue")
    yield from s.until(lambda: w.dialogue_dialog is not None and
                       w.dialogue_dialog.stack.get_visible_child_name() == "list", 120)
    s.record("scan_s", time.perf_counter() - t0)
    d = w.dialogue_dialog
    s.record("items", d.store.get_n_items())
    gaps["scan_and_list"] = meter.take()
    yield 0.5
    gaps["list_shown"] = meter.take()
    adj = d.list_view.get_vadjustment()
    for frac in (0.25, 0.5, 0.9):
        adj.set_value(adj.get_upper() * frac)
        yield 0.2
    gaps["scroll"] = meter.take()
    gaps["before_apply"] = meter.take()
    t0 = time.perf_counter()
    d.apply_button.emit("clicked")
    s.record("apply_ms", (time.perf_counter() - t0) * 1000)
    yield 0.0
    gaps["apply_sync"] = meter.take()
    yield from s.settle(quiet_ms=500, timeout=60)
    gaps["apply"] = meter.take()
    text = s.text
    s.record("hyphen_openings_left", sum(1 for ln in text.split("\n") if ln.startswith("-")))
    s.record("raya_openings", sum(1 for ln in text.split("\n") if ln.startswith("—")))
    meter.take()             # (the test's own 1 MB text copy above)
    t0 = time.perf_counter()
    yield from s.undo()
    s.record("undo_ms", (time.perf_counter() - t0) * 1000)
    yield from s.settle(quiet_ms=500, timeout=60)
    gaps["undo"] = meter.take()
    yield from s.redo()
    yield from s.settle(quiet_ms=500, timeout=60)
    gaps["redo"] = meter.take()
    # Typing in the big document with the setting on.
    yield from s.type("\n\n- Hola - dijo Juan -. Fin.", cps=30, where="end")
    t0 = time.perf_counter()
    ok = yield from wait_until(lambda: _cursor_line(s) == "—Hola —dijo Juan—. Fin.", 15)
    s.record("typed_wait_s", round(time.perf_counter() - t0, 2))
    s.record("typed", _cursor_line(s))
    s.record("markup_idle", w.textview.markup.is_idle())
    tp = w.textview.dialogue_typing
    line_no = s.buffer.get_iter_at_mark(s.buffer.get_insert()).get_line()
    s.record("debug", {"conversions": tp.conversions, "pending": len(tp._pending),
                       "suppressed": len(tp._suppressed),
                       "state": repr(w.textview.markup.known_state(line_no)),
                       "enabled": tp.enabled})
    gaps["typing"] = meter.take()
    s.GLib.source_remove(meter.id)
    s.record("gaps_ms", gaps)
    s.mark_unmodified()
