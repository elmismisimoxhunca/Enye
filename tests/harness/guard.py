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

    # Programs that can legitimately change the watched files when the user
    # runs them (recent files, Enye's recovery copies, dconf).
    EDITORS = ("enye", "apostrophe", "gnome-text-editor", "gedit", "obsidian",
               "nautilus")

    def __init__(self):
        # the user's real environment, before the sandbox replaces it
        self.env = dict(os.environ)
        self._dconf_text = {}
        self.before = self.manifest()
        self._dconf_before = self._dconf_text.get("last")
        self.seen_user_processes = {}
        self.note_user_processes()

    @classmethod
    def user_processes(cls):
        """{pid: description} of known editors running outside the tests:
        no ENYE_TEST_TAG and no temporary XDG_DATA_HOME in their environment
        (so they use the user's real files)."""
        import time
        out = {}
        try:
            boot = time.time() - float(open("/proc/uptime").read().split()[0])
            hz = os.sysconf("SC_CLK_TCK")
        except (OSError, ValueError):
            boot, hz = None, 100
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    argv = [a.decode(errors="replace") for a in f.read().split(b"\0") if a]
                with open(f"/proc/{pid}/environ", "rb") as f:
                    env = dict(e.decode(errors="replace").split("=", 1)
                               for e in f.read().split(b"\0") if b"=" in e)
                with open(f"/proc/{pid}/stat") as f:
                    start = int(f.read().rsplit(")", 1)[1].split()[19])
            except (OSError, ValueError, IndexError):
                continue
            if not argv:
                continue
            words = " ".join(os.path.basename(a) for a in argv[:3]).lower()
            if not any(e in words for e in cls.EDITORS):
                continue
            if "ENYE_TEST_TAG" in env or env.get("XDG_DATA_HOME", "").startswith(("/tmp/", "/var/tmp/")):
                continue
            when = time.strftime("%H:%M:%S", time.localtime(boot + start / hz)) if boot else "?"
            out[int(pid)] = f"pid {pid} started {when}: {' '.join(argv)[:120]}"
        return out

    def note_user_processes(self):
        """Remember the user's own editors seen now (call it now and then
        during a session; changes() also calls it)."""
        self.seen_user_processes.update(self.user_processes())

    def explanation(self):
        """Text for a breach report: the user's own editors seen during the
        session, which may have changed the files themselves."""
        self.note_user_processes()
        parts = []
        dconf = self.dconf_changes()
        if dconf:
            parts.append("dconf keys changed (the desktop also writes dconf: check "
                         "whether these are keys a test could set):\n  "
                         + "\n  ".join(dconf[:20]))
        if self.seen_user_processes:
            parts.append("Changed outside the tests? These editors ran with the user's "
                         "real files during the session:\n  "
                         + "\n  ".join(self.seen_user_processes[p]
                                        for p in sorted(self.seen_user_processes)))
        elif not dconf:
            parts.append("No editor was running outside the tests: a test probably "
                         "escaped the sandbox.")
        return "\n".join(parts)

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
        text = out.decode(errors="replace")
        self._dconf_text["last"] = text
        keys = self._dconf_keys(text)
        kept = "\n".join(f"{k}={v}" for k, v in sorted(keys.items())
                         if k not in self.DESKTOP_STATE_KEYS)
        return hashlib.sha256(kept.encode()).hexdigest()[:16]

    # dconf keys the desktop rewrites as the user works and that no test can
    # write (tests use memory GSettings and their own display): the session
    # saves the Num Lock state whenever the user presses the key.
    DESKTOP_STATE_KEYS = frozenset({
        "/org/gnome/desktop/peripherals/keyboard/numlock-state",
    })

    @staticmethod
    def _dconf_keys(text):
        keys, section = {}, ""
        for line in (text or "").splitlines():
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1]
            elif "=" in line:
                k, v = line.split("=", 1)
                keys[f"/{section}/{k}"] = v
        return keys

    def dconf_changes(self):
        """Keys that differ between the dconf dump at the start and the
        last one taken (by changes()): 'key: before -> after'."""
        a = self._dconf_keys(self._dconf_before)
        b = self._dconf_keys(self._dconf_text.get("last"))
        return [f"{k}: {a.get(k, '(unset)')} -> {b.get(k, '(unset)')}"
                for k in sorted(set(a) | set(b))
                if a.get(k) != b.get(k) and k not in self.DESKTOP_STATE_KEYS]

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
                               + ", ".join(changed[:20]) + "\n" + self.explanation())
