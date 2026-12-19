"""Spell-checking scenarios, run inside the real application.

Reuses the runner of tests/watchdog/driver.py (same process isolation and
stall-recorder oracle) and adds the scenarios below. Started by
tests/spell/harness.py.
"""

import os
import sys
import time

import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))

# tests/watchdog/driver.py (runner, isolation, stall-recorder helpers),
# loaded under another name: this file is also called driver.py.
_spec = importlib.util.spec_from_file_location(
    "watchdog_driver", os.path.join(HERE, "..", "watchdog", "driver.py"))
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)
PARAMS, scenario, stall_mark, stalls_since, wait_until = (
    wd.PARAMS, wd.scenario, wd.stall_mark, wd.stalls_since, wd.wait_until)

from gi.repository import GLib, Gtk  # noqa: E402


def stall_durations(events):
    return [e["duration_ms"] for e in events
            if e.get("event") in ("stall-end", "stall") and "duration_ms" in e]


class GapMeter:
    """Largest main-loop gap, measured with a 5 ms heartbeat."""

    def __init__(self):
        self.last = time.monotonic()
        self.max_gap = 0.0
        self.id = GLib.timeout_add(5, self._beat)

    def _beat(self):
        now = time.monotonic()
        self.max_gap = max(self.max_gap, now - self.last)
        self.last = now
        return GLib.SOURCE_CONTINUE

    def reset(self):
        self.last = time.monotonic()
        self.max_gap = 0.0

    def take(self):
        gap = max(self.max_gap, time.monotonic() - self.last)
        self.reset()
        return round(gap * 1000, 1)


