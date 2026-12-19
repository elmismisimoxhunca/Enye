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
