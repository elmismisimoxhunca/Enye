"""Runs tests/perf/driver.py scenarios in the real application.

Isolation comes from the shared harness (tests/harness, imported as
enye_harness): a private D-Bus with no activatable services, a fresh HOME
and XDG_* profile per run, in-memory GSettings, every process tagged with
ENYE_TEST_TAG and killed by PID afterwards. Two displays:

  xvfb  (default) a private Xvfb, GSK_RENDERER=cairo
  real  the user's DISPLAY (:0), GTK's default renderer, short-lived window
        (only the display is shared; bus, HOME/XDG and settings stay private)

    python3 tests/perf/harness.py DOC [json params] [--display real]
        [--renderer NAME] [--no-shim] [--out FILE]
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "harness"))
from _loader import load  # noqa: E402

enye_harness = load()
from enye_harness import environment, procfs, targets  # noqa: E402

SHIM_SRC = os.path.join(HERE, "shim", "pangoshim.c")
SHIM = os.path.join(HERE, "shim", "pangoshim.so")
_TARGETS = {}


def build_shim():
    if (not os.path.exists(SHIM)
            or os.path.getmtime(SHIM) < os.path.getmtime(SHIM_SRC)):
        subprocess.run(["gcc", "-O2", "-shared", "-fPIC", "-o", SHIM, SHIM_SRC,
                        "-ldl", "-lpthread"], check=True)
    return SHIM


def target(src=None):
    """The Enye build of *src* (default: this tree), built once per process."""
    key = str(src or "")
    if key not in _TARGETS:
        _TARGETS[key] = targets.enye(src)
    return _TARGETS[key]


class PerfRun:
    """One application run with a scenario from driver.py, in its own
    sandbox (Xvfb or the real display, private bus, fresh profile)."""

    def __init__(self, scenario, files=(), params=None, display="xvfb",
                 renderer=None, shim=True, src=None):
        self.target = target(src)
        self.sandbox = environment.Sandbox(screen="1400x1000x24")
        self.sandbox.real_display = display == "real"
        self.tmp = Path(tempfile.mkdtemp(prefix="enye-perf-run-"))
        self.tag = uuid.uuid4().hex
        self.result_path = self.tmp / "result.json"
        self.scenario, self.files, self.params = scenario, list(files), params or {}
        self.renderer, self.shim = renderer, shim
        self.proc = None

    def start(self):
        self.sandbox.start()
        env = self.sandbox.env_for(self.target,
                                   environment.make_profile(self.tmp / "profile"))
        env.update({
            "ENYE_PERF_PYTHON_PATH": self.target.python_path,
            "ENYE_PERF_GRESOURCE": self.target.gresource,
            "ENYE_TEST_TAG": self.tag,
            "ENYE_TEST_RESULT": str(self.result_path),
            "ENYE_TEST_PARAMS": json.dumps(self.params),
            "ENYE_STALL_LOG": str(self.tmp / "stalls.log"),
        })
        if self.renderer:
            env["GSK_RENDERER"] = self.renderer
            if self.renderer != "cairo":
                env.pop("GDK_DISABLE", None)
        if self.shim:
            env["LD_PRELOAD"] = build_shim()
        cmd = [sys.executable, os.path.join(HERE, "driver.py"), self.scenario, *self.files]
        self.log = open(self.tmp / "app.log", "w")
        self.proc = subprocess.Popen(cmd, env=env, stdout=self.log,
                                     stderr=subprocess.STDOUT,
                                     start_new_session=True,
                                     preexec_fn=procfs.die_with_parent)
        return self

    def wait(self, timeout):
        try:
            self.proc.wait(timeout=timeout)
        finally:
            self.log.close()
        if not self.result_path.exists():
            raise RuntimeError("no result; app log:\n" + self.app_log())
        return json.loads(self.result_path.read_text())

    def app_log(self):
        try:
            return (self.tmp / "app.log").read_text()[-6000:]
        except OSError:
            return ""

    def cleanup(self):
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.proc.wait()
        # Everything that inherited our tag, wherever it was reparented.
        for _ in range(3):
            pids = procfs.tagged(self.tag)
            if not pids:
                break
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            time.sleep(0.1)
        self.sandbox.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)


def run(scenario, files=(), params=None, timeout=900, **kw):
    app = PerfRun(scenario, files, params, **kw)
    try:
        app.start()
        return app.wait(timeout)
    except (RuntimeError, subprocess.TimeoutExpired):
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
