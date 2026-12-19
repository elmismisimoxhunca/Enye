"""Test harness for the stall recorder / thread hygiene tests.

Builds Enye from this source tree into a private prefix (meson + ninja,
incremental), and runs a scenario from driver.py inside the real application
under its own D-Bus session and virtual X display, with every XDG directory
and GSettings redirected to a temporary directory. Nothing touches the user's
desktop, settings, recent files or documents.

Environment:
  ENYE_TEST_BUILD   build directory to use (default: a temp dir per checkout)
"""

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
HERE = os.path.dirname(os.path.abspath(__file__))

DBUS_CONF = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <keep_umask/>
  <listen>unix:tmpdir=/tmp</listen>
  <auth>EXTERNAL</auth>
  <servicedir>%(services)s</servicedir>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


def _base_tmp():
    return os.environ.get("TMPDIR") or tempfile.gettempdir()


def ensure_build():
    """Build and install Enye into a private prefix; return the prefix."""
    build = os.environ.get("ENYE_TEST_BUILD")
    if not build:
        key = hashlib.sha1(SRC.encode()).hexdigest()[:10]
        build = os.path.join(_base_tmp(), "enye-watchdog-tests-" + key, "build")
    prefix = build + "-prefix"
    if not os.path.exists(os.path.join(build, "build.ninja")):
        subprocess.run(["meson", "setup", build, "--prefix=" + prefix,
                        "-Dprofile=development"], cwd=SRC, check=True,
                       stdout=subprocess.DEVNULL)
    subprocess.run(["ninja", "-C", build, "install"], check=True,
                   stdout=subprocess.DEVNULL)
    # An existing build directory may have been configured with another prefix.
    with open(os.path.join(build, "meson-info", "intro-buildoptions.json")) as f:
        for option in json.load(f):
            if option["name"] == "prefix":
                prefix = option["value"]
    return prefix


class AppRun:
    """One run of the application with a scenario from driver.py."""

    def __init__(self, scenario, files=(), env=None, params=None):
        self.prefix = ensure_build()
        self.tmp = tempfile.mkdtemp(prefix="enye-wd-test-", dir=_base_tmp())
        self.tag = uuid.uuid4().hex
        self.result_path = os.path.join(self.tmp, "result.json")
        self.ready_path = os.path.join(self.tmp, "ready.json")
        self.stall_log = os.path.join(self.tmp, "stalls.log")
        e = dict(os.environ)
        for var in ("CONFIG", "DATA", "STATE", "CACHE"):
            path = os.path.join(self.tmp, var.lower())
            os.makedirs(path, exist_ok=True)
            e["XDG_%s_HOME" % var] = path
        e.update({
            "GSETTINGS_BACKEND": "memory",
            "GSETTINGS_SCHEMA_DIR": os.path.join(self.prefix, "share", "glib-2.0", "schemas"),
            "ENYE_PREFIX": self.prefix,
            "ENYE_STALL_LOG": self.stall_log,
            "ENYE_TEST_RESULT": self.result_path,
            "ENYE_TEST_READY": self.ready_path,
            "ENYE_TEST_TAG": self.tag,
            "ENYE_TEST_PARAMS": json.dumps(params or {}),
            "GTK_A11Y": "none",
            "GDK_DEBUG": "no-portals",
            "GTK_USE_PORTAL": "0",
            # Xvfb only has llvmpipe: the GL renderer turns software rendering
            # into random 300-1500 ms main-loop stalls that real hardware does
            # not have. Override with ENYE_TEST_GSK_RENDERER.
            "GSK_RENDERER": os.environ.get("ENYE_TEST_GSK_RENDERER", "cairo"),
        })
        e.pop("DISPLAY", None)
        e.pop("WAYLAND_DISPLAY", None)
        e.pop("DBUS_SESSION_BUS_ADDRESS", None)
        e.update(env or {})
        self.env = e
        # A private bus with no activatable services: no portals, no a11y
        # bus, no keyring (activating them made every start take ~25 s).
        services = os.path.join(self.tmp, "dbus-services")
        os.makedirs(services, exist_ok=True)
        bus_conf = os.path.join(self.tmp, "bus.conf")
        with open(bus_conf, "w") as f:
            f.write(DBUS_CONF % {"services": services})
        self.cmd = ["dbus-run-session", "--config-file=" + bus_conf, "--",
                    "xvfb-run", "-a", "-s", "-screen 0 1400x1000x24",
                    sys.executable, os.path.join(HERE, "driver.py"), scenario,
                    *files]
        self.proc = None

    def start(self):
        self.log = open(os.path.join(self.tmp, "app.log"), "w")
        # Own session so the whole wrapper tree can be cleaned up by PGID.
        self.proc = subprocess.Popen(self.cmd, env=self.env, stdout=self.log,
                                     stderr=subprocess.STDOUT,
                                     start_new_session=True)
        return self

    def wait(self, timeout):
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.kill_tree()
            raise
        finally:
            self.log.close()
        return self.result()

    def wait_ready(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if os.path.exists(self.ready_path):
                try:
                    with open(self.ready_path) as f:
                        return json.load(f)
                except ValueError:
                    pass
            if self.proc.poll() is not None:
                raise RuntimeError("app exited before ready:\n" + self.app_log())
            time.sleep(0.1)
        raise TimeoutError("app not ready:\n" + self.app_log())

    def result(self):
        if not os.path.exists(self.result_path):
            raise RuntimeError("no result; app log:\n" + self.app_log())
        with open(self.result_path) as f:
            return json.load(f)

    def app_log(self):
        try:
            with open(os.path.join(self.tmp, "app.log")) as f:
                return f.read()[-6000:]
        except OSError:
            return ""

    def kill_tree(self):
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.proc.wait()

    def tagged_processes(self):
        """Live processes (other than zombies) that inherited our tag."""
        return tagged_processes(self.tag)

    def cleanup(self):
        self.kill_tree()
        # Last resort, so a failing test never leaves processes behind.
        for pid, _name in tagged_processes(self.tag):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)


