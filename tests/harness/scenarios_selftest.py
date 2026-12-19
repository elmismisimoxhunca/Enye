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
