"""Runs Enye with a slow file probe and reports main-loop gaps (JSON).

driver.py PREFIX SCENARIO FILE    (SCENARIO: slow | hang | missing)
"""
import os
import sys
import json
import time

pfx, scenario, path = sys.argv[1], sys.argv[2], sys.argv[3]
os.environ['GSETTINGS_BACKEND'] = 'memory'
os.environ['GSETTINGS_SCHEMA_DIR'] = os.path.join(pfx, 'share', 'glib-2.0', 'schemas')
sys.path.insert(0, os.path.join(pfx, 'share', 'enye', 'python'))
sys.argv = ['enye', path]

from gi.repository import Gio, GLib  # noqa: E402
Gio.Resource._register(Gio.resource_load(os.path.join(pfx, 'share', 'enye', 'enye.gresource')))
from enye import application  # noqa: E402

real_probe = application.probe_files
calls = []


def slow_probe(files, others, cancellable=None):
    calls.append(time.monotonic())
    if scenario == 'hang':
        # Like an unresponsive network mount: blocks until cancelled.
        while not cancellable.is_cancelled():
            time.sleep(0.05)
    else:
        time.sleep(2.0)
    return real_probe(files, others, cancellable)


application.probe_files = slow_probe
if scenario == 'hang':
    application.OPEN_PROBE_TIMEOUT_S = 1

app = application.Application('app.enye.OpenTest')
app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
st = {'last': time.monotonic(), 'max': 0.0, 'started': False, 't0': time.monotonic()}


def beat():
    now = time.monotonic()
    if st['started']:
        st['max'] = max(st['max'], now - st['last'])
    st['last'] = now
    return True


def check():
    if calls and not st['started']:
        st['started'] = True
        st['last'] = time.monotonic()
    win = app.get_active_window()
    chars = win.textview.buffer.get_char_count() if win else 0
    elapsed = time.monotonic() - st['t0']
    if chars or elapsed > 8:
        print(json.dumps(dict(scenario=scenario, probed=len(calls), chars=chars,
                              max_gap_ms=round(st['max'] * 1000),
                              windows=len(app.get_windows()))), flush=True)
        os._exit(0)
    return True


GLib.timeout_add(10, beat)
GLib.timeout_add(50, check)
app.run(sys.argv)
