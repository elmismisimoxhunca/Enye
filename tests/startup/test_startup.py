"""Startup tests: the real application, from process start to its first
painted frame, must never stall the main loop for more than 250 ms because of
a GPU, and must not wake a runtime-suspended GPU.

Run (virtual display, Xvfb):
    python3 -m unittest discover -s tests/startup -v
Run on the real display (shows a window for well under a second per run;
on a hybrid laptop each run first waits for the dGPU to suspend again):
    ENYE_TEST_REAL_DISPLAY=1 python3 -m unittest discover -s tests/startup -v
    ENYE_TEST_RENDERERS=default,ngl,gl,vulkan,cairo  renderers to try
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
  the start is not woken by it.
"""

import json
import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness  # noqa: E402

APP_TESTS = os.environ.get("ENYE_SKIP_APP_TESTS") != "1"
STALL_MS = 250
# Before the first frame the main loop is busy building the window (CPU
# work, 150-200 ms on an idle 2020 laptop, more under load); that is start-up
# latency, not a GPU stall, so it gets a looser budget unless
# ENYE_TEST_STRICT_STARTUP=1. GPU waits are caught by the blocked-in-kernel
# check, which always uses STALL_MS.
PRE_FRAME_MS = STALL_MS if os.environ.get("ENYE_TEST_STRICT_STARTUP") == "1" \
    else int(os.environ.get("ENYE_TEST_PRE_FRAME_MS", "1000"))
SUSPEND_WAIT_S = 30


def describe(result):
    s = harness.summarize(result)
    lines = ["first frame %s ms, renderer %s" % (s["first_frame_ms"], s["renderer"]),
             "gaps before frame %s, after %s" % (s["gaps_before_frame"],
                                                 s["gaps_after_frame"]),
             "gpu decision %s" % json.dumps(s["gpu_decision"]),
             "gpus before %s after %s" % (s["gpus_before"], s["gpus_after"])]
    for b in s["blocked"]:
        lines.append("main thread blocked in the kernel at %s ms for %s ms, "
                     "wchan %s, syscall/state %s" % tuple(b[:4]))
        lines.extend("    " + f for f in b[4][-3:])
    lines.append("marks %s" % result["marks"])
    return "\n".join(lines)


def renderers():
    if not harness.REAL_DISPLAY:
        return [os.environ.get("ENYE_TEST_GSK_RENDERER", "cairo")]
    names = os.environ.get("ENYE_TEST_RENDERERS", "default")
    return [n.strip() for n in names.split(",") if n.strip()]


@unittest.skipUnless(APP_TESTS, "ENYE_SKIP_APP_TESTS=1")
class TestStartup(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not harness.REAL_DISPLAY and shutil.which("xvfb-run") is None:
            raise unittest.SkipTest("no xvfb-run (or set ENYE_TEST_REAL_DISPLAY=1)")
        # One unmeasured start per renderer fills the private shader cache.
        for renderer in renderers():
            harness.run(renderer=renderer, hold_ms=100)

    def check_startup(self, renderer, env=None):
        suspended = None
        if harness.REAL_DISPLAY:
            suspended = harness.wait_for_suspended_gpu(SUSPEND_WAIT_S)
        result = harness.run(renderer=renderer, env=env)
        info = describe(result)
        s = harness.summarize(result)
        self.assertFalse(result.get("timed_out"), "no frame painted\n" + info)
        self.assertIsNotNone(s["first_frame_ms"], info)
        self.assertLessEqual(s["max_blocked_ms"], STALL_MS,
                             "main thread blocked in the kernel\n" + info)
        self.assertLessEqual(max(s["gaps_after_frame"] + [0]), STALL_MS,
                             "main loop stalled after the first frame\n" + info)
        self.assertLessEqual(max(s["gaps_before_frame"] + [0]), PRE_FRAME_MS,
                             "main loop stalled before the first frame\n" + info)
        if suspended:
            self.assertEqual(result["gpus_before"].get(suspended), "suspended", info)
            self.assertNotIn(result["gpus_after"].get(suspended), ("active", "resuming"),
                             "startup woke the suspended GPU %s\n%s" % (suspended, info))
        return result

    def test_startup_without_stall(self):
        for renderer in renderers():
            with self.subTest(renderer=renderer):
                self.check_startup(renderer)

    def test_gpu_startup_can_be_disabled(self):
        result = harness.run(env={"ENYE_GPU_STARTUP": "off"}, hold_ms=0)
        self.assertEqual(result["gpu_decision"]["action"], "none")
        self.assertEqual(result["gpu_decision"]["reason"], "ENYE_GPU_STARTUP=off")


if __name__ == "__main__":
    unittest.main()
