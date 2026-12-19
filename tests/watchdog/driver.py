"""LEGACY runner, kept only for tests/perf (its harness.py/driver.py load
this file and ../watchdog/harness.py by path). The watchdog tests no longer
use it: they run through the shared harness (tests/harness) with
scenarios_watchdog.py. Delete this file and harness.py when tests/perf
moves to enye_harness.

Runs inside the real Enye application (started by harness.py) and drives a
scenario: a generator that yields milliseconds to wait and fills
``result``, written as JSON to $ENYE_TEST_RESULT before the app quits.
"""

import json
import os
import sys
import time
import traceback

PREFIX = os.environ["ENYE_PREFIX"]
sys.path.insert(1, os.path.join(PREFIX, "share", "enye", "python"))

import gi  # noqa: E402
gi.require_version('Gtk', '4.0')
from gi.repository import Gio, GLib  # noqa: E402

Gio.Resource._register(Gio.resource_load(os.path.join(PREFIX, "share", "enye", "enye.gresource")))

from enye import config, watchdog, child_processes  # noqa: E402
from enye.application import Application  # noqa: E402

PARAMS = json.loads(os.environ.get("ENYE_TEST_PARAMS", "{}"))

SCENARIOS = {}


def scenario(fn):
    SCENARIOS[fn.__name__] = fn
    return fn


# ---- helpers ---------------------------------------------------------------

def stall_mark():
    rec = watchdog.get_recorder()
    return len(rec.events) if rec else 0


def stalls_since(mark):
    rec = watchdog.get_recorder()
    return list(rec.events)[mark:] if rec else []


def wait_until(cond, timeout_ms, step=50):
    """yield from wait_until(...) -> True if cond() became true."""
    waited = 0
    while not cond():
        if waited >= timeout_ms:
            return False
        yield step
        waited += step
    return True


def type_text(win, text, interval_ms):
    buf = win.textview.get_buffer()
    for ch in text:
        buf.begin_user_action()
        buf.insert_at_cursor(ch)
        buf.end_user_action()
        yield interval_ms


def doc_loaded(win, min_chars):
    return win.textview.get_buffer().get_char_count() >= min_chars


def main():
    name = sys.argv[1]
    files = sys.argv[2:]
    fn = SCENARIOS[name]
    # Settings live in memory (GSETTINGS_BACKEND=memory), never the user's.
    from enye.settings import Settings
    for key, value in PARAMS.get("settings", {}).items():
        Settings.new().set_value(key, GLib.Variant("b" if isinstance(value, bool) else "s", value))
    app = Application(config.APP_ID)
    result = {"scenario": name}
    state = {}

    def finish():
        result["recorder_events_total"] = len(watchdog.get_recorder().events) \
            if watchdog.get_recorder() else None
        with open(os.environ["ENYE_TEST_RESULT"], "w") as f:
            json.dump(result, f, indent=1, default=str)
        for window in app.get_windows():
            window.destroy()
        app.quit()
        return GLib.SOURCE_REMOVE

    def step():
        try:
            delay = next(state["gen"])
        except StopIteration:
            GLib.idle_add(finish)
            return GLib.SOURCE_REMOVE
        except Exception:  # pylint: disable=broad-except
            result["error"] = traceback.format_exc()
            GLib.idle_add(finish)
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(max(1, int(delay)), step)
        return GLib.SOURCE_REMOVE

    def start(*_args):
        if "gen" in state:
            return
        win = app.get_active_window() or app.get_windows()[0]
        state["gen"] = fn(app, win, result)
        GLib.timeout_add(500, step)

    app.connect_after("activate", start)
    app.connect_after("open", lambda *a: start())
    return app.run([sys.argv[0]] + files)


if __name__ == "__main__":
    sys.exit(main())
