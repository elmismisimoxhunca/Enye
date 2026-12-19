"""Per-keystroke cost breakdown, run inside the real application.

Started by tests/perf/harness.py (Xvfb + cairo, or the real display).
Reuses the runner of tests/watchdog/driver.py.

For every keystroke we record, on the main thread:

* total: CPU time from this keystroke until the next one (everything the
  keystroke caused: edit, signal handlers, styling, idle validation,
  layout, snapshot, render, timers);
* insert: CPU time of the insertion itself (buffer signal handlers run
  synchronously inside it);
* markup: wall time of the styling slices (MarkupHandler.slice_times);
* frame phases (GdkFrameClock): update, layout, paint (= snapshot +
  render), CPU time;
* pango: time spent in pango_layout_get_extents (itemize + shape + wrap of
  a paragraph that GtkTextLayout just rebuilt), split by where it happened
  (idle validation outside frames, layout phase, paint phase), and the
  number of paragraph layouts (pango_layout_set_text calls of >= 200 bytes)
  -- needs the LD_PRELOAD shim (tests/perf/shim/pangoshim.so).

Mode "plain" types into a plain GtkSource.View (no Enye code connected:
no styling, stats, spell checking, scroller or window handlers) with the
same font, CSS classes, wrap mode, spacing, margins and size, placed in
the same window instead of Enye's view: the GTK floor.
"""

import ctypes
import os
import sys
import time

import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "watchdog_driver", os.path.join(HERE, "..", "watchdog", "driver.py"))
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)
PARAMS, scenario, wait_until = wd.PARAMS, wd.scenario, wd.wait_until

from gi.repository import GLib, Gtk, GtkSource  # noqa: E402


# ---- helpers ---------------------------------------------------------------

