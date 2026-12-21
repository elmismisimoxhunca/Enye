"""Keep tests away from the user's real session state.

Under Xvfb GTK has no XSettings and prunes ~/.local/share/recently-used.xbel
to 30 days whenever a file is opened, so every Enye/GTK process started by a
test must use private XDG directories and in-memory GSettings.

    from isolation import isolated_env, UserStateGuard
    env = isolated_env()            # dict for subprocess / os.environ.update
    with UserStateGuard():          # fails if the user's state changed
        ...

``python3 tests/isolation.py -- CMD ...`` runs CMD isolated and guarded.
"""
import atexit
import os
import shutil
import subprocess
import sys
import tempfile

HOME = os.path.expanduser('~')

# The one guard implementation lives in the shared harness
# (tests/harness/guard.py, RealDirsGuard); this module only adapts it for
# scripts that are not run through pytest.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'harness'))
from _loader import load as _load_harness  # noqa: E402

RealDirsGuard = _load_harness().guard.RealDirsGuard


def isolated_env(base=None, root=None):
    """A copy of ``base`` (default os.environ) with private XDG_*_HOME
    directories and GSETTINGS_BACKEND=memory. The directories are removed at
    exit unless ``root`` is given."""
    env = dict(os.environ if base is None else base)
    if root is None:
        root = tempfile.mkdtemp(prefix='enye-test-home-')
        atexit.register(shutil.rmtree, root, True)
    for name in ('DATA', 'CONFIG', 'STATE', 'CACHE'):
        path = os.path.join(root, name.lower())
        os.makedirs(path, exist_ok=True)
        env['XDG_%s_HOME' % name] = path
    env['GSETTINGS_BACKEND'] = 'memory'
    # Never the user's session bus: a GApplication with Enye's ID would
    # find the user's running Enye there, hand it the command line (open
    # these files) and exit. main() runs commands under dbus-run-session;
    # in-process users get no session bus at all (GApplication then runs
    # as a non-unique instance).
    # As in the harness sandbox: no gvfs, accessibility bus or portals to
    # start on the private bus.
    for key, value in (('GIO_USE_VFS', 'local'), ('GIO_USE_VOLUME_MONITOR', 'unix'),
                       ('GTK_A11Y', 'none'), ('NO_AT_BRIDGE', '1'),
                       ('GTK_USE_PORTAL', '0'), ('GDK_DEBUG', 'no-portals'),
                       ('ADW_DISABLE_PORTAL', '1')):
        env.setdefault(key, value)
    # Private runtime dir too: WebKit's sandbox and services activated on the
    # private bus (portals) otherwise use the user's /run/user/UID.
    runtime = os.path.join(root, 'runtime')
    os.makedirs(runtime, mode=0o700, exist_ok=True)
    env['XDG_RUNTIME_DIR'] = runtime
    if env.get('ENYE_PRIVATE_BUS') != '1':      # not already under main()
        env['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=/nonexistent/enye-isolated-no-bus'
    # Keep Mesa's shader cache persistent: a cold cache shows up as fake
    # first-frame stalls.
    env.setdefault('MESA_SHADER_CACHE_DIR',
                   os.path.join(HOME, '.cache', 'mesa_shader_cache'))
    return env


class UserStateChanged(AssertionError):
    pass


class UserStateGuard:
    """Context manager around the harness's RealDirsGuard: raises
    UserStateChanged on exit if the user's real recent files, Enye dirs or
    dconf database changed."""

    def __enter__(self):
        self.guard = RealDirsGuard()
        return self

    def changed(self):
        return self.guard.changes()

    def __exit__(self, exc_type, exc, tb):
        changed = self.changed()
        if changed and exc_type is None:
            raise UserStateChanged("the test run changed the user's real state: "
                                   + ', '.join(changed[:20]))
        return False


def main(argv):
    if '--' in argv:
        argv = argv[argv.index('--') + 1:]
    if not argv:
        print(__doc__)
        return 2
    if shutil.which('dbus-run-session') is None:
        print('isolation.py: dbus-run-session is required (private session bus)',
              file=sys.stderr)
        return 2
    with UserStateGuard() as guard:
        env = isolated_env()
        env['ENYE_PRIVATE_BUS'] = '1'
        # The harness's bus configuration: an empty service directory, so
        # nothing (portals, keyring, accessibility) is activated on it.
        root = tempfile.mkdtemp(prefix='enye-test-bus-')
        atexit.register(shutil.rmtree, root, True)
        services = os.path.join(root, 'services')
        os.makedirs(services)
        conf = os.path.join(root, 'bus.conf')
        with open(conf, 'w') as f:
            f.write(_load_harness().environment.DBUS_CONF.format(
                sock_dir=root, services=services))
        rc = subprocess.call(['dbus-run-session', '--config-file=' + conf, '--']
                             + list(argv), env=env)
    changed = guard.changed()
    if changed:
        print('ISOLATION FAILURE: user state changed: ' + ', '.join(changed), file=sys.stderr)
        return rc or 3
    return rc


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except UserStateChanged as error:
        print('ISOLATION FAILURE: %s' % error, file=sys.stderr)
        sys.exit(3)


def enye_prefix():
    """Install prefix of the Enye build under test: $ENYE_PREFIX, else the
    shared harness's cached meson build of this tree (None if unavailable)."""
    if os.environ.get('ENYE_PREFIX'):
        return os.environ['ENYE_PREFIX']
    try:
        target = _load_harness().targets.enye()
    except Exception:  # pylint: disable=broad-except
        return None
    return os.path.dirname(os.path.dirname(os.path.dirname(target.python_path)))
