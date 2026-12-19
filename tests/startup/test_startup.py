"""Startup tests: the real application, from process start to its first
painted frame, must never stall the main loop for more than 250 ms because of
a GPU, and must not wake a runtime-suspended GPU.

The editor runs through the shared harness (tests/harness), which measures
the startup itself (see its README, "Authoritative performance numbers"):

    scripts/run-tests                                   # Xvfb (cairo)
    ENYE_TEST_REAL_DISPLAY=1 scripts/run-tests quick -k startup
        real display (shows a window for about a second per run; on a hybrid
        laptop each run first waits for the dGPU to suspend again)
    ENYE_TEST_RENDERERS=default,ngl,gl,vulkan,cairo     renderers to try
                                                        (real display only)
Set ENYE_SKIP_APP_TESTS=1 to run only the unit tests.

What is asserted, per run:
* the first frame is painted;
* while starting, the main thread is never blocked in one system call or
  in uninterruptible sleep for more than 250 ms (e.g. open() of a suspended
  GPU's render node, which waits for the GPU to resume);
* every main-loop gap after the first frame is at most 250 ms; gaps before
  it (building the window: 150-200 ms on an idle 2020 laptop with a warm
  shader cache, more under load) at most 1000 ms, or 250 ms with
  ENYE_TEST_STRICT_STARTUP=1;
* (real display, hybrid graphics) a GPU that was runtime-suspended before
  the start is not woken by it (neither at the first frame nor after it).
"""

import json
import os

import pytest

from enye_harness import procfs

HERE = os.path.dirname(os.path.abspath(__file__))
SCENARIO = os.path.join(HERE, "scenarios_startup.py") + ":startup"

APP_TESTS = os.environ.get("ENYE_SKIP_APP_TESTS") != "1"
REAL_DISPLAY = (os.environ.get("ENYE_TEST_REAL_DISPLAY") == "1"
                or os.environ.get("ENYE_TEST_USE_DISPLAY") == "1")
STALL_MS = 250
# Before the first frame the main loop is busy building the window (CPU
# work, 150-200 ms on an idle 2020 laptop, more under load); that is start-up
# latency, not a GPU stall, so it gets a looser budget unless
# ENYE_TEST_STRICT_STARTUP=1. GPU waits are caught by the blocked-in-kernel
# check, which always uses STALL_MS.
PRE_FRAME_MS = STALL_MS if os.environ.get("ENYE_TEST_STRICT_STARTUP") == "1" \
    else int(os.environ.get("ENYE_TEST_PRE_FRAME_MS", "1000"))
SUSPEND_WAIT_S = 30

pytestmark = pytest.mark.skipif(not APP_TESTS, reason="ENYE_SKIP_APP_TESTS=1")


def renderers():
    if not REAL_DISPLAY:
        return [os.environ.get("ENYE_TEST_GSK_RENDERER", "cairo")]
    names = os.environ.get("ENYE_TEST_RENDERERS", "default")
    return [n.strip() for n in names.split(",") if n.strip()]


def renderer_env(renderer):
    """On Xvfb the sandbox already picks the renderer (cairo unless
    ENYE_TEST_GSK_RENDERER); on a real display each run picks one."""
    if not REAL_DISPLAY:
        return {}
    return {"GSK_RENDERER": None if renderer == "default" else renderer}


def summarize(res):
    """Numbers the tests assert on, from a harness result."""
    d, c = res.data, res.custom
    ph = d.get("phases", {})
    blocked = ph.get("main_blocked_startup", [])
    return {
        "first_frame_ms": ph.get("process_to_first_frame_ms"),
        "painted": c.get("painted"),
        "renderer": c.get("renderer"),
        "max_gap_before_frame_ms": d.get("heartbeat_before_first_frame", {}).get("max_gap_ms"),
        "max_gap_after_frame_ms": d.get("heartbeat_after_first_frame", {}).get("max_gap_ms"),
        "max_blocked_ms": max([b["duration_ms"] for b in blocked] + [0]),
        "blocked": blocked,
        "gpu_decision": c.get("gpu_decision"),
        "gpus_before": d.get("gpus", {}).get("process_start", {}),
        "gpus_first_frame": d.get("gpus", {}).get("first_frame", {}),
        "gpus_after": c.get("gpus_after", {}),
    }


def describe(res):
    s = summarize(res)
    lines = ["first frame %s ms, renderer %s" % (s["first_frame_ms"], s["renderer"]),
             "max main loop gap before frame %s ms, after %s ms"
             % (s["max_gap_before_frame_ms"], s["max_gap_after_frame_ms"]),
             "gpu decision %s" % json.dumps(s["gpu_decision"]),
             "gpus before %s, at first frame %s, after %s"
             % (s["gpus_before"], s["gpus_first_frame"], s["gpus_after"])]
    for b in s["blocked"]:
        lines.append("main thread blocked in the kernel at %s ms for %s ms, "
                     "wchan %s, syscall %s %s, states %s"
                     % (b["start_ms"], b["duration_ms"], b["wchan"], b["syscall"],
                        b.get("syscall_args"), b["states"]))
        lines.extend("    " + line.strip().replace("\n", " | ") for line in b["stack"][-3:])
    lines.append(res.describe())
    return "\n".join(lines)


def start(editor, renderer=None, hold_s=0.3, env=None, timeout=60, **params):
    env = dict(renderer_env(renderer) if renderer else {}, **(env or {}))
    return editor.run(SCENARIO, None, settle_s=0, timeout=timeout, env=env,
                      params=dict(params, hold_s=hold_s))


@pytest.fixture(scope="module")
def warm(editor):
    """One unmeasured start per renderer (shader caches, page cache)."""
    for renderer in renderers():
        start(editor, renderer, hold_s=0.1)


def check_startup(res, suspended=None):
    """Every startup assertion; *suspended*: PCI address of a GPU that was
    runtime-suspended before the start (must not be woken)."""
    info = describe(res)
    s = summarize(res)
    assert res.ok, info
    assert s["painted"], "no frame painted\n" + info
    assert s["first_frame_ms"] is not None, info
    assert s["max_blocked_ms"] <= STALL_MS, "main thread blocked in the kernel\n" + info
    assert s["max_gap_after_frame_ms"] <= STALL_MS, \
        "main loop stalled after the first frame\n" + info
    assert s["max_gap_before_frame_ms"] <= PRE_FRAME_MS, \
        "main loop stalled before the first frame\n" + info
    if suspended:
        assert s["gpus_before"].get(suspended) == "suspended", info
        for when in ("gpus_first_frame", "gpus_after"):
            assert s[when].get(suspended) not in ("active", "resuming"), \
                "startup woke the suspended GPU %s (%s)\n%s" % (suspended, when, info)


@pytest.mark.parametrize("renderer", renderers())
def test_startup_without_stall(editor, warm, record, renderer):
    suspended = None
    if REAL_DISPLAY:
        suspended = procfs.wait_for_suspended_gpu(SUSPEND_WAIT_S)
    res = start(editor, renderer)
    record("startup %s" % renderer, res)
    check_startup(res, suspended)


def test_gpu_startup_can_be_disabled(editor):
    res = start(editor, env={"ENYE_GPU_STARTUP": "off"}, hold_s=0)
    assert res.ok, res.describe()
    assert res.custom["gpu_decision"]["action"] == "none"
    assert res.custom["gpu_decision"]["reason"] == "ENYE_GPU_STARTUP=off"