def tagged_processes(tag):
    needle = ("ENYE_TEST_TAG=" + tag).encode()
    found = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/environ", "rb") as f:
                if needle not in f.read().split(b"\0"):
                    continue
            with open(f"/proc/{pid}/stat") as f:
                stat = f.read()
        except OSError:
            continue
        name = stat[stat.index("(") + 1:stat.rindex(")")]
        state = stat.rsplit(")", 1)[1].split()[0]
        if state != "Z":
            found.append((int(pid), name))
    return found


def run(scenario, files=(), env=None, params=None, timeout=300):
    app = AppRun(scenario, files, env, params).start()
    try:
        return app.wait(timeout)
    finally:
        app.cleanup()


def make_markdown(size_bytes, seed=1):
    """A realistic markdown document of about ``size_bytes``: headings,
    paragraphs with emphasis and links, lists, code blocks, tables, math."""
    import random
    rnd = random.Random(seed)
    words = ("lorem ipsum dolor sit amet consectetur adipiscing elit sed do "
             "eiusmod tempor incididunt ut labore et dolore magna aliqua enim "
             "minim veniam quis nostrud exercitation ullamco laboris nisi").split()
    out = []
    size = 0
    n = 0
    while size < size_bytes:
        n += 1
        parts = ["## Section %d\n\n" % n]
        for _ in range(3):
            sentence = " ".join(rnd.choice(words) for _ in range(60))
            parts.append(sentence.replace("dolor", "**dolor**")
                         .replace("magna", "*magna*")
                         .replace("veniam", "[veniam](https://example.org/%d)" % n)
                         + "\n\n")
        parts.append("".join("- item %d %s\n" % (i, rnd.choice(words)) for i in range(5)))
        parts.append("\n```python\ndef f%d(x):\n    return x * %d\n```\n\n" % (n, n))
        parts.append("| a | b | c |\n|---|---|---|\n| %d | %s | $x^%d$ |\n\n"
                     % (n, rnd.choice(words), n % 9))
        chunk = "".join(parts)
        out.append(chunk)
        size += len(chunk.encode())
    return "# Big document\n\n" + "".join(out)
