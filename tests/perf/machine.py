# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
"""Machine state for performance results: when numbers drift between runs
of the same code, these tell whether it was the CPU (governor, frequency,
temperature), other load, or the user's own editor running alongside."""

import glob
import os
import statistics


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except (OSError, ValueError):
        return None


def state():
    freqs = [int(v) / 1000 for v in (_read(p) for p in
             glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")) if v]
    temps = [int(v) / 1000 for v in (_read(p) for p in
             glob.glob("/sys/class/thermal/thermal_zone*/temp")) if v and v.lstrip("-").isdigit()]
    user_editors = 0
    for d in glob.glob("/proc/[0-9]*"):
        cmd = (_read(d + "/cmdline") or "").split("\0")
        if any(c.endswith("/.local/bin/enye") or c.endswith("/bin/apostrophe") for c in cmd[:2]):
            user_editors += 1
    return {
        "load": [round(x, 2) for x in os.getloadavg()],
        "governor": _read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"),
        "mhz_min_median_max": ([round(min(freqs)), round(statistics.median(freqs)),
                                round(max(freqs))] if freqs else None),
        "temp_c_max": max(temps) if temps else None,
        "user_editors_running": user_editors,
    }


def describe(st=None):
    st = st or state()
    return (f"machine: load {st['load']}, governor {st['governor']}, "
            f"MHz min/median/max {st['mhz_min_median_max']}, "
            f"hottest zone {st['temp_c_max']} °C, user's editors running "
            f"{st['user_editors_running']}")
