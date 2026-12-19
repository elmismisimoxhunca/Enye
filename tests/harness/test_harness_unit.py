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


def _fake_pci(root, devices):
    """devices: {address: (class, runtime_status or None)}"""
    for dev, (cls, status) in devices.items():
        d = root / dev
        (d / "power").mkdir(parents=True)
        (d / "class").write_text(cls + "\n")
        if status is not None:
            (d / "power" / "runtime_status").write_text(status + "\n")


def test_gpu_runtime_states(tmp_path):
    _fake_pci(tmp_path, {"0000:01:00.0": ("0x030000", "suspended"),
                         "0000:05:00.0": ("0x030000", "active"),
                         "0000:00:14.0": ("0x0c0330", "active"),     # USB: not a GPU
                         "0000:02:00.0": ("0x030200", None)})        # no runtime PM
    assert procfs.gpu_runtime_states(str(tmp_path)) == {
        "0000:01:00.0": "suspended", "0000:05:00.0": "active"}
    assert procfs.gpu_runtime_states(str(tmp_path / "missing")) == {}
    assert procfs.wait_for_suspended_gpu(1, str(tmp_path)) == "0000:01:00.0"


def test_wait_for_suspended_gpu_gives_up(tmp_path):
    import time
    _fake_pci(tmp_path / "one", {"0000:05:00.0": ("0x030000", "active")})
    assert procfs.wait_for_suspended_gpu(5, str(tmp_path / "one")) is None   # single GPU
    _fake_pci(tmp_path / "two", {"0000:01:00.0": ("0x030000", "active"),
                                 "0000:05:00.0": ("0x030000", "active")})
    t0 = time.monotonic()
    assert procfs.wait_for_suspended_gpu(0.3, str(tmp_path / "two"), poll=0.05) is None
    assert time.monotonic() - t0 < 3


def _blocked_in_sleep():
    import time
    time.sleep(0.25)


def test_early_probe_sees_main_thread_blocked_with_stack():
    """The startup probe (agent._EarlyProbe) reports a main thread stuck in
    one system call, with the syscall, its duration and the Python stack;
    short calls are not reported."""
    import time
    from enye_harness import agent
    probe = agent._EarlyProbe()
    probe.start()
    try:
        time.sleep(0.005)
        _blocked_in_sleep()
        time.sleep(0.05)
    finally:
        probe.stop()
    long = [b for b in probe.blocked if b["duration_ms"] >= 150]
    assert len(long) == 1, probe.blocked
    b = long[0]
    assert 150 <= b["duration_ms"] < 1000
    assert b["syscall"] == "clock_nanosleep"
    assert any("_blocked_in_sleep" in line for line in b["stack"]), b["stack"]
    assert all(x["duration_ms"] >= agent._EarlyProbe.MIN_MS for x in probe.blocked)
    probe.window_ms = 0
    assert probe.before_window() == []