def summarize(values):
    if not values:
        return {"n": 0}
    v = sorted(values)
    return {"n": len(v), "p50": round(v[len(v) // 2], 2),
            "p95": round(v[min(len(v) - 1, int(len(v) * 0.95))], 2),
            "max": round(v[-1], 2), "mean": round(sum(v) / len(v), 2)}


class Phases:
    def __init__(self, result, meter):
        self.result = result
        self.meter = meter
        self.mark = stall_mark()
        self.name = None
        result.setdefault("phases", {})

    def begin(self, name):
        self.name = name
        self.spell = getattr(self.view, "spell", None) if hasattr(self, "view") else None
        self.frames0 = self.spell.stats["frames"] if self.spell else 0
        self.mark = stall_mark()
        self.meter.reset()
        self.t0 = time.monotonic()
        self.c0 = time.thread_time()

    def end(self, **extra):
        rec = {"stalls_ms": stall_durations(stalls_since(self.mark)),
               "max_gap_ms": self.meter.take(),
               "wall_s": round(time.monotonic() - self.t0, 2),
               "main_cpu_ms": round((time.thread_time() - self.c0) * 1000, 1)}
        if self.spell:
            n = self.spell.stats["frames"] - self.frames0
            times = list(self.spell.frame_times)[-n:] if n > 0 else []
            rec["spell_frame_ms"] = summarize(times)
        rec.update(extra)
        self.result["phases"][self.name] = rec


def type_measured(buf, text, interval_ms, costs, spell_costs=None, spell=None):
    """Type text one character per user action; costs gets the main-thread
    CPU time from each keystroke until the next one (edit + styling + layout
    + drawing + spell checking it caused)."""
    prev = None
    prev_spell = None
    for ch in text:
        c = time.thread_time()
        if prev is not None:
            costs.append((c - prev) * 1000)
        prev = c
        if spell is not None:
            sm = spell.stats["main_ms"]
            if prev_spell is not None:
                spell_costs.append(sm - prev_spell)
            prev_spell = sm
        buf.begin_user_action()
        buf.insert_at_cursor(ch)
        buf.end_user_action()
        yield interval_ms
    costs.append((time.thread_time() - prev) * 1000)


def place(buf, where):
    n = buf.get_char_count()
    if where == "start":
        it = buf.get_iter_at_line(2)[1] if buf.get_line_count() > 3 else buf.get_start_iter()
    elif where == "end":
        it = buf.get_end_iter()
    else:
        it = buf.get_iter_at_offset(n // 2)
        if not it.ends_word():
            it.forward_word_end()
    buf.place_cursor(it)


def spell_controller(win):
    return getattr(win.textview, "spell", None)


def settled(win):
    spell = spell_controller(win)
    return spell is None or spell.is_idle()


@scenario
def spell_perf(app, win, result):
    meter = GapMeter()
    ph = Phases(result, meter)
    view = win.textview
    ph.view = view
    buf = view.get_buffer()
    lang = PARAMS.get("lang", "es")
    other = PARAMS.get("other_lang", "en_US" if lang.startswith("es") else "es")
    min_chars = PARAMS.get("min_chars", 1)
    phases = PARAMS.get("phases", ["load", "scroll", "typing", "toggle",
                                   "language", "select_all_delete", "paste"])
    settings = view.settings
    result["impl"] = "enye" if spell_controller(win) else "libspelling"

    ph.begin("load")
    view.spelling_checker.set_language(lang)
    ok = yield from wait_until(lambda: wd.doc_loaded(win, min_chars), 60000)
    result["loaded"] = ok
    yield PARAMS.get("load_wait_ms", 8000)
    ph.end()

    vadj = view.get_vadjustment()
    if "scroll" in phases:
        ph.begin("scroll")
        steps = 12
        for i in range(steps + 1):
            vadj.set_value((vadj.get_upper() - vadj.get_page_size()) * i / steps)
            yield 400
        vadj.set_value(0)
        yield 1000
        ph.end()

    if PARAMS.get("profile"):
        import cProfile, pstats, io
        prof = cProfile.Profile()
        spell = spell_controller(win)
        orig = spell.snapshot
        orig_res = spell.on_results

        def snap(snapshot):
            prof.enable()
            try:
                orig(snapshot)
            finally:
                prof.disable()

        def res(*a):
            prof.enable()
            try:
                return orig_res(*a)
            finally:
                prof.disable()
        spell.snapshot = snap
        spell.on_results = res
        place(buf, "middle")
        view.scroll_mark_onscreen(buf.get_insert())
        yield 600
        yield from type_measured(buf, "Escribo una frase con errorez y palabras correctas. ", 60, [])
        out = io.StringIO()
        pstats.Stats(prof, stream=out).sort_stats("tottime").print_stats(25)
        result["profile"] = out.getvalue()
        spell.snapshot = orig
        spell.on_results = orig_res

    if "typing" in phases:
        text = PARAMS.get("type_text",
                          "Escribo una frase con errorez y palabras correctas. "
                          if lang.startswith("es") else
                          "I write a sentence with mispeled and correct words. ")
        for where in ("start", "middle", "end"):
            ph.begin("typing@" + where)
            place(buf, where)
            view.scroll_mark_onscreen(buf.get_insert())
            yield 600
            costs = []
            spell_costs = []
            yield from type_measured(buf, text, PARAMS.get("interval_ms", 60), costs,
                                     spell_costs, spell_controller(win))
            yield 800
            ph.end(keystroke_cpu_ms=summarize(costs),
                   keystroke_spell_ms=summarize(spell_costs))

    if "toggle" in phases:
        ph.begin("toggle")
        for _ in range(3):
            settings.set_boolean("spellcheck", False)
            yield 1500
            settings.set_boolean("spellcheck", True)
            yield 2500
        ph.end()

    if "language" in phases:
        ph.begin("language")
        view.spelling_checker.set_language(other)
        yield 3000
        view.spelling_checker.set_language(lang)
        yield 3000
        ph.end()

    if "select_all_delete" in phases:
        ph.begin("select_all_delete")
        buf.place_cursor(buf.get_end_iter())
        yield 300
        buf.select_range(buf.get_start_iter(), buf.get_end_iter())
        yield 300
        buf.begin_user_action()
        buf.delete(buf.get_start_iter(), buf.get_end_iter())
        buf.end_user_action()
        yield 2000
        buf.undo()
        yield 4000
        ph.end()

    if "paste" in phases:
        ph.begin("paste")
        n = buf.get_char_count()
        start = buf.get_start_iter()
        stop = buf.get_iter_at_offset(min(n, PARAMS.get("paste_chars", 300000)))
        chunk = buf.get_text(start, stop, False)
        place(buf, "middle")
        buf.begin_user_action()
        buf.insert_at_cursor(chunk)
        buf.end_user_action()
        yield 4000
        buf.undo()
        yield 3000
        ph.end(pasted_chars=len(chunk))

    GLib.source_remove(meter.id)
    result["all_stalls_ms"] = stall_durations(stalls_since(0))


# ---- functional -------------------------------------------------------------

def screenshot(widget, path):
    paintable = Gtk.WidgetPaintable.new(widget)
    snap = Gtk.Snapshot()
    paintable.snapshot(snap, widget.get_width(), widget.get_height())
    node = snap.to_node()
    if node is None:
        return False
    tex = widget.get_native().get_renderer().render_texture(node, None)
    return tex.save_to_png(path)


def idle_spell(win, timeout=10000):
    spell = spell_controller(win)

    def done():
        win.textview.queue_draw()
        return spell.is_idle()
    ok = yield from wait_until(done, timeout)
    yield 200
    return ok and spell.is_idle()


def marked_words(win):
    return sorted(w for _l, _s, _e, w in spell_controller(win).visible_misspellings())


def corrections(spell):
    m = spell._corrections
    return [m.get_item_attribute_value(i, "target").get_string() for i in range(m.get_n_items())]


def find(buf, needle):
    match = buf.get_start_iter().forward_search(needle, 0, None)
    return match[0]


@scenario
def spell_functional(app, win, result):
    view = win.textview
    buf = view.get_buffer()
    spell = spell_controller(win)
    shots = PARAMS.get("shots")
    checks = result.setdefault("checks", {})
    yield 500
    view.spelling_checker.set_language("es")
    text = ("# Título del capítulo\n\n"
            "El ñandú y el pingüino. ¿Qué pasa? Esto es un errorr evidente, "
            "y otra palabraa mal escrita. La cigüeña voló sobre el árbol.\n\n"
            "Un enlace [texto](https://example.org/xyzzyq) y `codigoqq` no cuentan.\n\n"
            "```\nzzqqxx dentro de un bloque de código\n```\n\n"
            "Final con malescrito y zzxqw.\n")
    buf.set_text(text)
    buf.place_cursor(buf.get_start_iter())
    yield 300
    checks["idle_es"] = yield from idle_spell(win)
    checks["marked_es"] = marked_words(win)
    checks["strokes_es"] = spell.stats["strokes"]
    if shots:
        checks["shot_es"] = screenshot(view, shots + "/es.png")

    # Context menu: right-click on "errorr".
    s = find(buf, "errorr")
    loc = view.get_iter_location(s)
    wx, wy = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, loc.x + 3, loc.y + loc.height // 2)
    spell._on_secondary_press(None, 1, wx, wy)
    yield from wait_until(lambda: len(corrections(spell)) > 0, 5000)
    checks["target"] = spell.target
    checks["corrections_errorr"] = corrections(spell)
    checks["add_enabled"] = spell.action_group.lookup_action("add").get_enabled()
    menu = view.get_extra_menu()
    checks["extra_menu_items"] = menu.get_n_items()
    view.activate_action("spelling.correct", GLib.Variant("s", "error"))
    yield 300
    checks["after_correct"] = "un error evidente" in buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
    checks["idle_after_correct"] = yield from idle_spell(win)
    checks["marked_after_correct"] = marked_words(win)

    # Correct word: no target, add/ignore hidden.
    s = find(buf, "pingüino")
    spell._set_target(s)
    yield 500
    checks["target_correct_word"] = spell.target
    checks["add_enabled_correct_word"] = spell.action_group.lookup_action("add").get_enabled()

    # Add to dictionary.
    s = find(buf, "palabraa")
    spell._set_target(s)
    yield from wait_until(lambda: spell.target is not None, 3000)
    view.activate_action("spelling.add", None)
    yield 300
    checks["idle_after_add"] = yield from idle_spell(win)
    checks["marked_after_add"] = marked_words(win)

    # Ignore.
    s = find(buf, "zzxqw")
    spell._set_target(s)
    yield from wait_until(lambda: spell.target is not None, 3000)
    view.activate_action("spelling.ignore", None)
    yield 300
    checks["idle_after_ignore"] = yield from idle_spell(win)
    checks["marked_after_ignore"] = marked_words(win)

    # Language switch through the menu action.
    view.activate_action("spelling.language", GLib.Variant("s", "en_US"))
    yield 300
    checks["language_after_switch"] = view.spelling_checker.get_language()
    checks["idle_en"] = yield from idle_spell(win)
    checks["marked_en"] = marked_words(win)
    view.spelling_checker.set_language("es")
    checks["idle_es2"] = yield from idle_spell(win)

    # Typing: the word being typed is not marked until typing pauses.
    buf.place_cursor(buf.get_end_iter())
    yield from wd.type_text(win, "Otra frasqz", 40)
    yield 100
    checks["typing_marked"] = marked_words(win)
    checks["typing_requested"] = list(spell._requested)
    checks["typing_hidden"] = spell._cursor_word is not None
    yield 2200
    view.queue_draw()
    yield 300
    checks["typing_hidden_after_pause"] = spell._cursor_word is not None
    checks["typing_marked_after_pause"] = marked_words(win)
    checks["typing_stats"] = dict(spell.stats)

    # Toggle off: nothing drawn.
    view.settings.set_boolean("spellcheck", False)
    yield 300
    strokes = spell.stats["strokes"]
    view.queue_draw()
    yield 300
    checks["strokes_while_off"] = spell.stats["strokes"] - strokes
    checks["action_enabled_state_off"] = spell.action_group.get_action_state("enabled").get_boolean()
    view.settings.set_boolean("spellcheck", True)
    yield 300
    view.queue_draw()
    yield 300
    checks["strokes_back_on"] = spell.stats["strokes"] - strokes

    # Focus mode hides it but keeps the setting.
    view.focus_mode = True
    yield 300
    checks["focus_active"] = spell.active
    checks["focus_setting"] = view.settings.get_boolean("spellcheck")
    view.focus_mode = False
    yield 300
    checks["after_focus_active"] = spell.active
    if shots:
        checks["shot_end"] = screenshot(view, shots + "/end.png")
    result["stats"] = dict(spell.stats)
    import glob
    result["personal_dicts"] = {p: open(p).read() for p in glob.glob(
        os.path.join(GLib.get_user_config_dir(), "enchant", "*"))}


if __name__ == "__main__":
    sys.exit(wd.main())
