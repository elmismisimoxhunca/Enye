"""scripts/run-tests: which suites and paths a command line runs (no tests
are actually run here)."""

import importlib.machinery
import importlib.util
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_runner():
    loader = importlib.machinery.SourceFileLoader(
        "enye_run_tests", str(ROOT / "scripts" / "run-tests"))
    spec = importlib.util.spec_from_loader("enye_run_tests", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


runner = load_runner()


def plan(*args):
    """What main() would run: [(suite, [paths])], extra pytest args, engine."""
    calls = []
    orig_run, orig_find = runner.run_logged, runner.find_python
    runner.find_python = lambda: "python"

    def fake_run(cmd, outdir):
        calls.append(cmd)
        return 0
    runner.run_logged = fake_run
    try:
        runner.main(list(args) + ["--results", os.environ.get("TMPDIR", "/tmp") + "/enye-run-tests-selftest"])
    finally:
        runner.run_logged, runner.find_python = orig_run, orig_find
    return calls


def pytest_paths(cmd):
    i = cmd.index("pytest") + 1
    out = []
    while i < len(cmd) and not cmd[i].startswith("-"):
        out.append(cmd[i])
        i += 1
    return out


def results_dir(cmd):
    return next(a for a in cmd if a.startswith("--results-dir="))


def test_no_path_runs_every_suite_and_engine():
    calls = plan("quick")
    pytest_calls = [c for c in calls if "pytest" in c]
    assert len(pytest_calls) == len(runner.suites())
    assert any(c[0].endswith("run-engine-tests.sh") for c in calls)


def test_one_file_runs_only_that_file():
    target = str(ROOT / "tests" / "perf" / "test_keystroke.py")
    calls = plan("perf", "tests/perf/test_keystroke.py")
    assert len(calls) == 1, calls
    assert pytest_paths(calls[0]) == [target]
    assert results_dir(calls[0]).endswith("/perf")


def test_node_id_and_two_suites_group_per_suite():
    calls = plan("quick", "tests/open", "tests/watchdog/test_watchdog.py::TestOverhead",
                 "-k", "tests")
    assert [pytest_paths(c) for c in calls] == [
        [str(ROOT / "tests" / "open")],
        [str(ROOT / "tests" / "watchdog" / "test_watchdog.py") + "::TestOverhead"]]
    for c in calls:
        assert c[c.index("-k") + 1] == "tests"
        assert "not (perf or stress or long or hygiene)" in c   # tier markers kept


def test_absolute_and_top_level_paths():
    path = str(ROOT / "tests" / "test_run_tests.py")
    calls = plan(path)
    assert len(calls) == 1 and pytest_paths(calls[0]) == [path]
    assert results_dir(calls[0]).endswith("/top")


def test_option_values_are_not_paths():
    # "-m tests" must stay a marker expression even though tests/ exists.
    calls = plan("quick", "-m", "tests")
    assert len([c for c in calls if "pytest" in c]) == len(runner.suites())


def test_a_path_run_keeps_other_suites_results(tmp_path):
    other = tmp_path / "res" / "stress"
    other.mkdir(parents=True)
    (other / "summary.md").write_text("from another run")
    mine = tmp_path / "res" / "perf"
    mine.mkdir()
    (mine / "old.json").write_text("{}")
    calls = []
    orig_run, orig_find = runner.run_logged, runner.find_python
    runner.find_python = lambda: "python"
    runner.run_logged = lambda cmd, outdir: calls.append(cmd) or 0
    try:
        runner.main(["perf", "tests/perf/test_keystroke.py", "--results", str(tmp_path / "res")])
    finally:
        runner.run_logged, runner.find_python = orig_run, orig_find
    assert (other / "summary.md").read_text() == "from another run"
    assert not (mine / "old.json").exists()


def test_an_aborted_suite_keeps_its_log_and_says_why(tmp_path):
    """A suite process killed by SIGABRT: its output is kept, summary.md gets
    the signal and the end of stderr, and faulthandler is on."""
    import sys
    code = ("import sys, os, faulthandler; print('out line'); "
            "print('enabled', faulthandler.is_enabled(), file=sys.stderr); "
            "print('GLib-ERROR: boom', file=sys.stderr); sys.stderr.flush(); "
            "import resource, signal; "
            "resource.setrlimit(resource.RLIMIT_CORE, (0, 0)); "
            "os.kill(os.getpid(), signal.SIGABRT)")
    rc = runner.run_logged([sys.executable, "-c", code], tmp_path / "suite")
    assert rc == -6
    out = (tmp_path / "suite" / "output.log").read_text()
    assert "out line" in out and "GLib-ERROR: boom" in out
    md = (tmp_path / "suite" / "summary.md").read_text()
    assert "killed by SIGABRT (-6)" in md
    assert "GLib-ERROR: boom" in md and "enabled True" in md


def test_a_passing_suite_keeps_its_log(tmp_path):
    import sys
    rc = runner.run_logged([sys.executable, "-c", "print('fine')"], tmp_path / "s")
    assert rc == 0
    assert "fine" in (tmp_path / "s" / "output.log").read_text()
    assert not (tmp_path / "s" / "summary.md").exists()
