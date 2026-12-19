"""An isolated desktop for the editor under test.

``Sandbox`` owns:

* a private Xvfb server (so no window ever appears on the user's desktop,
  even when the tests are started from a graphical session),
* a private D-Bus session bus (so the editor never talks to the user's
  running applications, portals or a running Enye/Apostrophe instance),
* temporary HOME and XDG_* directories,
* an environment where GSettings uses the in-memory backend, so the user's
  real settings are never read or written.

Everything it starts is killed by PID when it is closed.
"""

import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from .procfs import die_with_parent

# Variables that could leak the user's session into the editor.
_SCRUB = (
    "WAYLAND_DISPLAY", "DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY",
    "SESSION_MANAGER", "GNOME_KEYRING_CONTROL", "SSH_AUTH_SOCK",
    "AT_SPI_BUS_ADDRESS", "GTK_MODULES", "GTK_THEME", "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP", "DESKTOP_SESSION", "GDK_BACKEND",
    "GSETTINGS_BACKEND", "GSETTINGS_SCHEMA_DIR",
)


DBUS_CONF = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <keep_umask/>
  <listen>unix:dir={sock_dir}</listen>
  <auth>EXTERNAL</auth>
  <servicedir>{services}</servicedir>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


def _mesa_cache():
    base = Path(os.environ.get("ENYE_TEST_CACHE", Path.home() / ".cache" / "enye-tests"))
    d = base / "mesa-shader-cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


class SandboxError(RuntimeError):
    pass


PROFILE_DIRS = {"HOME": "home", "XDG_DATA_HOME": "data", "XDG_CONFIG_HOME": "config",
                "XDG_STATE_HOME": "state", "XDG_CACHE_HOME": "cache"}


def make_profile(path):
    """Create a fresh per-run profile (HOME + XDG data/config/state/cache)
    under *path* and return it. Runs that share a profile share recovery
    copies, settings files, recent files...; by default every run gets its
    own."""
    path = Path(path)
    for sub in PROFILE_DIRS.values():
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path


def profile_env(path):
    path = Path(path)
    return {var: str(path / sub) for var, sub in PROFILE_DIRS.items()}


