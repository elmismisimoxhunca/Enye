"""Leak and CPU-creep diagnostics. Not a regular test: skipped unless asked
for through the environment.

  LEAK_DIAG='{"minutes": 5, "only": "type", "tracemalloc": true}' \\
      scripts/run-tests long -k leak_diag      # scenarios_leak.diag_session
  LEAK_SCEN=open_close LEAK_DIAG='{"n": 20}' scripts/run-tests long -k leak_diag
  LEAK_SESSION='{"minutes": 20, "preview": true, "spellcheck": false}' \\
      scripts/run-tests long -k session_variant   # the long session, other settings

LEAK_OUT=dir also saves the editor's stderr there. See scenarios_leak.py
for what the snapshots contain.
"""

import json
import os
from pathlib import Path

import pytest

from enye_harness import scenarios

HERE = Path(__file__).parent


@pytest.mark.gui
@pytest.mark.long
@pytest.mark.skipif("LEAK_DIAG" not in os.environ, reason="diagnostic: set LEAK_DIAG")
def test_leak_diag(editor, corpus, record):
    params = json.loads(os.environ.get("LEAK_DIAG", "{}"))
    params.setdefault("seed", 7)
    doc = corpus[params.pop("doc", "prose-75k")]
    minutes = params.get("minutes", 5)
    env = params.pop("env", None) or {}
    scen = f"{HERE / 'scenarios_leak.py'}:{os.environ.get('LEAK_SCEN', 'diag_session')}"
    res = editor.run(scen, doc, params=params,
                     timeout=minutes * 60 * 3 + 600, hang_s=60, env=env)
    record(os.environ.get("LEAK_NAME", "leak diag"), res)
    if os.environ.get("LEAK_OUT"):
        os.makedirs(os.environ["LEAK_OUT"], exist_ok=True)
        with open(os.path.join(os.environ["LEAK_OUT"], "stderr.txt"), "w") as f:
            f.write(res.stderr or "")
    assert res.ok, res.describe()


@pytest.mark.gui
@pytest.mark.long
@pytest.mark.skipif("LEAK_SESSION" not in os.environ, reason="diagnostic: set LEAK_SESSION")
def test_session_variant(editor, corpus, record):
    """The long session (tests/stress/test_long_session.py) with other
    parameters (preview, spellcheck, paragraph_breaks, minutes, seed);
    reports instead of asserting."""
    params = {"minutes": 20, "preview": True, "seed": 7}
    params.update(json.loads(os.environ["LEAK_SESSION"]))
    res = editor.run(scenarios.mixed_session, corpus["prose-75k"], params=params,
                     timeout=params["minutes"] * 60 * 2 + 300, hang_s=60)
    record(os.environ.get("LEAK_NAME", "session variant"), res)
    assert res.ok, res.describe()
