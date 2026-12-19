#!/usr/bin/env python3
"""Opening files never blocks the main thread on slow file systems.

ENYE_PREFIX=<install prefix> python3 tests/open/test_open_async.py
(runs the app under its own xvfb-run).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from gi.repository import Gio

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from isolation import isolated_env, UserStateGuard  # noqa: E402
PREFIX = os.environ.get('ENYE_PREFIX')


def run(scenario, path):
    env = isolated_env()
    env.pop('DISPLAY', None)
    env.pop('WAYLAND_DISPLAY', None)
    with UserStateGuard():
        out = subprocess.run(
            ['xvfb-run', '-a', sys.executable, os.path.join(HERE, 'driver.py'), PREFIX, scenario, path],
            capture_output=True, text=True, timeout=60, env=env, start_new_session=True)
    lines = [line for line in out.stdout.splitlines() if line.startswith('{')]
    if not lines:
        raise AssertionError('driver produced no result:\n' + out.stderr[-2000:])
    return json.loads(lines[-1])


@unittest.skipIf(PREFIX is None or shutil.which('xvfb-run') is None,
                 'needs ENYE_PREFIX and xvfb-run')
class OpenAsync(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='enye-open-test-')
        self.path = os.path.join(self.dir, 'doc.md')
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write('# Título\n\nUna línea con ñ.\n')

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_slow_probe_does_not_block(self):
        r = run('slow', self.path)
        self.assertEqual(r['probed'], 1)
        self.assertGreater(r['chars'], 0, 'file was not opened')
        self.assertLess(r['max_gap_ms'], 250, 'main loop stalled during the probe')

    def test_hanging_probe_times_out_and_opens(self):
        r = run('hang', self.path)
        self.assertGreater(r['chars'], 0, 'file was not opened after the timeout')
        self.assertLess(r['max_gap_ms'], 250)

    def test_missing_file_is_not_opened(self):
        r = run('missing', os.path.join(self.dir, 'nope.md'))
        self.assertEqual(r['chars'], 0)
        self.assertEqual(r['windows'], 1)


    def test_follows_gnome_recent_files_settings(self):
        schemas = Gio.SettingsSchemaSource.get_default()
        if schemas is None or schemas.lookup('org.gnome.desktop.privacy', True) is None:
            self.skipTest('org.gnome.desktop.privacy not installed')
        env = isolated_env()
        env.pop('DISPLAY', None)
        with UserStateGuard():
            out = subprocess.run(
                ['xvfb-run', '-a', sys.executable, os.path.join(HERE, 'privacy_check.py'), PREFIX],
                capture_output=True, text=True, timeout=60, env=env, start_new_session=True)
        result = json.loads([l for l in out.stdout.splitlines() if l.startswith('{')][-1])
        self.assertEqual(result['first'], [-1, True])   # keep forever, as GNOME says
        self.assertEqual(result['second'], [7, False])  # follows later changes


if __name__ == '__main__':
    unittest.main()
