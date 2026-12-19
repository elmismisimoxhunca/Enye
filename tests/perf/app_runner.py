"""In-app side of tests/perf: runs inside the real Enye application
(started by harness.py) and drives a scenario from driver.py, a generator
``fn(app, win, result)`` that yields milliseconds to wait and fills
``result``, written as JSON to $ENYE_TEST_RESULT before the app quits.

The build to import comes from $ENYE_PERF_PYTHON_PATH and
$ENYE_PERF_GRESOURCE (set by harness.py from enye_harness.targets).
"""

import json
import os
import sys
import traceback

sys.path.insert(1, os.environ["ENYE_PERF_PYTHON_PATH"])

import gi  # noqa: E402
gi.require_version('Gtk', '4.0')
from gi.repository import Gio, GLib  # noqa: E402

Gio.Resource._register(Gio.resource_load(os.environ["ENYE_PERF_GRESOURCE"]))

from enye import config, watchdog  # noqa: E402
from enye.application import Application  # noqa: E402

PARAMS = json.loads(os.environ.get("ENYE_TEST_PARAMS", "{}"))

SCENARIOS = {}


def scenario(fn):
    SCENARIOS[fn.__name__] = fn
    return fn


def wait_until(cond, timeout_ms, step=50):
    """``ok = yield from wait_until(cond, timeout_ms)``."""
    waited = 0
    while not cond():
        if waited >= timeout_ms:
            return False
        yield step
        waited += step
    return True


def doc_loaded(win, min_chars):
    return win.textview.get_buffer().get_char_count() >= min_chars


def main(argv):
    name, files = argv[1], argv[2:]
    fn = SCENARIOS[name]
    # Settings live in memory (GSETTINGS_BACKEND=memory), never the user's.
    from enye.settings import Settings
    for key, value in PARAMS.get("settings", {}).items():
        Settings.new().set_value(key, GLib.Variant("b" if isinstance(value, bool) else "s", value))
    app = Application(config.APP_ID)
    result = {"scenario": name}
    state = {}

    def finish():
        rec = watchdog.get_recorder()
        result["recorder_events_total"] = len(rec.events) if rec else None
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
    return app.run([argv[0]] + files)
