"""Standard scenarios (run inside the editor process by agent.py).

A scenario is a generator function taking a ``Session``. Parameters come
from ``s.params`` (the ``params=`` dict passed to ``Editor.run``).
"""

import time

# Spanish-like text with accents, typed by the typing scenarios.
SAMPLE = ("El niño pequeño corrió por la montaña, y después escribió "
          "una canción sobre el corazón del año. ")


def _text(n, base=SAMPLE):
    return (base * (n // len(base) + 1))[:n]


def noop(s):
    """Open the document, settle, quit."""
    yield 0.1


def idle(s):
    """Stay idle for params['seconds'] (default 5): measures idle CPU."""
    yield from s.wait(s.params.get("seconds", 5))


def typing(s):
    """Type params['chars'] characters at params['cps'] at params['where']."""
    p = s.params
    yield from s.type(_text(p.get("chars", 200)), cps=p.get("cps", 40),
                      where=p.get("where", "middle"))


def typing_positions(s):
    """Type a burst at each of start/middle/end/table (if any) and record
    per-position stats under labels type@<where>."""
    p = s.params
    wheres = p.get("wheres", ["start", "middle", "paragraph", "end", "table"])
    for where in wheres:
        try:
            s.place(where)
        except ValueError:
            continue
        yield from s.settle(300, timeout=20)
        yield from s.type(_text(p.get("chars", 120)), cps=p.get("cps", 20),
                          label=f"type@{where}")


def stress_typing(s):
    """40 keys/s for params['seconds'] (default 60): typing with ~1/6
    backspaces, a newline every ~80 chars."""
    p = s.params
    cps = p.get("cps", 40)
    n = int(cps * p.get("seconds", 60))
    s.place(p.get("where", "middle"))
    text = _text(n)
    period = 1.0 / cps
    start = time.perf_counter()
    for i in range(n):
        deadline = start + i * period
        delay = deadline - time.perf_counter()
        if delay > 0:
            yield delay
        if i % 6 == 5:
            s._timed("stress_key", lambda: _bs(s), kind="key")
        elif i % 80 == 79:
            s._timed("stress_key", lambda: s._commit("\n"), kind="key")
        else:
            s._timed("stress_key", lambda: s._commit(text[i]), kind="key")
        s.records["stress_key"][-1]["late_ms"] = (time.perf_counter() - deadline) * 1000
    yield period
    s._close_cpu_window("stress_key")
    yield from s._wait_settled("stress_key")


def _bs(s):
    b = s.buffer
    b.begin_user_action()
    it = b.get_iter_at_mark(b.get_insert())
    b.backspace(it, True, True)
    b.end_user_action()


def backspace_repeat(s):
    """Key-repeat backspace: params['count'] (300) at params['cps'] (33)."""
    p = s.params
    yield from s.backspace(p.get("count", 300), cps=p.get("cps", 33),
                           where=p.get("where", "paragraph"))


def paste_undo(s):
    """Paste params['kb'] (500) KB in the middle, undo, redo, undo."""
    p = s.params
    size = int(p.get("kb", 500) * 1024)
    chunk = ("Párrafo pegado con **negritas**, *cursivas* y `código`. " * 20 + "\n\n")
    text = _text(size, chunk)
    before = s.char_count
    yield from s.paste(text, where=p.get("where", "middle"))
    yield from s.settle(500, timeout=60)
    yield from s.undo()
    yield from s.settle(500, timeout=60)
    s.record("undo_restored", s.char_count == before)
    yield from s.redo()
    yield from s.settle(500, timeout=60)
    s.record("redo_restored", s.char_count == before + len(text))
    yield from s.undo()
    yield from s.settle(500, timeout=60)
    s.record("chars_end", s.char_count)


def cursor_jumps(s):
    """Rapid cursor jumps + held arrow keys + wheel scrolling."""
    p = s.params
    yield from s.jumps(p.get("jumps", 300), rate=p.get("rate", 30))
    yield from s.arrows(p.get("arrows", 200), rate=30)
    yield from s.scrolls(p.get("scrolls", 200), rate=30)


def select_all_type(s):
    """Select all and type over it, then undo (whole-document replace)."""
    yield from s.select_all()
    yield from s.wait(0.2)
    yield from s.type("x", cps=10, label="type_over_selection")
    yield from s.settle(500, timeout=60)
    yield from s.undo()
    yield from s.settle(500, timeout=60)


def mixed_session(s):
    """Mixed activity for params['minutes'] (default 20): typing bursts,
    pauses, backspaces, jumps, scrolls, paste+undo, preview toggles.
    Records a resource sample per minute in custom['per_minute'].

    Like a writer, about a third of the typing bursts end a paragraph
    (params['paragraph_breaks'], default True). Without breaks every burst
    lengthens the paragraph at the cursor: after 20 minutes it is several
    thousand characters long, and since GTK lays out (and Enye styles and
    spell checks) a whole paragraph per keystroke, the cost per key grows
    with it (8 ms at 300 characters, 25 ms at 10 000, 46 ms at 20 000 on
    the test machine). That is a performance property measured by the perf
    suite, not resource growth, which is what this session checks."""
    p = s.params
    minutes = p.get("minutes", 20)
    preview = p.get("preview", False)
    breaks = p.get("paragraph_breaks", True)
    if "spellcheck" in p:
        from enye.settings import Settings  # pylint: disable=import-outside-toplevel
        Settings.new().set_boolean("spellcheck", bool(p["spellcheck"]))
    t_end = time.perf_counter() + minutes * 60
    per_minute = []
    next_mark = time.perf_counter() + 60
    rng = s.rng
    cycle = 0
    timeline = []            # (seconds, action, chars, rss_kb): to correlate RSS jumps
    t0 = time.perf_counter()
    while time.perf_counter() < t_end:
        cycle += 1
        what = rng.random()
        smp = s.sample()
        timeline.append((round(time.perf_counter() - t0, 1),
                         ["type", "backspace", "jumps", "scroll", "paste+undo",
                          "preview" if preview else "pause", "pause"][sum(what >= x for x in
                                                  (0.45, 0.60, 0.70, 0.80, 0.85, 0.90))],
                         s.char_count, smp.get("rss_self_kb")))
        if what < 0.45:
            text = _text(rng.randint(40, 200))
            if breaks and rng.random() < 0.35:
                text = text.rstrip() + "\n\n"
            yield from s.type(text, cps=rng.choice([10, 20, 40]),
                              where=rng.choice([None, None, "middle", "end", rng.random()]),
                              label="session_type")
        elif what < 0.60:
            yield from s.backspace(rng.randint(5, 40), cps=33, label="session_backspace")
        elif what < 0.70:
            yield from s.jumps(rng.randint(5, 30), rate=20, label="session_jump")
        elif what < 0.80:
            yield from s.scrolls(rng.randint(20, 100), rate=30, label="session_scroll")
        elif what < 0.85:
            yield from s.paste(_text(rng.randint(1000, 20000)), label="session_paste")
            yield from s.wait(1)
            yield from s.undo(label="session_undo")
        elif what < 0.90 and preview:
            yield from s.toggle_preview(label="session_preview")
            yield from s.wait(2)
        else:
            yield from s.wait(rng.uniform(1, 5))
        if time.perf_counter() >= next_mark:
            per_minute.append(s.sample())
            next_mark += 60
    if preview and s.window.props.preview:
        yield from s.toggle_preview(False)
    per_minute.append(s.sample())
    s.record("per_minute", per_minute)
    s.record("timeline", timeline)
    s.record("cycles", cycle)
    s.record("longest_line", max(len(line) for line in s.text.split("\n")))


def stay_alive(s):
    """For hygiene tests: optionally open the preview, then idle; the
    runner sends signals."""
    if s.params.get("preview"):
        yield from s.toggle_preview(True)
        yield from s.wait(s.params.get("preview_wait", 3))
    yield from s.type("hola ", cps=20)
    yield 0.5
