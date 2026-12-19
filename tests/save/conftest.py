"""Fixtures for the save/recovery tests.

The pure-Python tests import ``enye`` from the source tree. The end-to-end
tests (test_app_recovery.py) run the real editor through the shared harness
(tests/harness, the ``editor`` fixture): its own process on the private
Xvfb + D-Bus of the test session, a temporary HOME/XDG profile and
in-memory GSettings.
"""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", ".."))

# Make ``import enye.recovery`` work without a build (pure-Python tests).
if SRC not in sys.path:
    sys.path.insert(0, SRC)


@pytest.fixture
def app_home(editor):
    """The HOME/XDG profile shared by every app run of one test (a test
    that kills the editor starts it again on the same profile). Its
    XDG_DATA_HOME is ``app_home / "data"``, XDG_STATE_HOME ``/ "state"``."""
    return editor.new_home()


@pytest.fixture
def start_app(editor, app_home, tmp_path):
    """start_app(scenario_source, [file]) -> enye_harness.Running.

    *scenario_source* defines ``steps(app, out)``: a generator that yields
    the seconds to wait before its next step (``None``: park, keep running
    until killed); ``out(**event)`` sends an event the test reads with
    ``run.read_until(pred)``. ``done``/``error`` are sent at the end. The
    file is opened in place (not copied). Every run is killed (with
    everything it spawned, by PID) at teardown if still alive."""
    runs = []

    def start(scenario_source, *files):
        assert len(files) <= 1, "the harness opens one document per run"
        scenario = tmp_path / f"scenario{len(runs)}.py"
        scenario.write_text(scenario_source)
        run = editor.start(f"{scenario}:steps", files[0] if files else None,
                           home=app_home, settle_s=0.3, copy_doc=False)
        runs.append(run)
        return run

    yield start
    for run in runs:
        run.kill_all()
