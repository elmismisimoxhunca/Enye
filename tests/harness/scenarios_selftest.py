"""Scenarios used by test_harness_gui.py to check the probes themselves."""

import time


def block_main_loop(s):
    yield from s.wait(0.3)
    time.sleep(s.params.get("seconds", 0.6))     # freeze the main loop
    yield from s.wait(0.5)


def raise_error(s):
    yield 0.1
    raise RuntimeError("boom from scenario")


def wait_forever(s):
    while True:
        yield 1.0


def record_things(s):
    yield from s.type("abc", cps=20, where="end")
    s.record("tail", s.text[-3:])
    s.record("cursor", s.cursor)
    yield from s.undo()
    s.record("after_undo_tail", s.text[-3:])


def emit_and_park(s):
    import os
    yield from s.type("xyz", cps=30, where="end")
    s.emit(event="typed", pid=os.getpid(), tail=s.text[-3:])
    yield None          # park: keep running until the test ends it


def steps(app, out):
    """tests/save-style scenario: steps(app, out)."""
    w = app.get_main_windows()[0]
    buf = w.textview.get_buffer()
    buf.insert(buf.get_end_iter(), "fin")
    out(event="typed", tail=w.textview.get_text()[-3:])
    yield 0.2
