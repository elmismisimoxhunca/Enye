"""Guard against tests touching the user's real files and settings."""

import os
import shutil
from pathlib import Path


class RealDirsGuard:
    """Fingerprint of the user's real files that a test must never touch:
    recent files, Enye's and Apostrophe's data/recovery dirs, and the whole
    dconf database (via `dconf dump /`). Taken before anything else runs
    (pytest_configure); compared at the end of the session."""

    HOME = Path.home()
    FILES = [HOME / ".local" / "share" / "recently-used.xbel"]
    # ~/.local/share/enye also holds a local install of Enye (python, media,
    # gresource...): those entries are skipped, everything else is watched.
    INSTALL = {"python", "lua", "media", "pandoc_templates", "reference_files",
               "styles", "enye.gresource"}
    DIRS = [HOME / ".local" / "share" / "enye",
            HOME / ".local" / "state" / "enye",
            HOME / ".config" / "enye",
            HOME / ".cache" / "enye",
            HOME / ".local" / "share" / "apostrophe-recovery"]

    def __init__(self):
        # the user's real environment, before the sandbox replaces it
        self.env = dict(os.environ)
        self.before = self.manifest()

    @staticmethod
    def _fingerprint(path):
        import hashlib
        try:
            st = os.stat(path)
            with open(path, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()[:16]
            return (st.st_size, st.st_mtime_ns, digest)
        except OSError:
            return None

    def _dconf(self):
        if not shutil.which("dconf"):
            return None
        import hashlib
        import subprocess
        env = dict(self.env)
        env.setdefault("XDG_CONFIG_HOME", str(self.HOME / ".config"))
        try:
            out = subprocess.run(["dconf", "dump", "/"], env=env, capture_output=True,
                                 timeout=20).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        return hashlib.sha256(out).hexdigest()[:16]

    def manifest(self):
        out = {}
        for f in self.FILES:
            out[str(f)] = self._fingerprint(f)
        for d in self.DIRS:
            if not d.exists():
                continue
            out[str(d)] = "dir"
            for root, dirs, files in os.walk(d):
                if Path(root) == self.HOME / ".local" / "share" / "enye":
                    dirs[:] = [x for x in dirs if x not in self.INSTALL]
                    files = [x for x in files if x not in self.INSTALL]
                for f in files:
                    p = os.path.join(root, f)
                    out[p] = self._fingerprint(p)
        out["dconf dump /"] = self._dconf()
        return out

    def changes(self):
        now = self.manifest()
        return sorted(p for p in set(now) | set(self.before)
                      if now.get(p, "gone") != self.before.get(p, "gone"))

    def report(self):
        """Raise RuntimeError listing changes (for scripts)."""
        changed = self.changes()
        if changed:
            raise RuntimeError("ISOLATION BREACH: the user's real files changed: "
                               + ", ".join(changed[:20]))
