# Copyright (C) 2022, Manuel Genovés <manuel.genoves@gmail.com>
#               2019, Wolf Vollprecht <w.vollprecht@gmail.com>
# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License version 3, as published
# by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful, but
# WITHOUT ANY WARRANTY; without even the implied warranties of
# MERCHANTABILITY, SATISFACTORY QUALITY, or FITNESS FOR A PARTICULAR
# PURPOSE.  See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program.  If not, see <http://www.gnu.org/licenses/>.
# END LICENSE

from gi.repository import Gio

from enye import config


class Settings(Gio.Settings):

    """
        Enye Settings
    """

    def __init__(self):
        """
            Init Settings
        """
        Gio.Settings.__init__(self)

    @classmethod
    def new(cls):
        """
            Return a new Settings object
        """
        settings = Gio.Settings.new(config.APP_ID)
        settings.__class__ = Settings
        _import_apostrophe_settings_once(settings)
        return settings


APOSTROPHE_SCHEMA = "org.gnome.gitlab.somas.Apostrophe"
# Keys never imported: autosave-period meant "snapshot every N seconds" in
# Apostrophe (default 5) and means "recovery copy interval" in Enye.
_NOT_IMPORTED = {"autosave-period", "imported-apostrophe-settings"}
_import_checked = False


def import_apostrophe_settings(settings, source=None):
    """Copy the settings the user changed in Apostrophe into Enye.

    Only keys that exist in both schemas with the same type and that the user
    actually set in Apostrophe are copied. Returns the list of copied keys.

    The values are whatever the user's dconf holds for Apostrophe at import
    time, which happens once (imported-apostrophe-settings): if something
    else wrote Apostrophe's settings before Enye's first run (a test run
    without GSETTINGS_BACKEND=memory, say), those values are imported, and
    the user has to correct them in Enye's preferences. Tests must always
    use the memory backend.
    """
    if source is None:
        schema_source = Gio.SettingsSchemaSource.get_default()
        schema = schema_source.lookup(APOSTROPHE_SCHEMA, True) if schema_source else None
        if schema is None:
            return []
        source = Gio.Settings.new_full(schema, None, None)
    source_schema = source.props.settings_schema
    own_schema = settings.props.settings_schema
    copied = []
    for key in own_schema.list_keys():
        if key in _NOT_IMPORTED or not source_schema.has_key(key):
            continue
        value = source.get_user_value(key)
        if value is None:
            continue
        own_key = own_schema.get_key(key)
        if not own_key.get_value_type().equal(value.get_type()) or not own_key.range_check(value):
            continue
        try:
            settings.set_value(key, value)
            copied.append(key)
        except Exception:  # pylint: disable=broad-except
            continue
    return copied


def _import_apostrophe_settings_once(settings):
    """On the first run, import the user's Apostrophe preferences."""
    global _import_checked
    if _import_checked:
        return
    _import_checked = True
    try:
        if settings.get_boolean("imported-apostrophe-settings"):
            return
        import_apostrophe_settings(settings)
        settings.set_boolean("imported-apostrophe-settings", True)
    except Exception:  # pylint: disable=broad-except
        # Never let the import get in the way of starting the editor.
        pass
