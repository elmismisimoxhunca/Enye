"""Run Enye from the source tree with a scripted scenario.

Usage: python app_harness.py SCENARIO.py [files...]

The scenario module defines ``steps(app, out)``, a generator that yields the
number of seconds to wait before its next step; ``out(**data)`` prints a JSON
line on stdout. The process quits when the generator ends (unless it yields
None, which means: keep running until killed).

Environment (set by conftest.py): ENYE_BUILD_DIR (meson build dir),
ENYE_PKG_ROOT (directory containing the ``enye`` package with config.py),
plus private XDG_* dirs and GSETTINGS_BACKEND=memory.
"""
import importlib.util
import json
import os
import sys

sys.path.insert(0, os.environ["ENYE_PKG_ROOT"])

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib  # noqa: E402

resource = Gio.resource_load(
    os.path.join(os.environ["ENYE_BUILD_DIR"], "data", "enye.gresource"))
Gio.Resource._register(resource)

from enye.application import Application  # noqa: E402


def out(**data):
    sys.stdout.write(json.dumps(data) + "\n")
    sys.stdout.flush()


def main():
    spec = importlib.util.spec_from_file_location("scenario", sys.argv[1])
    scenario = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scenario)

    app = Application("app.enye.Enye")
    # Never talk to a real Enye instance on the session bus.
    app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
    state = {}

    def advance():
        try:
            delay = next(state["gen"])
        except StopIteration:
            out(event="done")
            for window in app.get_windows():
                window.close_anyway = True
            app.quit()
            return False
        except Exception as error:  # report, then quit with failure
            import traceback
            out(event="error", error=repr(error),
                trace=traceback.format_exc())
            app.quit()
            return False
        if delay is None:
            return False
        GLib.timeout_add(int(delay * 1000), advance)
        return False

    def on_activate(*_args):
        if "gen" not in state:
            state["gen"] = scenario.steps(app, out)
            GLib.timeout_add(300, advance)

    app.connect_after("activate", on_activate)
    app.run([sys.argv[0]] + sys.argv[2:])


if __name__ == "__main__":
    main()
