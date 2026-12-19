"""Shared pytest configuration and fixtures for Enye's test suite.

Fixtures (see tests/harness/README.md for the full API):

    sandbox   session  private Xvfb + D-Bus + temp XDG dirs + memory GSettings
    target    session  the editor build under test (--target, default: enye)
    editor    session  harness.Editor: editor.run(scenario, doc, params=...)
    corpus    session  dict name -> path of the synthetic documents
    doc_copy  function copy a document into tmp_path (never test on originals)
    perf      session  perf.check(cond, msg): fail, or only report with
                       --perf-mode=report (slow/shared CI machines)
    record    session  record(name, run_result): adds a run to the summary

Markers: gui, perf, stress, long, hygiene (see pytest.ini).
"""

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
REPO_ROOT = TESTS.parent
# The repository root (for "import enye" in unit tests). tests/ itself is
# NOT put on sys.path: suites have their own harness.py/corpus.py modules.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_enye_harness():
    """Import tests/harness as ``enye_harness`` (see harness/_loader.py)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_enye_harness_loader",
                                                  TESTS / "harness" / "_loader.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.load()


_eh = _load_enye_harness()
Editor, Sandbox, targets = _eh.Editor, _eh.Sandbox, _eh.targets
SandboxError = _eh.environment.SandboxError
corpus_gen = _eh.corpus


# tests/engine/test_markup_incremental.py is a standalone script run by
# tests/run-engine-tests.sh (it exits at import without ENYE_PREFIX);
# scripts/run-tests runs it as its own step.
collect_ignore_glob = [] if os.environ.get("ENYE_PREFIX") else ["engine/*"]


# Variables exported to the pytest process itself, so suites that use GTK
# in-process (tests/stats/test_gtk.py, tests/engine...) also run on the
# private display/bus with private XDG dirs and in-memory settings, never on
# the user's desktop. HOME is left alone (build caches live there).
_INPROCESS_VARS = ("DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "GDK_BACKEND",
                   "GSETTINGS_BACKEND", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
                   "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
                   "GTK_A11Y", "NO_AT_BRIDGE", "GTK_USE_PORTAL", "GDK_DEBUG",
                   "GIO_USE_VFS", "GIO_USE_VOLUME_MONITOR", "GSK_RENDERER",
                   "GDK_DISABLE", "MESA_SHADER_CACHE_DIR")


def _start_session_sandbox(config):
    if _gui_missing():
        return
    try:
        sb = Sandbox().start()
    except SandboxError as e:
        config._enye_sandbox_error = str(e)
        return
    config._enye_sandbox = sb
    env = sb.base_env()
    if not sb.real_display:
        os.environ.pop("WAYLAND_DISPLAY", None)
    for var in _INPROCESS_VARS:
        if var in env:
            os.environ[var] = env[var]
        elif var in ("GSK_RENDERER", "GDK_DISABLE", "GDK_BACKEND"):
            os.environ.pop(var, None)


def pytest_unconfigure(config):
    sb = getattr(config, "_enye_sandbox", None)
    if sb is not None:
        sb.close()


def pytest_configure(config):
    _start_session_sandbox(config)
    # tests/save/conftest.py looks for a meson build dir; point it at the
    # harness build of this tree so those tests don't skip.
    if os.environ.get("ENYE_BUILD_DIR") or not shutil.which("meson"):
        return
    if config.getoption("--target").split(":")[0] != "enye":
        return
    try:
        tgt = targets.enye(config.getoption("--target").partition(":")[2] or None)
    except Exception:  # noqa: BLE001 - reported by the target fixture later
        return
    build = Path(tgt.python_path).parents[3] / "build"
    if (build / "config.py").exists():
        os.environ["ENYE_BUILD_DIR"] = str(build)


def pytest_addoption(parser):
    g = parser.getgroup("enye")
    g.addoption("--target", default=os.environ.get("ENYE_TEST_TARGET", "enye"),
                help="editor to test: enye[:/path], apostrophe-debian, "
                     "apostrophe-upstream[:rev] (default: enye = this tree)")
    g.addoption("--perf-mode", default=os.environ.get("ENYE_PERF_MODE", "enforce"),
                choices=["enforce", "report"],
                help="enforce: perf limits fail tests; report: only report them")
    g.addoption("--stress-seconds", type=float,
                default=float(os.environ.get("ENYE_STRESS_SECONDS", 60)),
                help="duration of the sustained typing stress test (default 60)")
    g.addoption("--long-minutes", type=float,
                default=float(os.environ.get("ENYE_LONG_MINUTES", 20)),
                help="duration of the long mixed session (default 20)")
    g.addoption("--results-dir", default=os.environ.get("ENYE_RESULTS_DIR"),
                help="write every run's JSON and a summary.md here")
    g.addoption("--keep-runs", action="store_true",
                help="keep the per-run work directories (spec, stderr, result)")


# ---------------------------------------------------------------------------
# Skip GUI tests cleanly when the environment can't run them.
# ---------------------------------------------------------------------------
def _gui_missing():
    missing = [p for p in ("Xvfb", "dbus-daemon", "meson") if shutil.which(p) is None]
    try:
        import gi  # noqa: F401
    except ImportError:
        missing.append("python3-gi")
    return missing


def pytest_collection_modifyitems(config, items):
    missing = _gui_missing()
    if missing:
        skip = pytest.mark.skip(reason="GUI test needs: " + ", ".join(missing))
        for item in items:
            if any(item.get_closest_marker(m) for m in
                   ("gui", "perf", "stress", "long", "hygiene")):
                item.add_marker(skip)


# ---------------------------------------------------------------------------
# Isolation guard: the user's real Enye dirs must not change during tests.
# ---------------------------------------------------------------------------
class RealDirsGuard:
    DIRS = [Path.home() / ".local" / "share" / "enye",
            Path.home() / ".local" / "state" / "enye",
            Path.home() / ".config" / "enye",
            Path.home() / ".cache" / "enye"]

    def __init__(self):
        self.before = self.manifest()

    def manifest(self):
        out = {}
        for d in self.DIRS:
            if not d.exists():
                continue
            out[str(d)] = None
            for root, _dirs, files in os.walk(d):
                for f in files:
                    p = os.path.join(root, f)
                    try:
                        st = os.stat(p)
                        out[p] = (st.st_size, st.st_mtime_ns)
                    except OSError:
                        pass
        return out

    def changes(self):
        now = self.manifest()
        return sorted(p for p in set(now) | set(self.before)
                      if now.get(p, "gone") != self.before.get(p, "gone"))


def pytest_sessionstart(session):
    session.config._enye_guard = RealDirsGuard()


def pytest_sessionfinish(session, exitstatus):
    guard = getattr(session.config, "_enye_guard", None)
    if guard is None:
        return
    changed = guard.changes()
    if changed:
        tr = session.config.pluginmanager.get_plugin("terminalreporter")
        msg = ("ISOLATION BREACH: the user's real Enye directories changed during the "
               "test session (a test escaped the sandbox):\n  " + "\n  ".join(changed[:20]))
        if tr:
            tr.write_line(msg, red=True, bold=True)
        else:
            print(msg, file=sys.stderr)
        session.exitstatus = 1


@pytest.fixture(scope="session")
def real_dirs_guard(request):
    return request.config._enye_guard


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session")
def sandbox(request):
    sb = getattr(request.config, "_enye_sandbox", None)
    if sb is None:
        pytest.skip("cannot start sandbox: "
                    + getattr(request.config, "_enye_sandbox_error", "GUI tools missing"))
    return sb


@pytest.fixture(scope="session")
def target(request):
    name = request.config.getoption("--target")
    try:
        return targets.by_name(name)
    except RuntimeError as e:
        pytest.fail(f"cannot build target {name!r}: {e}", pytrace=False)


@pytest.fixture(scope="session")
def editor(sandbox, target, request, tmp_path_factory):
    keep = request.config.getoption("--keep-runs")
    root = tmp_path_factory.mktemp("runs")
    ed = Editor(sandbox, target, workroot=root, keep=keep)
    yield ed
    ed.close()


@pytest.fixture(scope="session")
def corpus():
    return {name: corpus_gen.path_for(name) for name in corpus_gen.DOCUMENTS}


@pytest.fixture
def doc_copy(tmp_path):
    def copy(src, name=None):
        dst = tmp_path / (name or Path(src).name)
        shutil.copyfile(src, dst)
        return dst
    return copy


class _Perf:
    def __init__(self, mode, report):
        self.mode = mode
        self.report = report

    @property
    def enforce(self):
        return self.mode == "enforce"

    def check(self, cond, msg):
        """Fail (enforce) or record a 'PERF LIMIT EXCEEDED' line (report)."""
        if cond:
            return True
        if self.enforce:
            pytest.fail(msg, pytrace=False)
        self.report.notes.append("PERF LIMIT EXCEEDED (report mode): " + msg)
        return False


class _Report:
    def __init__(self, results_dir):
        self.results_dir = Path(results_dir) if results_dir else None
        self.rows = []
        self.notes = []
        if self.results_dir:
            self.results_dir.mkdir(parents=True, exist_ok=True)

    def add(self, name, res):
        self.rows.append((name, res.describe()))
        if self.results_dir:
            safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
            (self.results_dir / f"{safe}.json").write_text(
                json.dumps(res.data, indent=1, default=str))


@pytest.fixture(scope="session")
def _report(request):
    rep = _Report(request.config.getoption("--results-dir"))
    request.config._enye_report = rep
    return rep


@pytest.fixture(scope="session")
def perf(request, _report):
    return _Perf(request.config.getoption("--perf-mode"), _report)


@pytest.fixture(scope="session")
def record(_report):
    return _report.add


@pytest.fixture(scope="session")
def stress_seconds(request):
    return request.config.getoption("--stress-seconds")


@pytest.fixture(scope="session")
def long_minutes(request):
    return request.config.getoption("--long-minutes")


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    rep = getattr(config, "_enye_report", None)
    if rep is None or not (rep.rows or rep.notes):
        return
    tr = terminalreporter
    tr.section("Enye measurements")
    for name, text in rep.rows:
        tr.write_line(f"[{name}]")
        for line in text.splitlines():
            if "wchan" in line or line.startswith("    "):
                continue      # stack details are in the JSON / failure output
            tr.write_line("  " + line)
    for note in rep.notes:
        tr.write_line(note)
    if rep.results_dir:
        md = ["# Enye test measurements", "",
              f"Generated {time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
        for name, text in rep.rows:
            md += [f"## {name}", "", "```", text, "```", ""]
        md += [f"- {n}" for n in rep.notes]
        (rep.results_dir / "summary.md").write_text("\n".join(md) + "\n")
        tr.write_line(f"results written to {rep.results_dir}")
