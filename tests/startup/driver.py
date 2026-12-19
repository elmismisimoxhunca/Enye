"""Runs the real Enye application (started by harness.py) and measures its
startup: time from process start to the first painted frame of the main
window, main-loop gaps, and every interval in which the main thread was in
uninterruptible sleep (state D, e.g. waiting for a runtime-suspended GPU to
resume), with its wchan and Python stack. Writes JSON to $ENYE_TEST_RESULT
and quits $ENYE_TEST_HOLD_MS (default 300) after the first frame.

Measurements start before Gtk is imported, so stalls during Gtk/Adw/GDK
initialisation are seen too (the stall recorder starts later, in do_startup).
"""

import json
import os
import sys
import threading
import time
import traceback

CLOCK = time.CLOCK_BOOTTIME


def now():
    return time.clock_gettime(CLOCK)


def process_start():
    """Process start time on CLOCK_BOOTTIME (seconds)."""
    with open("/proc/self/stat") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return int(fields[19]) / os.sysconf("SC_CLK_TCK")


T_START = process_start()
MAIN_TID = threading.get_native_id()
MAIN_IDENT = threading.get_ident()
MARKS = []
BLOCKED = []           # [start_ms, duration_ms, wchans, [syscall nr, arg0, state], python stack]
GAPS = []              # main loop gaps over GAP_MIN_MS: [end_ms, gap_ms]
GAP_MIN_MS = 100


def ms(t=None):
    return round(((now() if t is None else t) - T_START) * 1000, 1)


def mark(name):
    MARKS.append([name, ms()])


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


# Syscalls in which an idle main loop waits: poll, select, ppoll, pselect6,
# epoll_wait, epoll_pwait (x86-64 numbers). Time in them is not a stall.
IDLE_SYSCALLS = {"7", "23", "271", "270", "232", "281"}


class BlockedSampler(threading.Thread):
    """Samples the main thread every 5 ms and records each interval (>= 20 ms)
    in which it was blocked in the kernel: in uninterruptible sleep (state D)
    or continuously inside the same system call (other than the main loop's
    poll). Opening the node of a runtime-suspended GPU shows up as one long
    openat() with wchans like msleep / rpm_resume / r535_gsp_msgq_wait."""

    def __init__(self):
        super().__init__(name="startup-blocked-sampler", daemon=True)
        self.stop = threading.Event()

    # A thread waiting for a GPU to resume may poll for a while (state R,
    # /proc/.../syscall says "running") inside the same open(): samples
    # of the same call less than MERGE_S apart are one interval.
    MERGE_S = 0.03

    def run(self):
        base = "/proc/self/task/%d/" % MAIN_TID
        current = None
        last_seen = 0
        while not self.stop.wait(0.005):
            stat = _read(base + "stat")
            state = stat.rsplit(")", 1)[1].split()[0] if stat else "?"
            syscall = _read(base + "syscall")
            number = syscall.split(" ")[0]
            in_call = number.isdigit() and number not in IDLE_SYSCALLS
            key = syscall if in_call else ("D" if state == "D" else None)
            t = now()
            if current is not None:
                if key == current[5] or (key is None and t - last_seen < self.MERGE_S
                                         and syscall == "running"):
                    if key is not None:
                        last_seen = t
                        current[1] = round(ms(t) - current[0], 1)
                        wchan = _read(base + "wchan")
                        if wchan and wchan != "0" and wchan not in current[2]:
                            current[2].append(wchan)
                    continue
                if current[1] >= 20:
                    BLOCKED.append(current[:5])
                current = None
            if key is not None:
                frame = sys._current_frames().get(MAIN_IDENT)
                stack = traceback.format_stack(frame)[-6:] if frame else []
                wchan = _read(base + "wchan")
                last_seen = t
                current = [ms(t), 0, [wchan] if wchan and wchan != "0" else [],
                           syscall.split(" ")[:2] + [state],
                           [line.strip() for line in stack], key]


SAMPLER = BlockedSampler()
SAMPLER.start()
mark("driver")

PREFIX = os.environ["ENYE_PREFIX"]
sys.path.insert(1, os.path.join(PREFIX, "share", "enye", "python"))

import gi  # noqa: E402
gi.require_version('Gtk', '4.0')
from gi.repository import Gio, GLib  # noqa: E402

Gio.Resource._register(Gio.resource_load(
    os.path.join(PREFIX, "share", "enye", "enye.gresource")))
mark("gi-imported")

from enye import config, watchdog  # noqa: E402
from enye.application import Application  # noqa: E402
from enye import gpu_warmup  # noqa: E402
mark("enye-imported")

