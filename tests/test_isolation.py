"""tests/isolation.py must never let a process reach the user's session bus:
there a GApplication with Enye's ID finds the user's running Enye, hands it
the command line (opening the test's files in the user's window) and exits."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PROBE = """
from gi.repository import Gio
app = Gio.Application(application_id="app.enye.Enye", flags=Gio.ApplicationFlags.HANDLES_OPEN)
app.register(None)
print("remote" if app.get_is_remote() else "primary", flush=True)
"""


def test_wrapped_commands_get_a_private_session_bus():
    out = subprocess.run([sys.executable, str(ROOT / "tests" / "isolation.py"), "--",
                          sys.executable, "-c",
                          "import os; print(os.environ['DBUS_SESSION_BUS_ADDRESS'])"],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() != os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")


def test_an_isolated_enye_is_never_a_remote_instance():
    out = subprocess.run([sys.executable, str(ROOT / "tests" / "isolation.py"), "--",
                          sys.executable, "-c", PROBE],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "primary"


def test_isolated_env_has_no_user_session_bus():
    sys.path.insert(0, str(ROOT / "tests"))
    from isolation import isolated_env
    env = isolated_env()
    assert env["DBUS_SESSION_BUS_ADDRESS"] != os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    out = subprocess.run([sys.executable, "-c", PROBE], env=env,
                         capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "primary", out.stderr