class Sandbox:
    def __init__(self, root=None, screen="1600x1000x24"):
        self._own_root = root is None
        self.root = Path(root or tempfile.mkdtemp(prefix="enye-sandbox-"))
        self.screen = screen
        self.xvfb = None
        self.dbus = None
        self.display = None
        self.bus_address = None
        self.wayland_display = None
        # ENYE_TEST_USE_DISPLAY is the older name of the same switch.
        self.real_display = (os.environ.get("ENYE_TEST_REAL_DISPLAY") == "1"
                             or os.environ.get("ENYE_TEST_USE_DISPLAY") == "1")

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        for sub in ("home", "data", "config", "state", "cache", "runtime"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        os.chmod(self.root / "runtime", 0o700)
        if self.real_display:
            # Explicit opt-in: the user's display (authoritative perf
            # numbers). Bus, HOME/XDG and GSettings stay private.
            if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                raise SandboxError("ENYE_TEST_REAL_DISPLAY=1 needs DISPLAY or WAYLAND_DISPLAY")
            self.display = os.environ.get("DISPLAY")
            self.wayland_display = os.environ.get("WAYLAND_DISPLAY")
        else:
            self._start_xvfb()
        self._start_dbus()
        return self

    def close(self):
        for proc in (self.dbus, self.xvfb):
            if proc is not None and proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        self.dbus = self.xvfb = None
        if self._own_root:
            shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.close()

    @property
    def pids(self):
        return [p.pid for p in (self.xvfb, self.dbus) if p is not None]

    # -- helpers -----------------------------------------------------------
    def _start_xvfb(self):
        xvfb = shutil.which("Xvfb")
        if xvfb is None:
            raise SandboxError("Xvfb is not installed (Debian: apt install xvfb)")
        r, w = os.pipe()
        self.xvfb = subprocess.Popen(
            [xvfb, "-displayfd", str(w), "-screen", "0", self.screen,
             "-nolisten", "tcp", "-noreset", "+extension", "GLX"],
            pass_fds=(w,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, preexec_fn=die_with_parent)
        os.close(w)
        deadline = time.monotonic() + 20
        buf = b""
        with os.fdopen(r, "rb", buffering=0) as f:
            while time.monotonic() < deadline and not buf.endswith(b"\n"):
                chunk = f.read(16)
                if not chunk:
                    break
                buf += chunk
        if not buf.strip():
            raise SandboxError("Xvfb did not start")
        self.display = ":" + buf.decode().strip()

    def _start_dbus(self):
        daemon = shutil.which("dbus-daemon")
        if daemon is None:
            raise SandboxError("dbus-daemon is not installed")
        # A private bus with NO activatable services (no portals, keyring,
        # a11y bus, gvfs...): activating them costs ~25 s of timeouts per
        # start and would reach outside the sandbox.
        services = self.root / "dbus-services"
        services.mkdir(exist_ok=True)
        conf = self.root / "bus.conf"
        conf.write_text(DBUS_CONF.format(sock_dir=self.root / "runtime",
                                         services=services))
        self.dbus = subprocess.Popen(
            [daemon, f"--config-file={conf}", "--nofork", "--nosyslog",
             "--print-address=1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            env=self.base_env(with_bus=False), start_new_session=True,
            preexec_fn=die_with_parent)
        line = self.dbus.stdout.readline().strip()
        if not line:
            raise SandboxError("dbus-daemon did not start")
        self.bus_address = line

    def base_env(self, with_bus=True):
        env = {k: v for k, v in os.environ.items() if k not in _SCRUB}
        env.update({
            "HOME": str(self.root / "home"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "XDG_RUNTIME_DIR": str(self.root / "runtime"),
            "GDK_BACKEND": "x11",
            "GSETTINGS_BACKEND": "memory",
            "GIO_USE_VFS": "local",
            "GIO_USE_VOLUME_MONITOR": "unix",
            "GTK_A11Y": "none",
            "NO_AT_BRIDGE": "1",
            "GTK_USE_PORTAL": "0",
            "GDK_DEBUG": "no-portals",
            "ADW_DISABLE_PORTAL": "1",
            "LANG": os.environ.get("ENYE_TEST_LANG", "C.UTF-8"),
            "LC_ALL": os.environ.get("ENYE_TEST_LANG", "C.UTF-8"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONFAULTHANDLER": "1",
            # Persistent shader cache: with an empty one the GL renderer's
            # first frame compiles shaders (~1 s), which users see only once
            # after a Mesa upgrade.
            "MESA_SHADER_CACHE_DIR": str(_mesa_cache()),
        })
        # Xvfb only has llvmpipe: software GL adds shader-compile stalls and
        # thread noise real GPUs don't have, so Xvfb runs default to cairo.
        # On a real display GTK's default renderer is used.
        renderer = os.environ.get("ENYE_TEST_GSK_RENDERER",
                                  "default" if self.real_display else "cairo")
        if renderer != "default":
            env["GSK_RENDERER"] = renderer
        if renderer == "cairo" and not self.real_display:
            env["GDK_DISABLE"] = "gl,vulkan"   # don't even create a GL context
        if self.real_display:
            del env["GDK_BACKEND"]
            if self.wayland_display:
                env["WAYLAND_DISPLAY"] = self.wayland_display
        if self.display:
            env["DISPLAY"] = self.display
        if with_bus and self.bus_address:
            env["DBUS_SESSION_BUS_ADDRESS"] = self.bus_address
        return env

    def env_for(self, target, profile=None):
        """Environment for running *target* (a ``targets.Target``).

        *profile* is a directory holding this run's HOME and XDG_* dirs
        (see ``make_profile``); without it the sandbox-wide dirs are used.
        """
        env = self.base_env()
        if profile is not None:
            env.update(profile_env(profile))
        if target.schema_dir:
            env["GSETTINGS_SCHEMA_DIR"] = target.schema_dir
        return env
