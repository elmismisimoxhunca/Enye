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
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

HOME = os.path.expanduser('~')
WATCHED = [
    os.path.join(HOME, '.local', 'share', 'recently-used.xbel'),
    os.path.join(HOME, '.local', 'share', 'enye'),
    os.path.join(HOME, '.local', 'state', 'enye'),
    os.path.join(HOME, '.config', 'dconf', 'user'),
]
# Directories installed by `meson install` are not user state.
_IGNORED_UNDER = [os.path.join(HOME, '.local', 'share', 'enye', 'python'),
                  os.path.join(HOME, '.local', 'share', 'enye', 'media'),
                  os.path.join(HOME, '.local', 'share', 'enye', 'lua'),
                  os.path.join(HOME, '.local', 'share', 'enye', 'pandoc_templates'),
                  os.path.join(HOME, '.local', 'share', 'enye', 'reference_files')]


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
    # Keep Mesa's shader cache persistent: a cold cache shows up as fake
    # first-frame stalls.
    env.setdefault('MESA_SHADER_CACHE_DIR',
                   os.path.join(HOME, '.cache', 'mesa_shader_cache'))
    return env


def _fingerprint(path):
    if not os.path.exists(path):
        return None
    if os.path.isfile(path):
        st = os.stat(path)
        with open(path, 'rb') as f:
            return ('file', st.st_size, hashlib.sha256(f.read()).hexdigest())
    entries = []
    for dirpath, dirnames, filenames in os.walk(path):
        if any(dirpath == p or dirpath.startswith(p + os.sep) for p in _IGNORED_UNDER):
            dirnames[:] = []
            continue
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            entries.append((full, st.st_size, st.st_mtime_ns))
    return ('dir', tuple(sorted(entries)))


class UserStateChanged(AssertionError):
    pass


class UserStateGuard:
    """Raises UserStateChanged on exit if any watched path changed."""

    def __init__(self, paths=None):
        self.paths = list(paths or WATCHED)

    def __enter__(self):
        self.before = {p: _fingerprint(p) for p in self.paths}
        return self

    def changed(self):
        return [p for p in self.paths if _fingerprint(p) != self.before[p]]

    def __exit__(self, exc_type, exc, tb):
        changed = self.changed()
        if changed and exc_type is None:
            raise UserStateChanged('the test run changed the user\'s real state: '
                                   + ', '.join(changed))
        return False


def main(argv):
    if '--' in argv:
        argv = argv[argv.index('--') + 1:]
    if not argv:
        print(__doc__)
        return 2
    with UserStateGuard() as guard:
        rc = subprocess.call(argv, env=isolated_env())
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
