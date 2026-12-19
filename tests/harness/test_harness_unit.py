"""Unit tests of the harness itself (no GUI)."""

import os
import subprocess
import sys

from enye_harness import procfs
from enye_harness.stats import percentile, slope, summarize


def test_summarize():
    s = summarize([1, 2, 3, 4, 100])
    assert s["n"] == 5 and s["p50"] == 3 and s["max"] == 100
    assert summarize([]) == {"n": 0}
    assert percentile([1, 2], 0.5) == 1.5


def test_slope():
    assert abs(slope([0, 1, 2], [1, 3, 5]) - 2) < 1e-9
    assert slope([1], [1]) == 0


def test_procfs_self_and_descendants():
    me = procfs.stat(os.getpid())
    assert me["pid"] == os.getpid() and me["rss_kb"] > 0
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        pids = [d["pid"] for d in procfs.descendants(os.getpid())]
        assert child.pid in pids
        st = procfs.stat(child.pid)
        assert procfs.alive(child.pid, st["starttime"])
    finally:
        child.kill()
        child.wait()
    assert not procfs.alive(child.pid, st["starttime"])


def test_sandbox_dies_with_a_crashed_test_run(tmp_path):
    """If the test process is SIGKILLed, Xvfb and dbus-daemon must not
    survive it (they run in their own session, so only PDEATHSIG helps)."""
    import shutil
    import signal
    import time
    from pathlib import Path

    import pytest
    if not (shutil.which("Xvfb") and shutil.which("dbus-daemon")):
        pytest.skip("needs Xvfb and dbus-daemon")
    loader = Path(__file__).resolve().parent / "_loader.py"
    code = (
        "import importlib.util, os, sys\n"
        f"spec = importlib.util.spec_from_file_location('l', {str(loader)!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        f"sb = m.load().Sandbox(root={str(tmp_path / 'sb')!r}).start()\n"
        "print(*sb.pids, flush=True)\n"
        "os.kill(os.getpid(), 9)\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == -signal.SIGKILL
    pids = [int(p) for p in out.stdout.split()]
    assert len(pids) == 2
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        alive = [p for p in pids if _running(p)]
        if not alive:
            break
        time.sleep(0.05)
    assert not alive, f"left behind: {alive}"


def _running(pid):
    try:
        return procfs.stat(pid)["state"] != "Z"
    except (OSError, ValueError, IndexError):
        return False
