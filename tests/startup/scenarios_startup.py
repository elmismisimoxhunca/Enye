"""Startup scenario for test_startup.py, run inside the real Enye application
by the shared harness. The harness itself measures the startup (first
frame, main loop gaps before/after it, main thread blocked in the kernel,
GPU runtime PM states; see tests/harness/README.md); this scenario holds the
window open after the first frame and records what only Enye knows.

Params: ``hold_s`` (after the first frame, default 0.3), ``preview`` (open
the preview after the hold and wait until it is rendered), ``idle_s`` (then
sample the GPUs' runtime PM state every 0.5 s while idle: battery check),
``no_preview_warmup`` (measure the preview without its own GPU warm-up).
"""

import os
import time

from enye_harness import procfs
from enye_harness.inapp import wait_until


def _ms(_s=None):
    """Milliseconds since process start (the harness's startup clock)."""
    with open("/proc/self/stat") as f:
        start = int(f.read().rsplit(")", 1)[1].split()[19])
    return round((time.clock_gettime(time.CLOCK_BOOTTIME)
                  - start / os.sysconf("SC_CLK_TCK")) * 1000, 1)


def startup(s):
    from enye import gpu_warmup
    p, result, win = s.params, s.custom, s.window
    marks = result.setdefault("marks", [])
    decision = gpu_warmup.get_decision()
    result["renderer_env"] = os.environ.get("GSK_RENDERER")
    result["gpu_decision"] = {
        "action": decision.action, "reason": decision.reason,
        "hidden": decision.hidden, "gpus": [repr(g) for g in decision.gpus],
        "vk_disable": os.environ.get("VK_LOADER_DRIVERS_DISABLE"),
    } if decision else None
    painted = yield from wait_until(lambda: "process_to_first_frame_ms" in s.phases, 20)
    result["painted"] = painted
    renderer = win.get_renderer()
    result["renderer"] = type(renderer).__name__ if renderer else None
    yield p.get("hold_s", 0.3)

    if p.get("preview"):
        if p.get("no_preview_warmup"):
            import threading
            from enye import preview_handler

            def _no_warm_up():
                event = threading.Event()
                event.set()
                return event
            preview_handler.warm_up_gpus = _no_warm_up
        marks.append(["preview-requested", _ms(s)])
        win.activate_action("win.preview", None)

        def rendered():
            ph = win.preview_handler
            return bool(ph.web_view) and ph.shown and not ph.loading
        ok = yield from wait_until(rendered, 60)
        if ok:
            marks.append(["preview-rendered", _ms(s)])

    idle_s = p.get("idle_s", 0)
    samples = result.setdefault("idle_gpu_samples", [])
    t0 = time.monotonic()
    samples.append([_ms(s), procfs.gpu_runtime_states()])
    while time.monotonic() - t0 < idle_s:
        yield 0.5
        samples.append([_ms(s), procfs.gpu_runtime_states()])
    result["gpus_after"] = procfs.gpu_runtime_states()
