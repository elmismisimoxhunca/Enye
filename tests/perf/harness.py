"""Runs tests/perf/driver.py scenarios in the real application.

Isolation as in tests/watchdog/harness.py (private D-Bus, temporary XDG
dirs, in-memory GSettings). Two displays:

  xvfb  (default) private Xvfb, GSK_RENDERER=cairo
  real  the user's DISPLAY (:0), default renderer (GL), short-lived window

    python3 tests/perf/harness.py DOC [json params] [--display real]
        [--renderer NAME] [--no-shim] [--label L]
"""

import json
import os
import subprocess
import sys

import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "watchdog_harness", os.path.join(HERE, "..", "watchdog", "harness.py"))
wd_harness = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd_harness)

SHIM_SRC = os.path.join(HERE, "shim", "pangoshim.c")
SHIM = os.path.join(HERE, "shim", "pangoshim.so")
MESA_CACHE = os.path.expanduser("~/.cache/enye-test-mesa")


def build_shim():
    if (not os.path.exists(SHIM)
            or os.path.getmtime(SHIM) < os.path.getmtime(SHIM_SRC)):
        subprocess.run(["gcc", "-O2", "-shared", "-fPIC", "-o", SHIM, SHIM_SRC,
                        "-ldl", "-lpthread"], check=True)
    return SHIM


class PerfAppRun(wd_harness.AppRun):
    def __init__(self, scenario, files=(), params=None, display="xvfb",
                 renderer=None, shim=True):
        import fcntl
        with open(os.path.join(wd_harness._base_tmp(), "enye-perf-build.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            super().__init__(scenario, files, None, params)
        os.makedirs(MESA_CACHE, exist_ok=True)
        self.env["MESA_SHADER_CACHE_DIR"] = MESA_CACHE
        self.env["HOME"] = os.path.join(self.tmp, "home")
        os.makedirs(self.env["HOME"], exist_ok=True)
        py = [sys.executable, os.path.join(HERE, "driver.py"), scenario, *files]
        if shim:
            py = ["env", "LD_PRELOAD=" + build_shim()] + py
        bus = [c for c in self.cmd if c.startswith("--config-file=")][0]
        if display == "real":
            self.env["DISPLAY"] = os.environ.get("DISPLAY", ":0") or ":0"
            if "XAUTHORITY" in os.environ:
                self.env["XAUTHORITY"] = os.environ["XAUTHORITY"]
            if renderer:
                self.env["GSK_RENDERER"] = renderer
            else:
                self.env.pop("GSK_RENDERER", None)
            self.cmd = ["dbus-run-session", bus, "--"] + py
        else:
            if renderer:
                self.env["GSK_RENDERER"] = renderer
            self.cmd = ["dbus-run-session", bus, "--", "xvfb-run", "-a", "-s",
                        "-screen 0 1400x1000x24"] + py


def run(scenario, files=(), params=None, timeout=900, **kw):
    app = PerfAppRun(scenario, files, params, **kw).start()
    try:
        return app.wait(timeout)
    except RuntimeError:
        print(app.app_log(), file=sys.stderr)
        raise
    finally:
        log = app.app_log()
        app.cleanup()
        if os.environ.get("ENYE_PERF_LOG"):
            print(log[-3000:], file=sys.stderr)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("doc")
    ap.add_argument("params", nargs="?", default="{}")
    ap.add_argument("--display", default="xvfb")
    ap.add_argument("--renderer")
    ap.add_argument("--no-shim", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args()
    params = json.loads(a.params)
    params.setdefault("settings", {}).setdefault("spellcheck", False)
    res = run("breakdown", [a.doc], params, display=a.display,
              renderer=a.renderer, shim=not a.no_shim)
    res["load"] = os.getloadavg()
    s = json.dumps(res, indent=1)
    if a.out:
        with open(a.out, "w") as f:
            f.write(s)
    print(s)
