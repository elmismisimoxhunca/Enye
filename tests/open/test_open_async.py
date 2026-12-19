"""Opening files never blocks the main thread on slow file systems, and
Enye follows GNOME's recent-files privacy settings.

The drivers patch Enye before it starts (a slow or hanging file probe), so
they run as their own processes rather than as editor scenarios, but inside
the shared harness's sandbox: private display and bus, a fresh HOME/XDG
profile per run, in-memory GSettings (see tests/harness).
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest
from gi.repository import Gio

pytestmark = pytest.mark.gui

HERE = Path(__file__).resolve().parent


def run_script(sandbox, target, tmp_path, script, *args):
    sys.path.insert(0, str(HERE.parent / "harness"))
    from _loader import load
    environment = load().environment
    env = sandbox.env_for(target, environment.make_profile(tmp_path / "profile"))
    out = subprocess.run(
        [sys.executable, str(HERE / script), target.python_path, target.gresource, *args],
        capture_output=True, text=True, timeout=60, env=env, start_new_session=True)
    lines = [line for line in out.stdout.splitlines() if line.startswith("{")]
    assert lines, f"{script} produced no result:\n{out.stderr[-2000:]}"
    return json.loads(lines[-1])


@pytest.fixture
def doc(tmp_path):
    path = tmp_path / "doc.md"
    path.write_text("# Título\n\nUna línea con ñ.\n", encoding="utf-8")
    return path


def test_slow_probe_does_not_block(sandbox, target, tmp_path, doc):
    r = run_script(sandbox, target, tmp_path, "driver.py", "slow", str(doc))
    assert r["probed"] == 1
    assert r["chars"] > 0, "file was not opened"
    assert r["max_gap_ms"] < 250, "main loop stalled during the probe"


def test_hanging_probe_times_out_and_opens(sandbox, target, tmp_path, doc):
    r = run_script(sandbox, target, tmp_path, "driver.py", "hang", str(doc))
    assert r["chars"] > 0, "file was not opened after the timeout"
    assert r["max_gap_ms"] < 250


def test_missing_file_is_not_opened(sandbox, target, tmp_path):
    r = run_script(sandbox, target, tmp_path, "driver.py", "missing", str(tmp_path / "nope.md"))
    assert r["chars"] == 0
    assert r["windows"] == 1


def test_follows_gnome_recent_files_settings(sandbox, target, tmp_path):
    schemas = Gio.SettingsSchemaSource.get_default()
    if schemas is None or schemas.lookup("org.gnome.desktop.privacy", True) is None:
        pytest.skip("org.gnome.desktop.privacy not installed")
    r = run_script(sandbox, target, tmp_path, "privacy_check.py")
    assert r["first"] == [-1, True]     # keep forever, as GNOME says
    assert r["second"] == [7, False]    # follows later changes
