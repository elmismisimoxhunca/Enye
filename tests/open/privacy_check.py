"""Prints GTK's recent-files settings after Enye applies GNOME's privacy
settings (run under xvfb-run, GSETTINGS_BACKEND=memory). Usage: PREFIX"""
import json
import os
import sys

pfx = sys.argv[1]
sys.path.insert(0, os.path.join(pfx, 'share', 'enye', 'python'))
import gi  # noqa: E402
gi.require_version('Gtk', '4.0')
from gi.repository import Gio, Gtk  # noqa: E402

Gtk.init()
Gio.Resource._register(Gio.resource_load(os.path.join(pfx, 'share', 'enye', 'enye.gresource')))
os.environ['GSETTINGS_SCHEMA_DIR'] = os.path.join(pfx, 'share', 'glib-2.0', 'schemas') + ':' + os.environ.get('GSETTINGS_SCHEMA_DIR', '')
privacy = Gio.Settings.new('org.gnome.desktop.privacy')
privacy.set_int('recent-files-max-age', -1)
from enye.application import follow_desktop_recent_files_settings  # noqa: E402
keep = follow_desktop_recent_files_settings()
gtk = Gtk.Settings.get_default()
first = (gtk.props.gtk_recent_files_max_age, gtk.props.gtk_recent_files_enabled)
privacy.set_boolean('remember-recent-files', False)
privacy.set_int('recent-files-max-age', 7)
second = (gtk.props.gtk_recent_files_max_age, gtk.props.gtk_recent_files_enabled)
print(json.dumps(dict(first=first, second=second)))