if os.environ.get("ENYE_TEST_NO_PREVIEW_WARMUP") == "1":
    # Measure what the preview does without its own GPU warm-up.
    import threading as _threading
    from enye import preview_handler  # noqa: E402

    def _no_warm_up():
        event = _threading.Event()
        event.set()
        return event
    preview_handler.warm_up_gpus = _no_warm_up


def dgpu_states():
    out = {}
    base = "/sys/bus/pci/devices"
    try:
        devices = os.listdir(base)
    except OSError:
        return out
    for dev in devices:
        if _read(os.path.join(base, dev, "class")).startswith("0x03"):
            out[dev] = _read(os.path.join(base, dev, "power", "runtime_status"))
    return out


def main():
    decision = gpu_warmup.get_decision()
    result = {"renderer_env": os.environ.get("GSK_RENDERER"),
              "gpu_decision": {"action": decision.action,
                               "reason": decision.reason,
                               "hidden": decision.hidden,
                               "gpus": [repr(g) for g in decision.gpus],
                               "vk_disable": os.environ.get(
                                   "VK_LOADER_DRIVERS_DISABLE")}
              if decision else None,
              "gpus_before": dgpu_states()}
    app = Application(config.APP_ID)
    app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
    last = [None]

    def beat():
        t = now()
        if last[0] is not None and (t - last[0]) * 1000 > GAP_MIN_MS:
            GAPS.append([ms(t), round((t - last[0]) * 1000, 1)])
        last[0] = t
        return GLib.SOURCE_CONTINUE

    state = {}

    def finish():
        if state.get("finished"):
            return GLib.SOURCE_REMOVE
        state["finished"] = True
        result["timed_out"] = "painted" not in state
        result["gpus_after"] = dgpu_states()
        SAMPLER.stop.set()
        SAMPLER.join()
        rec = watchdog.get_recorder()
        result["recorder_events"] = list(rec.events) if rec else None
        result.update(marks=MARKS, blocked=BLOCKED, gaps=GAPS)
        with open(os.environ["ENYE_TEST_RESULT"], "w") as f:
            json.dump(result, f, indent=1, default=str)
        for window in app.get_windows():
            window.destroy()
        app.quit()
        return GLib.SOURCE_REMOVE

    def on_paint(clock, win):
        if "painted" in state:
            return
        state["painted"] = True
        mark("first-frame")
        renderer = win.get_renderer()
        result["renderer"] = type(renderer).__name__ if renderer else None
        hold = int(os.environ.get("ENYE_TEST_HOLD_MS", "300"))
        if os.environ.get("ENYE_TEST_PREVIEW") == "1":
            GLib.timeout_add(hold, open_preview, win)
        else:
            GLib.timeout_add(hold, idle_then_finish)

    def open_preview(win):
        mark("preview-requested")
        win.activate_action("win.preview", None)

        def rendered():
            ph = win.preview_handler
            if ph.web_view and ph.shown and not ph.loading:
                mark("preview-rendered")
                idle_then_finish()
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE
        GLib.timeout_add(50, rendered)
        return GLib.SOURCE_REMOVE

    def idle_then_finish():
        """Sample the GPUs' runtime PM state while idle (battery check)."""
        idle_s = float(os.environ.get("ENYE_TEST_IDLE_S", "0"))
        samples = result.setdefault("idle_gpu_samples", [])
        t0 = now()

        def sample():
            samples.append([ms(), dgpu_states()])
            if now() - t0 >= idle_s:
                GLib.idle_add(finish)
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE
        sample()
        if idle_s > 0:
            GLib.timeout_add(500, sample)
        return GLib.SOURCE_REMOVE

    def on_window_added(_app, win):
        if "window" in state:
            return
        state["window"] = win
        mark("window-added")
        win.connect("realize", lambda w: (
            mark("realized"),
            w.get_frame_clock().connect("after-paint", on_paint, w)))

    def on_startup(_app):
        mark("startup-done")
        # Before activation: the first gap measured includes nothing
        # but main loop work from here on.
        beat()
        GLib.timeout_add(20, beat)

    app.connect("window-added", on_window_added)
    app.connect("startup", on_startup)
    # Safety net: never leave a window on the screen.
    timeout = int(os.environ.get("ENYE_TEST_TIMEOUT_S", "20")) + \
        float(os.environ.get("ENYE_TEST_IDLE_S", "0"))
    GLib.timeout_add_seconds(int(timeout), finish)
    mark("run")
    status = app.run([sys.argv[0]] + sys.argv[1:])
    return status


if __name__ == "__main__":
    sys.exit(main())