def summarize(values):
    if not values:
        return {"n": 0}
    v = sorted(values)
    n = len(v)
    return {"n": n, "p50": round(v[n // 2], 3),
            "p95": round(v[min(n - 1, int(n * 0.95))], 3),
            "max": round(v[-1], 3), "mean": round(sum(v) / n, 3)}


class Shim:
    def __init__(self):
        try:
            lib = ctypes.CDLL(None)
            self.stat = lib.enye_shim_stat
            self.stat.restype = ctypes.c_double
            self.stat.argtypes = [ctypes.c_int]
            self.take = lib.enye_shim_take_lengths
            lib.enye_shim_mark_main()
            self.event = lib.enye_shim_event
            self.event.argtypes = [ctypes.c_int]
            self._take_ev = lib.enye_shim_take_events
            self.ok = True
        except (AttributeError, OSError):
            self.ok = False

    def ext_s(self):
        return self.stat(3) if self.ok else 0.0

    def long_layouts(self):
        return self.stat(5) if self.ok else 0.0

    def mark(self, code):
        if self.ok:
            self.event(code)

    def events(self):
        if not self.ok:
            return []
        codes = (ctypes.c_int * 8192)()
        ms = (ctypes.c_float * 8192)()
        n = self._take_ev(codes, ms, 8192)
        names = {-1: "KEY", -2: "inserted", -3: "markup{", -4: "}markup",
                 -5: "frame{", -6: "updated", -7: "laid-out", -8: "painted",
                 -9: "scroll{", -10: "}scroll"}
        return [names.get(codes[i], codes[i]) if codes[i] < 0
                else "L%d:%.2fms" % (codes[i], ms[i]) for i in range(n)]

    def lengths(self):
        if not self.ok:
            return []
        buf = (ctypes.c_int * 4096)()
        n = self.take(buf, 4096)
        return list(buf[:n])


class FrameProbe:
    """Phase CPU times of every frame (main thread), from GdkFrameClock."""

    def __init__(self, widget, shim):
        self.clock = widget.get_frame_clock()
        self.shim = shim
        self.frames = []
        self.cur = None
        self.active = False
        c = self.clock
        self.ids = [
            c.connect("before-paint", self._before),
            c.connect_after("update", self._after_update),
            c.connect_after("layout", self._after_layout),
            c.connect_after("paint", self._after_paint),
            c.connect("after-paint", self._after_all),
        ]

    def _t(self):
        return time.thread_time(), self.shim.ext_s(), time.perf_counter()

    def _before(self, *_):
        self.shim.mark(-5)
        if self.active:
            self.cur = {"b": self._t()}

    def _after_update(self, *_):
        self.shim.mark(-6)
        if self.cur is not None:
            self.cur["u"] = self._t()

    def _after_layout(self, *_):
        self.shim.mark(-7)
        if self.cur is not None:
            self.cur["l"] = self._t()

    def _after_paint(self, *_):
        self.shim.mark(-8)
        if self.cur is not None:
            self.cur["p"] = self._t()

    def _after_all(self, *_):
        f = self.cur
        self.cur = None
        if f is None or "u" not in f:
            return
        b, u = f["b"], f["u"]
        lay = f.get("l", u)
        p = f.get("p", lay)
        end = time.perf_counter()
        self.frames.append({
            "t": b[2], "t_end": end, "painted": "p" in f,
            "update": (u[0] - b[0]) * 1e3,
            "layout": (lay[0] - u[0]) * 1e3,
            "paint": (p[0] - lay[0]) * 1e3,
            "pango_layout": (lay[1] - u[1]) * 1e3,
            "pango_paint": (p[1] - lay[1]) * 1e3,
            "pango_update": (u[1] - b[1]) * 1e3,
        })

    def stop(self):
        for i in self.ids:
            self.clock.disconnect(i)


class TagTrace:
    """Logs apply-tag/remove-tag calls (tag, lines) between keystrokes."""

    def __init__(self, buf):
        self.buf = buf
        self.calls = []
        self.ids = [buf.connect("apply-tag", self._on, "apply"),
                    buf.connect("remove-tag", self._on, "remove")]

    def _on(self, buf, tag, start, end, kind):
        name = tag.get_property("name")
        if not name:
            sets = [p.name[:-4] for p in tag.list_properties()
                    if p.name.endswith("-set") and tag.get_property(p.name)]
            name = "anon(prio=%d,%s)" % (tag.get_priority(), "+".join(sets))
        self.calls.append((kind, name, start.get_line(), end.get_line(),
                           end.get_offset() - start.get_offset()))

    def take(self):
        c = self.calls
        self.calls = []
        return c

    def stop(self):
        for i in self.ids:
            self.buf.disconnect(i)


def longest_line_near(buf, frac, min_len=800):
    """A long paragraph (line) near fraction ``frac`` of the document."""
    n = buf.get_line_count()
    target = int(n * frac)
    for delta in range(n):
        for ln in (target + delta, target - delta):
            if 0 <= ln < n:
                _, it = buf.get_iter_at_line(ln)
                if it.get_chars_in_line() >= min_len:
                    return ln
    return target


def place(buf, where):
    if where == "start":
        _, it = buf.get_iter_at_line(min(2, buf.get_line_count() - 1))
        end = it.copy()
        end.forward_to_line_end()
        # middle of the first paragraph
        it.set_line_offset(min(it.get_chars_in_line() // 2, 400))
    elif where == "end":
        it = buf.get_end_iter()
    elif where == "table":
        found = buf.get_start_iter().forward_search("| tcell 15 ", 0, None)
        if found is None:
            return False
        it = found[1]
    else:  # "paragraph": middle of a ~1000 char paragraph mid-document
        ln = longest_line_near(buf, 0.5)
        _, it = buf.get_iter_at_line(ln)
        it.set_line_offset(it.get_chars_in_line() // 2)
        if not it.ends_word():
            it.forward_word_end()
    buf.place_cursor(it)
    return True


def settled(win, view):
    m = getattr(view, "markup", None)
    s = getattr(view, "spell", None)
    return (m is None or m.is_idle()) and (s is None or s.is_idle())


def make_plain_view(win, enye_view):
    """A plain GtkSource.View with Enye's look, put where Enye's view is."""
    plain = GtkSource.View()
    for p in ("wrap-mode", "pixels-above-lines", "pixels-below-lines",
              "pixels-inside-wrap", "left-margin", "right-margin",
              "top-margin", "bottom-margin", "indent-on-tab"):
        plain.set_property(p, enye_view.get_property(p))
    for cls in enye_view.get_css_classes():
        plain.add_css_class(cls)
    plain.get_buffer().set_text(enye_view.get_buffer().get_text(
        *enye_view.get_buffer().get_bounds(), True))
    tabs = enye_view.get_tabs()
    if tabs is not None:
        plain.set_tabs(tabs)
    if PARAMS.get("plain_scheme", True):
        plain.get_buffer().set_style_scheme(enye_view.get_buffer().get_style_scheme())
    parent = enye_view.get_parent()   # GtkScrolledWindow (maybe via viewport)
    while parent is not None and not isinstance(parent, Gtk.ScrolledWindow):
        parent = parent.get_parent()
    parent.set_child(plain)
    plain.grab_focus()
    return plain


def apply_variants(win, view, variants):
    """A/B switches: remove or change one Enye component at a time."""
    from enye.helpers import App
    done = []
    buf = view.get_buffer()
    for v in variants:
        if v == "no_markup":
            view.markup.stop()
        elif v == "markup_prio_high":
            view.markup.PRIORITY_EDIT = GLib.PRIORITY_HIGH_IDLE
        elif v == "no_stats":
            sh = win.editor.stats_handler
            for h in sh._handler_ids:
                if sh.buffer.handler_is_connected(h):
                    sh.buffer.disconnect(h)
        elif v == "no_window_changed":
            buf.disconnect(win.text_changed_handler_id)
        elif v == "no_inhibit":
            App().inhibitor.inhibit = lambda *a: None
        elif v == "no_search":
            sb = win.searchbar
            ctx = sb.search_context
            sb.search_context = None
            ctx.run_dispose()
        elif v == "no_scroll":
            view.smooth_scroll_to = lambda *a: None
            view._scroll_after_frame = lambda: setattr(view, "_scroll_idle_id", None)
        elif v == "no_spell":
            view.spell.stop()
        elif v == "no_blink":
            Gtk.Settings.get_default().set_property("gtk-cursor-blink", False)
        elif v == "no_hl_line":
            view.set_highlight_current_line(False)
        else:
            raise ValueError(v)
        done.append(v)
    return done


# ---- scenario --------------------------------------------------------------

@scenario
def breakdown(app, win, result):
    shim = Shim()
    result["shim"] = shim.ok
    view = win.textview
    buf = view.get_buffer()
    if PARAMS.get("win_size"):
        w, h = PARAMS["win_size"]
        win.set_default_size(w, h)
    ok = yield from wait_until(lambda: wd.doc_loaded(win, PARAMS.get("min_chars", 1)), 60000)
    result["loaded"] = ok
    yield 1500
    yield from wait_until(lambda: settled(win, view), 60000)
    yield PARAMS.get("settle_ms", 3000)

    mode = PARAMS.get("mode", "enye")
    if mode in ("plain", "plain_styled"):
        view = make_plain_view(win, view)
        buf = view.get_buffer()
        if mode == "plain_styled":
            # Enye's styling engine only: same tags as Enye, nothing else.
            from enye.text_view_markup_handler import MarkupHandler
            view.markup = MarkupHandler(view)
            yield from wait_until(lambda: view.markup.is_idle(), 60000)
        yield 3000
    result["mode"] = mode
    result["variants"] = apply_variants(win, view, PARAMS.get("variants", []))
    result["view_size"] = [view.get_width(), view.get_height()]
    result["margins"] = [view.get_left_margin(), view.get_right_margin()]
    result["font"] = view.get_pango_context().get_font_description().to_string()
    result["chars"] = buf.get_char_count()
    result["lines"] = buf.get_line_count()
    result["renderer"] = type(win.get_renderer()).__name__
    result["css"] = view.get_css_classes()
    if hasattr(view, "markup"):
        result["markup_tags"] = len(view.markup._markup_tags)

    interval = PARAMS.get("interval_ms", 60)
    chars = PARAMS.get("chars", 60)
    text = PARAMS.get("text", "lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor ")
    text = (text * (chars // len(text) + 1))[:chars]
    use_signal = PARAMS.get("use_signal", True)
    tagtrace = TagTrace(buf) if PARAMS.get("tagtrace") else None
    markup = getattr(view, "markup", None)

    prof = None
    if PARAMS.get("cprofile"):
        import cProfile
        prof = cProfile.Profile()

    if markup is not None and shim.ok:
        orig_idle = markup._on_idle

        def marked_idle():
            shim.mark(-3)
            try:
                return orig_idle()
            finally:
                shim.mark(-4)
        markup._on_idle = marked_idle
    if hasattr(view, "smooth_scroll_to") and shim.ok:
        orig_scroll = view.smooth_scroll_to

        def marked_scroll(*a):
            shim.mark(-9)
            try:
                return orig_scroll(*a)
            finally:
                shim.mark(-10)
        view.smooth_scroll_to = marked_scroll

    pyspy = None
    result["positions"] = {}
    for where in PARAMS.get("wheres", ["paragraph", "end", "table", "start"]):
        if not place(buf, where):
            result["positions"][where] = {"skipped": True}
            continue
        view.scroll_mark_onscreen(buf.get_insert())
        yield 800
        yield from wait_until(lambda: settled(win, view), 30000)
        if PARAMS.get("pyspy") and pyspy is None:
            import subprocess
            out = os.path.join(PARAMS["pyspy"], "%s-%s.txt" % (PARAMS.get("label", "run"), where))
            dur = int(chars * interval / 1000) + 2
            pyspy = subprocess.Popen(
                [PARAMS.get("pyspy_bin", "py-spy"), "record", "--native",
                 "--pid", str(os.getpid()), "--rate", str(PARAMS.get("pyspy_rate", 1000)),
                 "--format", "raw", "--duration", str(dur), "-o", out],
                stdout=open(out + ".log", "w"), stderr=subprocess.STDOUT)
            yield 1500
        probe = FrameProbe(win, shim)
        probe.active = True
        shim.lengths()
        if tagtrace:
            tagtrace.take()
        shim.events()
        ev_sample = None
        per = []
        lens_per = []
        tags_per = []
        n_slices0 = len(markup.slice_times) if markup else 0
        last = None
        if prof:
            prof.enable()
        for ch in text:
            if len(per) == 8:
                ev_sample = shim.events()
            elif len(per) == 5:
                shim.events()
            shim.mark(-1)
            c0, e0, w0 = time.thread_time(), shim.ext_s(), time.perf_counter()
            if last is not None:
                last["total"] = (c0 - last["c0"]) * 1e3
                last["pango_total"] = (e0 - last["e0"]) * 1e3
                last["wall_end"] = w0
                per.append(last)
                lens_per.append([x for x in shim.lengths() if x >= 200])
                if tagtrace:
                    tags_per.append(tagtrace.take())
            if use_signal:
                view.emit("insert-at-cursor", ch)
            else:
                buf.begin_user_action()
                buf.insert_at_cursor(ch)
                buf.end_user_action()
            c1, e1 = time.thread_time(), shim.ext_s()
            shim.mark(-2)
            last = {"c0": c0, "e0": e0, "w0": w0, "insert": (c1 - c0) * 1e3,
                    "pango_insert": (e1 - e0) * 1e3,
                    "nslices": len(markup.slice_times) if markup else 0}
            yield interval
        if prof:
            prof.disable()
        probe.active = False
        probe.stop()
        # Attribute frames and markup slices to keystrokes.
        slices = list(markup.slice_times)[n_slices0:] if markup else []
        rows = []
        fi = 0
        frames = probe.frames
        prev_ns = n_slices0
        for k in per:
            fr = [f for f in frames if k["w0"] <= f["t"] < k["wall_end"]]
            ns = k["nslices"]
            # slices finished after this keystroke's insert, before the next
            k_slices = []
            rows.append(k)
            k["frames"] = len(fr)
            for ph in ("update", "layout", "paint", "pango_layout", "pango_paint", "pango_update"):
                k[ph] = sum(f[ph] for f in fr)
            painted = [f for f in fr if f["painted"] and f["paint"] > 0.05]
            k["latency"] = (painted[0]["t_end"] - k["w0"]) * 1e3 if painted else float("nan")
        # markup slice time per keystroke: slice_times indexes between the
        # keystroke's nslices (taken right after insert) and the next one's.
        all_slices = list(markup.slice_times) if markup else []
        base = len(all_slices) - (len(slices))
        for i, k in enumerate(per):
            a = k["nslices"] - n_slices0
            b = (per[i + 1]["nslices"] - n_slices0) if i + 1 < len(per) else len(slices)
            k["markup"] = sum(slices[a:b]) * 1e3 if markup else 0.0
            k["pango_idle"] = k["pango_total"] - k["pango_insert"] - k["pango_layout"] - k["pango_paint"] - k["pango_update"]
            k["rest"] = k["total"] - k["insert"] - k["markup"] - k["update"] - k["layout"] - k["paint"]
        # Skip the first 5 keystrokes (warm-up: cursor line, caches).
        use = per[5:]
        rec = {}
        rec["latency"] = summarize([k["latency"] for k in use if k["latency"] == k["latency"]])
        for key in ("total", "insert", "markup", "update", "layout", "paint", "rest",
                    "pango_total", "pango_insert", "pango_idle", "pango_layout", "pango_paint",
                    "frames"):
            rec[key] = summarize([k[key] for k in use])
        rec["long_layouts_per_key"] = summarize([len(x) for x in lens_per[5:]])
        rec["layout_lengths_sample"] = lens_per[5:10]
        rec["events_sample"] = ev_sample
        if tagtrace:
            rec["tag_calls_per_key"] = summarize([len(t) for t in tags_per[5:]])
            rec["tag_sample"] = tags_per[5:8]
        rec["raw_total"] = [round(k["total"], 2) for k in use]
        rec["raw_rows"] = [[round(k[x], 2) for x in ("total", "insert", "markup", "update", "layout", "paint", "rest", "pango_total")] for k in use]
        result["positions"][where] = rec
        if pyspy is not None:
            pyspy.wait()
            pyspy = None
        # undo the typing to keep positions comparable
        yield 500
    if tagtrace:
        tagtrace.stop()
    if prof:
        import io
        import pstats
        out = io.StringIO()
        st = pstats.Stats(prof, stream=out)
        st.sort_stats("cumulative").print_stats(45)
        st.sort_stats("tottime").print_stats(30)
        result["cprofile"] = out.getvalue()
    if markup:
        result["markup_stats"] = dict(markup.stats)


@scenario
def search_smoke(app, win, result):
    """Search still works with a context created on demand."""
    yield from wait_until(lambda: wd.doc_loaded(win, 1), 60000)
    yield 1000
    sb = win.searchbar
    buf = win.textview.get_buffer()
    result["context_closed"] = sb.search_context is None
    sb.search_mode_enabled = True
    yield 300
    sb.search_entry.set_text("tcell 1")
    yield 1500
    result["count"] = sb.search_context.get_occurrences_count() if sb.search_context else None
    buf.place_cursor(buf.get_start_iter())
    sb.forward_search(None)
    yield 800
    s, e = buf.get_selection_bounds()
    result["selected"] = buf.get_text(s, e, True)
    sb.replace_entry.set_text("TCELL 1")
    sb.replace_clicked(None)
    yield 800
    result["replaced"] = "TCELL 1" in buf.get_text(*buf.get_bounds(), True)
    sb.hide()
    yield 300
    result["context_after_close"] = sb.search_context is None
    buf.insert_at_cursor("abc")
    yield 300
    sb.search_mode_enabled = True
    yield 1000
    result["count_reopen"] = sb.search_context.get_occurrences_count() if sb.search_context else None


if __name__ == "__main__":
    sys.exit(wd.main())
