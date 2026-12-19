"""Prints GTK's recent-files settings after Enye applies GNOME's privacy
settings. Started by test_open_async.py inside the shared harness's sandbox
(private display, GSETTINGS_BACKEND=memory). Usage: PYTHON_PATH GRESOURCE"""
import json
import os
import sys

python_path, gresource = sys.argv[1:3]
sys.path.insert(0, python_path)
import gi  # noqa: E402
gi.require_version('Gtk', '4.0')
from gi.repository import Gio, Gtk  # noqa: E402

Gtk.init()
Gio.Resource._register(Gio.resource_load(gresource))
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
