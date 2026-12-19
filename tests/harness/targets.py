"""Editor builds the harness can drive.

A *target* says where an editor's Python package, compiled GResource and
GSettings schemas live, so that ``agent.py`` can start it in-process.

Three kinds are supported:

* ``enye``                : the source tree this file belongs to (or any
                            Enye tree), built with meson into a cache prefix.
* ``apostrophe-debian``   : Debian's packaged Apostrophe 3.2
                            (/usr/lib/python3/dist-packages/apostrophe).
* ``apostrophe-upstream`` : upstream Apostrophe at a git revision (default
                            f7c518a, the commit Enye forked from), checked
                            out in a temporary worktree and built with meson.

Builds go to ``$ENYE_TEST_CACHE`` (default ``~/.cache/enye-tests``).
Nothing is installed system-wide.
"""

import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UPSTREAM_BASE_REV = "f7c518a"


def cache_dir() -> Path:
    d = Path(os.environ.get("ENYE_TEST_CACHE",
                            Path.home() / ".cache" / "enye-tests"))
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclasses.dataclass
class Target:
    name: str             # short label used in reports
    package: str          # python package name: "enye" or "apostrophe"
    python_path: str      # directory containing the package
    gresource: str        # compiled .gresource file
    schema_dir: str       # directory with gschemas.compiled ("" = system)
    description: str = ""
    revision: str = ""

    def to_json(self) -> str:
        return json.dumps(dataclasses.asdict(self))

    @classmethod
    def from_json(cls, text: str) -> "Target":
        return cls(**json.loads(text))


def _run(cmd, cwd=None, log=None):
    res = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    if log is not None:
        Path(log).write_text(res.stdout)
    if res.returncode != 0:
        raise RuntimeError(f"command failed ({res.returncode}): {' '.join(map(str, cmd))}\n"
                           + res.stdout[-4000:])
    return res.stdout


def _git(*args, cwd=REPO_ROOT):
    return _run(["git", *args], cwd=cwd).strip()


class _Lock:
    """Inter-process lock so concurrent test runs don't build the same tree
    at the same time."""

    def __init__(self, name):
        self.path = cache_dir() / f"{name}.lock"

    def __enter__(self):
        import fcntl
        self.fd = open(self.path, "w")
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        self.fd.close()


def _meson_build(src: Path, key: str) -> Path:
    """Build *src* with meson into a cached prefix and return the prefix."""
    with _Lock(key):
        return _meson_build_locked(src, key)


def _meson_build_locked(src: Path, key: str) -> Path:
    base = cache_dir() / "builds" / key
    build, prefix = base / "build", base / "prefix"
    meson = shutil.which("meson")
    if meson is None:
        raise RuntimeError("meson is not installed")
    base.mkdir(parents=True, exist_ok=True)
    if not (build / "build.ninja").exists():
        if build.exists():
            shutil.rmtree(build)
        _run([meson, "setup", str(build), f"--prefix={prefix}"], cwd=src,
             log=base / "setup.log")
    # Incremental: cheap when nothing changed.
    _run([meson, "install", "-C", str(build), "--quiet"], cwd=src,
         log=base / "install.log")
    return prefix


def enye(src: os.PathLike | str | None = None) -> Target:
    """Build the Enye tree at *src* (default: this checkout)."""
    src = Path(src or REPO_ROOT).resolve()
    key = "enye-" + hashlib.sha1(str(src).encode()).hexdigest()[:10]
    prefix = _meson_build(src, key)
    try:
        rev = _git("rev-parse", "--short", "HEAD", cwd=src)
        if _git("status", "--porcelain", "--untracked-files=no", cwd=src):
            rev += "+dirty"
    except Exception:  # noqa: BLE001 - not a git tree
        rev = "unknown"
    return Target(
        name="enye",
        package="enye",
        python_path=str(prefix / "share" / "enye" / "python"),
        gresource=str(prefix / "share" / "enye" / "enye.gresource"),
        schema_dir=str(prefix / "share" / "glib-2.0" / "schemas"),
        description=f"Enye ({src})",
        revision=rev,
    )


def apostrophe_debian() -> Target:
    pkg = Path("/usr/lib/python3/dist-packages/apostrophe")
    res = Path("/usr/share/apostrophe/apostrophe.gresource")
    if not pkg.is_dir() or not res.exists():
        raise RuntimeError("Debian's apostrophe package is not installed")
    version = "?"
    try:
        version = subprocess.run(["dpkg-query", "-W", "-f=${Version}", "apostrophe"],
                                 capture_output=True, text=True).stdout.strip()
    except OSError:
        pass
    return Target(
        name="apostrophe-debian",
        package="apostrophe",
        python_path=str(pkg.parent),
        gresource=str(res),
        schema_dir="",
        description=f"Debian apostrophe {version}",
        revision=version,
    )


def _legacy_meson_patch(meson_build: Path):
    """Upstream Apostrophe requires -dev pkg-config files (gobject-introspection,
    gtk4, libadwaita) that are not needed at runtime and are often missing.
    Make those checks optional in the temporary checkout only."""
    text = meson_build.read_text()
    text = re.sub(r"^dependency\('([^']+)'((?:, version: '[^']*')?)\)",
                  r"dependency('\1'\2, required: false)", text, flags=re.M)
    meson_build.write_text(text)


def apostrophe_upstream(rev: str = UPSTREAM_BASE_REV) -> Target:
    """Upstream Apostrophe at *rev*, from this repository's history."""
    full = _git("rev-parse", rev)
    key = f"apostrophe-{full[:10]}"
    base = cache_dir() / "builds" / key
    prefix = base / "prefix"
    pydir = prefix / "lib" / "python3" / "dist-packages"
    with _Lock(key + "-checkout"):
        if not (pydir / "apostrophe").is_dir():
            _build_upstream(full, key)
    return Target(
        name="apostrophe-upstream",
        package="apostrophe",
        python_path=str(pydir),
        gresource=str(prefix / "share" / "apostrophe" / "apostrophe.gresource"),
        schema_dir=str(prefix / "share" / "glib-2.0" / "schemas"),
        description=f"upstream Apostrophe {full[:10]}",
        revision=full[:10],
    )


def _build_upstream(full, key):
    base = cache_dir() / "builds" / key
    tmp = Path(tempfile.mkdtemp(prefix="enye-upstream-"))
    wt = tmp / "src"
    _git("worktree", "add", "--detach", str(wt), full)
    try:
        _legacy_meson_patch(wt / "meson.build")
        _meson_build(wt, key)
    finally:
        _git("worktree", "remove", "--force", str(wt))
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(base / "build", ignore_errors=True)


def by_name(name: str) -> Target:
    """``enye``, ``enye:/path/to/tree``, ``apostrophe-debian``,
    ``apostrophe-upstream`` or ``apostrophe-upstream:<rev>``."""
    kind, _, arg = name.partition(":")
    if kind == "enye":
        return enye(arg or None)
    if kind == "apostrophe-debian":
        return apostrophe_debian()
    if kind == "apostrophe-upstream":
        return apostrophe_upstream(arg or UPSTREAM_BASE_REV)
    raise ValueError(f"unknown target {name!r}")
