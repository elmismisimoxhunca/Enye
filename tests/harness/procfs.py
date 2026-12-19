"""Small /proc readers (Linux only, no third-party dependencies)."""

import os

CLK_TCK = os.sysconf("SC_CLK_TCK")
PAGE_KB = os.sysconf("SC_PAGE_SIZE") // 1024


def _stat_fields(pid, tid=None):
    path = f"/proc/{pid}/task/{tid}/stat" if tid else f"/proc/{pid}/stat"
    with open(path) as f:
        data = f.read()
    # comm may contain spaces/parentheses: split on the last ')'
    head, tail = data.rsplit(")", 1)
    comm = head.split("(", 1)[1]
    return comm, tail.split()


def stat(pid):
    """Return dict with comm, state, ppid, pgid, sid, utime, stime, cutime,
    cstime (seconds), starttime (ticks), threads, rss_kb."""
    comm, f = _stat_fields(pid)
    # f[0] is state (field 3 in proc(5)); indices shifted by 3.
    return {
        "pid": int(pid),
        "comm": comm,
        "state": f[0],
        "ppid": int(f[1]),
        "pgid": int(f[2]),
        "sid": int(f[3]),
        "utime": int(f[11]) / CLK_TCK,
        "stime": int(f[12]) / CLK_TCK,
        "cutime": int(f[13]) / CLK_TCK,
        "cstime": int(f[14]) / CLK_TCK,
        "threads": int(f[17]),
        "starttime": int(f[19]),
        "rss_kb": int(f[21]) * PAGE_KB,
    }


def all_pids():
    return [int(p) for p in os.listdir("/proc") if p.isdigit()]


def snapshot():
    """Stat every process we can read."""
    out = {}
    for pid in all_pids():
        try:
            out[pid] = stat(pid)
        except (OSError, ValueError, IndexError):
            pass
    return out


def _children(pid):
    out = []
    for tid in threads(pid):
        try:
            with open(f"/proc/{pid}/task/{tid}/children") as f:
                out.extend(int(c) for c in f.read().split())
        except OSError:
            pass
    return out


def descendants(root, snap=None):
    """All live descendants of *root* (list of stat dicts).

    Without *snap*, walks /proc/PID/task/TID/children (cheap); with a
    snapshot of all processes, uses their ppid links."""
    if snap is None:
        out, todo = [], [root]
        while todo:
            for c in _children(todo.pop()):
                try:
                    out.append(stat(c))
                    todo.append(c)
                except (OSError, ValueError, IndexError):
                    pass
        return out
    children = {}
    for st in snap.values():
        children.setdefault(st["ppid"], []).append(st)
    out, todo = [], [root]
    while todo:
        for st in children.get(todo.pop(), []):
            out.append(st)
            todo.append(st["pid"])
    return out


def session_members(sid, snap=None):
    snap = snap or snapshot()
    return [st for st in snap.values() if st["sid"] == sid]


def alive(pid, starttime):
    """True if *pid* still exists and is the same process (not a reused PID)
    and is not a zombie."""
    try:
        st = stat(pid)
    except (OSError, ValueError, IndexError):
        return False
    return st["starttime"] == starttime and st["state"] != "Z"


def wchan(pid, tid=None):
    path = f"/proc/{pid}/task/{tid}/wchan" if tid else f"/proc/{pid}/wchan"
    try:
        with open(path) as f:
            return f.read().strip() or "0"
    except OSError:
        return "?"


def syscall(pid, tid=None):
    """First field of /proc/.../syscall: the syscall number the task is
    blocked in, or 'running'. Readable for our own processes."""
    path = f"/proc/{pid}/task/{tid}/syscall" if tid else f"/proc/{pid}/syscall"
    try:
        with open(path) as f:
            return f.read().split()[0]
    except (OSError, IndexError):
        return "?"


def threads(pid):
    try:
        return [int(t) for t in os.listdir(f"/proc/{pid}/task")]
    except OSError:
        return []


def thread_names(pid):
    out = {}
    for tid in threads(pid):
        try:
            with open(f"/proc/{pid}/task/{tid}/comm") as f:
                out[tid] = f.read().strip()
        except OSError:
            pass
    return out


def cmdline(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        return ""


def tagged(tag):
    """PIDs whose environment contains ENYE_TEST_TAG=<tag> (our processes,
    wherever they were reparented)."""
    if not tag:
        return []
    needle = f"ENYE_TEST_TAG={tag}".encode()
    out = []
    for pid in all_pids():
        try:
            with open(f"/proc/{pid}/environ", "rb") as f:
                if needle in f.read().split(b"\0"):
                    out.append(pid)
        except OSError:
            pass
    return out


def gpu_runtime_states(base="/sys/bus/pci/devices"):
    """{PCI address: runtime PM status} ("active", "suspended", "resuming",
    "suspending", "unsupported"...) of every display-class PCI device. A
    hybrid laptop's idle dGPU is "suspended"; waking it costs 0.3-2 s of
    uninterruptible sleep in whoever opens its render node first."""
    out = {}
    try:
        devices = os.listdir(base)
    except OSError:
        return out
    for dev in devices:
        try:
            with open(os.path.join(base, dev, "class")) as f:
                if not f.read().startswith("0x03"):
                    continue
            with open(os.path.join(base, dev, "power", "runtime_status")) as f:
                out[dev] = f.read().strip()
        except OSError:
            continue
    return out


def wait_for_suspended_gpu(timeout, base="/sys/bus/pci/devices", poll=0.5):
    """On a machine with several GPUs, wait until one is runtime-suspended
    (a hybrid laptop's idle dGPU) and return its PCI address; None with a
    single GPU, without runtime PM, or if none suspends within *timeout* s."""
    import time
    deadline = time.monotonic() + timeout
    while len(gpu_runtime_states(base)) > 1:
        for dev, state in gpu_runtime_states(base).items():
            if state == "suspended":
                return dev
        if time.monotonic() >= deadline:
            return None
        time.sleep(poll)
    return None


def die_with_parent():
    """preexec_fn for subprocess.Popen: the child gets SIGKILL when the
    process (thread) that started it dies, so a crashed test run never
    leaves Xvfb, dbus-daemon or an editor behind."""
    import ctypes
    import signal
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl(1, signal.SIGKILL, 0, 0, 0)       # PR_SET_PDEATHSIG
