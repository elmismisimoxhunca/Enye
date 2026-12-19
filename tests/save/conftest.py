import os
import subprocess
import sys
import json
import shutil

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", ".."))

# Make ``import enye.recovery`` work without a build (pure-Python tests).
if SRC not in sys.path:
    sys.path.insert(0, SRC)


def _build_dir():
    candidates = [os.environ.get("ENYE_BUILD_DIR"),
                  os.path.join(SRC, "build"), os.path.join(SRC, "_build")]
    for path in candidates:
        if path and os.path.exists(os.path.join(path, "config.py")) and \
                os.path.exists(os.path.join(path, "data", "enye.gresource")):
            return path
    return None


@pytest.fixture
def app_env(tmp_path):
    """Environment for running the real app: private XDG dirs, in-memory
    settings, and a package dir that is the source tree + generated
    config.py. Skips if there is no meson build or no xvfb-run."""
    build = _build_dir()
    if build is None:
        pytest.skip("no meson build dir (set ENYE_BUILD_DIR)")
    if shutil.which("xvfb-run") is None and not os.environ.get("DISPLAY"):
        pytest.skip("no display and no xvfb-run")
    pkg = tmp_path / "pkg" / "enye"
    pkg.mkdir(parents=True)
    for name in os.listdir(os.path.join(SRC, "enye")):
        if name.endswith(".py"):
            os.symlink(os.path.join(SRC, "enye", name), pkg / name)
    os.symlink(os.path.join(build, "config.py"), pkg / "config.py")
    env = dict(os.environ)
    for var, sub in (("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                     ("XDG_CONFIG_HOME", "config"),
                     ("XDG_CACHE_HOME", "cache")):
        path = tmp_path / sub
        path.mkdir()
        env[var] = str(path)
    env.update({
        "ENYE_BUILD_DIR": build,
        "ENYE_PKG_ROOT": str(tmp_path / "pkg"),
        "GSETTINGS_SCHEMA_DIR": os.path.join(build, "data"),
        "GSETTINGS_BACKEND": "memory",
        "NO_AT_BRIDGE": "1",
        "GTK_A11Y": "none",
        "GDK_BACKEND": "x11",
        "PYTHONDONTWRITEBYTECODE": "1",
        "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "LANGUAGE": "",
    })
    env.pop("WAYLAND_DISPLAY", None)
    return env


class AppRun:
    def __init__(self, proc):
        self.proc = proc
        self.events = []

    def read_until(self, predicate, timeout=30):
        import select
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.proc.stdout], [], [], 0.2)
            if ready:
                line = self.proc.stdout.readline()
                if not line:
                    break
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                self.events.append(event)
                if event.get("event") == "error":
                    raise AssertionError(event.get("trace"))
                if predicate(event):
                    return event
            elif self.proc.poll() is not None:
                break
        raise AssertionError(f"timed out; events: {self.events}")


@pytest.fixture
def start_app(app_env, tmp_path):
    """start_app(scenario_source, *files) -> AppRun. The process runs under
    its own xvfb-run; it is killed (by PID) at teardown if still alive."""
    procs = []

    def start(scenario_source, *files, env=None):
        scenario = tmp_path / f"scenario{len(procs)}.py"
        scenario.write_text(scenario_source)
        cmd = [sys.executable, "-u", os.path.join(HERE, "app_harness.py"),
               str(scenario)] + [str(f) for f in files]
        if not os.environ.get("ENYE_TEST_USE_DISPLAY"):
            # -a picks a free display; exec so that the PID we kill is the
            # whole session (xvfb-run is a shell script).
            cmd = ["xvfb-run", "-a", "-s", "-screen 0 1280x800x24"] + cmd
        proc = subprocess.Popen(cmd, env=env or app_env,
                                stdout=subprocess.PIPE,
                                stderr=open(tmp_path / f"stderr{len(procs)}.log", "w"),
                                text=True, start_new_session=True)
        procs.append(proc)
        return AppRun(proc)

    yield start
    import signal
    for proc in procs:
        # Kill the whole process group (xvfb-run, Xvfb, the app and any
        # child processes the app forked), even if xvfb-run already exited:
        # after a kill -KILL of the app its forked workers are orphaned
        # but still in this group.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
