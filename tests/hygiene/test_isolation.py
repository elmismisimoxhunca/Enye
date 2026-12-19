"""Isolation guard: tests must never touch the user's real files or settings.

* every editor started by the harness sees temporary HOME/XDG dirs and the
  in-memory GSettings backend;
* nothing is created or modified under the real ~/.local/share/enye,
  ~/.local/state/enye, ~/.config/enye or ~/.cache/enye during the session
  (checked by the session-wide guard in conftest.py, and here per run).
"""

import os
from pathlib import Path

import pytest

from enye_harness import scenarios_hygiene

pytestmark = pytest.mark.gui


def test_editor_sees_private_dirs(editor, corpus, real_dirs_guard):
    res = editor.run(scenarios_hygiene.report_dirs, corpus["mixed-35k"])
    assert res.ok, res.describe()
    dirs = res.custom["dirs"]
    real_home = str(Path.home())
    for key in ("home", "data", "state", "config", "cache"):
        assert not dirs[key].startswith(real_home + os.sep) or \
            dirs[key].startswith(str(res.workdir)), f"{key} is not private: {dirs[key]}"
        assert dirs[key].startswith(str(res.workdir)), (key, dirs[key])
    assert dirs["gsettings_backend"] == "GMemorySettingsBackend"
    assert real_dirs_guard.changes() == []


def test_runs_do_not_share_profiles_by_default(editor, corpus):
    a = editor.run(scenarios_hygiene.report_dirs, corpus["mixed-35k"])
    b = editor.run(scenarios_hygiene.report_dirs, corpus["mixed-35k"])
    assert a.custom["dirs"]["data"] != b.custom["dirs"]["data"]


def test_shared_home_between_runs(editor, corpus):
    home = editor.new_home()
    a = editor.run(scenarios_hygiene.report_dirs, corpus["mixed-35k"], home=home)
    b = editor.run(scenarios_hygiene.report_dirs, corpus["mixed-35k"], home=home)
    assert a.custom["dirs"]["data"] == b.custom["dirs"]["data"] == str(home / "data")
