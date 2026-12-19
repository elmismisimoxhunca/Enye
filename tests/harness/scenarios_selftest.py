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


def report_env_and_settings(s):
    """What the run's environment and GSettings look like inside the editor."""
    import os
    yield 0.05
    s.record("env", {k: os.environ.get(k) for k in s.params.get("env_keys", [])})
    settings = s.app.get_active_window().settings if hasattr(
        s.app.get_active_window(), "settings") else None
    if settings is not None:
        s.record("settings", {k: settings.get_value(k).unpack()
                              for k in s.params.get("setting_keys", [])})
