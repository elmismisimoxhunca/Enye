#!/usr/bin/env python3
"""First-run import of Apostrophe's settings (no display needed).

ENYE_PREFIX=<install prefix> python3 tests/settings/test_settings_import.py
"""
import os
import sys
import unittest

PREFIX = os.environ.get('ENYE_PREFIX')
if PREFIX:
    sys.path.insert(0, os.path.join(PREFIX, 'share', 'enye', 'python'))
    os.environ['GSETTINGS_SCHEMA_DIR'] = os.path.join(PREFIX, 'share', 'glib-2.0', 'schemas')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from isolation import isolated_env  # noqa: E402
os.environ.update(isolated_env())
os.environ['GSETTINGS_BACKEND'] = 'memory'

from gi.repository import Gio  # noqa: E402


def apostrophe_schema():
    src = Gio.SettingsSchemaSource.get_default()
    return src.lookup('org.gnome.gitlab.somas.Apostrophe', True) if src else None


@unittest.skipIf(PREFIX is None, 'ENYE_PREFIX not set')
class SettingsImport(unittest.TestCase):
    def setUp(self):
        from enye import config, settings
        self.settings_mod = settings
        backend = Gio.memory_settings_backend_new()
        own_schema = Gio.SettingsSchemaSource.get_default().lookup(config.APP_ID, True)
        self.own = Gio.Settings.new_full(own_schema, backend, None)

    @unittest.skipIf(apostrophe_schema() is None, 'Apostrophe schema not installed')
    def test_copies_only_user_set_keys(self):
        src_backend = Gio.memory_settings_backend_new()
        src = Gio.Settings.new_full(apostrophe_schema(), src_backend, None)
        src.set_string('color-scheme', 'dark')
        src.set_int('characters-per-line', 66)
        src.set_boolean('autohide-headerbar', True)
        if apostrophe_schema().has_key('autosave-period'):
            src.set_int('autosave-period', 5)
        copied = self.settings_mod.import_apostrophe_settings(self.own, src)
        self.assertEqual(sorted(copied), ['autohide-headerbar', 'characters-per-line', 'color-scheme'])
        self.assertEqual(self.own.get_string('color-scheme'), 'dark')
        self.assertEqual(self.own.get_int('characters-per-line'), 66)
        self.assertTrue(self.own.get_boolean('autohide-headerbar'))
        # autosave-period changed meaning: never imported
        self.assertEqual(self.own.get_int('autosave-period'), 30)

    @unittest.skipIf(apostrophe_schema() is None, 'Apostrophe schema not installed')
    def test_nothing_set_nothing_copied(self):
        src = Gio.Settings.new_full(apostrophe_schema(), Gio.memory_settings_backend_new(), None)
        self.assertEqual(self.settings_mod.import_apostrophe_settings(self.own, src), [])

    def test_missing_schema_is_harmless(self):
        # import_apostrophe_settings(settings) with the default source either
        # finds the schema or returns [] -- it must never raise.
        self.assertIsInstance(self.settings_mod.import_apostrophe_settings(self.own), list)


if __name__ == '__main__':
    unittest.main()
