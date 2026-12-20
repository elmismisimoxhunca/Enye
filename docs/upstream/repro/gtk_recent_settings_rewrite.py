"""GTK 4.18: setting gtk-recent-files-enabled on GtkSettings, even to the
value it already has, makes an existing GtkRecentManager rewrite
recently-used.xbel from its in-memory list. If the file changed on disk after
the manager loaded it, the newer entries are lost. (gtk-recent-files-max-age
is not affected: the manager doesn't listen to it. The mgr-set-spin mode sets
both, as Enye did.) The filed-quality reproducer is reports/gtk/.

Run ONLY with a temporary XDG_DATA_HOME (it writes recently-used.xbel there):
  XDG_DATA_HOME=$(mktemp -d) xvfb-run -a python3 gtk_recent_settings_rewrite.py MODE
MODE: set-then-mgr (no rewrite), mgr-set-spin or enabled-only (file rewritten:
the printed size changes from the size written by this script).
"""
import os, sys, time
if not os.environ.get("XDG_DATA_HOME", "").startswith(("/tmp/", "/var/tmp/")):
    sys.exit("set XDG_DATA_HOME to a temporary directory first (this script writes recently-used.xbel)")
import gi; gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gio, GLib
data_home = os.environ['XDG_DATA_HOME']; tmpdir = data_home + '/docs'; os.makedirs(tmpdir, exist_ok=True)
entries = []
for i in range(10):
    path = os.path.join(tmpdir, 'doc-%04d.md' % i); open(path, 'w').write('x')
    stamp = time.strftime('%Y-%m-%dT%H:%M:%S.000000Z', time.gmtime(time.time() - 3600 - i))
    entries.append('<bookmark href="file://%s" added="%s" modified="%s" visited="%s"><info><metadata owner="http://freedesktop.org"><mime:mime-type type="text/markdown"/><bookmark:applications><bookmark:application name="enye" exec="&apos;enye %%u&apos;" modified="%s" count="1"/></bookmark:applications></metadata></info></bookmark>' % (path, stamp, stamp, stamp, stamp))
X = os.path.join(data_home, 'recently-used.xbel')
open(X, 'w').write('<?xml version="1.0" encoding="UTF-8"?>\n<xbel version="1.0" xmlns:bookmark="http://www.freedesktop.org/standards/desktop-bookmarks" xmlns:mime="http://www.freedesktop.org/standards/shared-mime-info">\n' + '\n'.join(entries) + '\n</xbel>\n')
print('written by this script: xbel', os.path.getsize(X))
def spin(n=300):
    ctx = GLib.MainContext.default()
    for _ in range(n): ctx.iteration(False)
order = sys.argv[1]
Gtk.init()
s = Gtk.Settings.get_default()
def setp():
    s.props.gtk_recent_files_max_age = -1
    s.props.gtk_recent_files_enabled = True
if order == 'set-then-mgr':
    setp(); m = Gtk.RecentManager.get_default()
elif order == 'mgr-set-spin':
    m = Gtk.RecentManager.get_default(); setp()
elif order == 'set-spin-mgr':
    setp(); spin(); m = Gtk.RecentManager.get_default()
elif order == 'enabled-only':
    m = Gtk.RecentManager.get_default(); s.props.gtk_recent_files_enabled = True
spin(); time.sleep(0.5); spin()
print(order, 'items', len(m.get_items()), 'xbel', os.path.getsize(X))
