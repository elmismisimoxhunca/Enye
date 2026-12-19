"""Runs tests/startup/driver.py inside the real application and returns its
measurements.

Two modes:

* Virtual display (default): its own D-Bus session and an Xvfb display, as
  the watchdog tests do (tests/watchdog/harness.py). Xvfb only has llvmpipe,
  so the renderer defaults to cairo (override: ENYE_TEST_GSK_RENDERER).
* Real display (ENYE_TEST_REAL_DISPLAY=1): the user's $DISPLAY or
  $WAYLAND_DISPLAY, still with a private D-Bus session, private XDG
  directories and in-memory GSettings. The window is shown for well under a
  second per run. The renderer is GTK's default unless a test asks for one.

Both modes use a Mesa shader cache private to the test session
(MESA_SHADER_CACHE_DIR), warmed by one unmeasured start: with an empty cache
the first frame of the GL renderer compiles its shaders (measured 750-950 ms
on an AMD Renoir), something a user only sees once after a Mesa upgrade.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", ".."))

def _load_watchdog_harness():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "enye_watchdog_harness",
        os.path.join(SRC, "tests", "watchdog", "harness.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wd_harness = _load_watchdog_harness()  # build, D-Bus config

REAL_DISPLAY = os.environ.get("ENYE_TEST_REAL_DISPLAY") == "1"

_shader_cache = None


def shader_cache_dir():
    global _shader_cache
    if _shader_cache is None:
        _shader_cache = tempfile.mkdtemp(prefix="enye-startup-shaders-",
                                         dir=wd_harness._base_tmp())
    return _shader_cache


def gpu_runtime_states():
    """{pci address: runtime_status} for every display-class PCI device."""
    out = {}
    base = "/sys/bus/pci/devices"
    try:
        devices = os.listdir(base)
    except OSError:
        return out
    for dev in devices:
        try:
            with open(os.path.join(base, dev, "class")) as f:
                if not f.read().startswith("0x03"):
                    continue
            with open(os.path.join(base, dev, "power", "runtime_status")) as f:
                out[dev] = f.read().strip()
        except OSError:
            continue
    return out


def wait_for_suspended_gpu(timeout):
    """On a machine with several GPUs, wait until one is runtime-suspended
    (a hybrid laptop's idle dGPU). Returns its PCI address, or None (single
    GPU, no runtime PM, or still awake after ``timeout`` s)."""
    deadline = time.monotonic() + timeout
    while len(gpu_runtime_states()) > 1:
        for dev, state in gpu_runtime_states().items():
            if state == "suspended":
                return dev
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.5)
    return None


class StartupRun:
    def __init__(self, env=None, renderer=None, hold_ms=300, idle_s=0,
                 preview=False):
        self.prefix = wd_harness.ensure_build()
        self.tmp = tempfile.mkdtemp(prefix="enye-startup-test-",
                                    dir=wd_harness._base_tmp())
        self.result_path = os.path.join(self.tmp, "result.json")
        e = dict(os.environ)
        for var in ("CONFIG", "DATA", "STATE", "CACHE"):
            path = os.path.join(self.tmp, var.lower())
            os.makedirs(path, exist_ok=True)
            e["XDG_%s_HOME" % var] = path
        e.update({
            "GSETTINGS_BACKEND": "memory",
            "GSETTINGS_SCHEMA_DIR": os.path.join(self.prefix, "share",
                                                 "glib-2.0", "schemas"),
            "ENYE_PREFIX": self.prefix,
            "ENYE_STALL_LOG": os.path.join(self.tmp, "stalls.log"),
            "ENYE_TEST_RESULT": self.result_path,
            "ENYE_TEST_HOLD_MS": str(hold_ms),
            "ENYE_TEST_IDLE_S": str(idle_s),
            "ENYE_TEST_PREVIEW": "1" if preview else "0",
            "MESA_SHADER_CACHE_DIR": shader_cache_dir(),
            "GTK_A11Y": "none",
            "GDK_DEBUG": "no-portals",
            "GTK_USE_PORTAL": "0",
        })
        e.pop("DBUS_SESSION_BUS_ADDRESS", None)
        e.pop("GSK_RENDERER", None)
        if REAL_DISPLAY:
            if not (e.get("DISPLAY") or e.get("WAYLAND_DISPLAY")):
                raise RuntimeError("ENYE_TEST_REAL_DISPLAY=1 needs a display")
            renderer = renderer or os.environ.get("ENYE_TEST_GSK_RENDERER")
        else:
            e.pop("DISPLAY", None)
            e.pop("WAYLAND_DISPLAY", None)
            e["GDK_BACKEND"] = "x11"
            renderer = renderer or os.environ.get("ENYE_TEST_GSK_RENDERER",
                                                  "cairo")
        if renderer and renderer != "default":
            e["GSK_RENDERER"] = renderer
        e.update(env or {})
        self.env = e
        services = os.path.join(self.tmp, "dbus-services")
        os.makedirs(services, exist_ok=True)
        bus_conf = os.path.join(self.tmp, "bus.conf")
        with open(bus_conf, "w") as f:
            f.write(wd_harness.DBUS_CONF % {"services": services})
        cmd = [sys.executable, os.path.join(HERE, "driver.py")]
        if not REAL_DISPLAY:
            cmd = ["xvfb-run", "-a", "-s", "-screen 0 1400x1000x24"] + cmd
        self.cmd = ["dbus-run-session", "--config-file=" + bus_conf, "--"] + cmd

    def run(self, timeout=60):
        log_path = os.path.join(self.tmp, "app.log")
        with open(log_path, "w") as log:
            proc = subprocess.Popen(self.cmd, env=self.env, stdout=log,
                                    stderr=subprocess.STDOUT,
                                    start_new_session=True)
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, 9)
                proc.wait()
                raise
        try:
            with open(self.result_path) as f:
                return json.load(f)
        except (OSError, ValueError):
            with open(log_path) as f:
                raise RuntimeError("no result; app log:\n" + f.read()[-6000:])

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


def run(**kwargs):
    timeout = kwargs.pop("timeout", 60)
    app = StartupRun(**kwargs)
    try:
        return app.run(timeout)
    finally:
        app.cleanup()


def summarize(result):
    """Numbers the tests assert on, from a driver result."""
    marks = dict(result["marks"])
    frame = marks.get("first-frame")
    gaps = result["gaps"]
    return {
        "first_frame_ms": frame,
        "renderer": result.get("renderer"),
        "gaps_before_frame": [g for t, g in gaps if frame is None or t <= frame + 5],
        "gaps_after_frame": [g for t, g in gaps if frame is not None and t > frame + 5],
        "max_blocked_ms": max([b[1] for b in result["blocked"]] + [0]),
        "blocked": result["blocked"],
        "gpu_decision": result.get("gpu_decision"),
        "gpus_before": result.get("gpus_before"),
        "gpus_after": result.get("gpus_after"),
    }
