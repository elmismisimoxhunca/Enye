"""Runs tests/spell/driver.py scenarios in the real application, with the
isolation of tests/watchdog/harness.py (private D-Bus session, Xvfb, temporary
XDG directories, in-memory GSettings, cairo renderer)."""

import os
import sys

import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# tests/watchdog/harness.py, loaded under another name (this module is also
# called "harness").
_spec = importlib.util.spec_from_file_location(
    "watchdog_harness", os.path.join(HERE, "..", "watchdog", "harness.py"))
wd_harness = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd_harness)

from gen_docs import write as write_docs  # noqa: E402,F401  (re-exported for tests)


class SpellAppRun(wd_harness.AppRun):
    def __init__(self, *args, **kwargs):
        # Parallel runs share one build directory: build one at a time.
        import fcntl
        with open(os.path.join(wd_harness._base_tmp(), "enye-spell-build.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            super().__init__(*args, **kwargs)
        self.cmd = [os.path.join(HERE, "driver.py") if c.endswith(os.path.join("watchdog", "driver.py")) else c
                    for c in self.cmd]


def run(scenario, files=(), env=None, params=None, timeout=600):
    app = SpellAppRun(scenario, files, env, params).start()
    try:
        return app.wait(timeout)
    finally:
        app.cleanup()


if __name__ == "__main__":
    # Manual use: harness.py SCENARIO FILE [json params]
    import json
    res = run(sys.argv[1], [f for f in sys.argv[2:3] if f], params=json.loads(sys.argv[3]) if len(sys.argv) > 3 else {})
    print(json.dumps(res, indent=1))
