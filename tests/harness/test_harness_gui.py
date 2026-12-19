"""The harness must detect what it claims to detect: stalls (with stacks),
hangs, scenario errors and hard timeouts, and must clean up after itself."""

import pytest

from enye_harness import scenarios_selftest as st

pytestmark = pytest.mark.gui


def test_smoke_open_type_quit(editor, corpus, record):
    res = editor.run(st.record_things, corpus["mixed-35k"], timeout=120)
    record("harness smoke", res)
    assert res.ok, res.describe()
    assert res.custom["tail"] == "abc"
    assert res.custom["after_undo_tail"] != "abc"
    assert res.data["doc"]["chars_loaded"] == res.data["doc"]["chars"]
    assert res.action("type")["count"] == 3
    assert res.returncode == 0
    assert res.survivors == []


def test_stall_is_detected_with_stack(editor, corpus):
    res = editor.run(st.block_main_loop, corpus["mixed-35k"], params={"seconds": 0.8})
    assert res.ok, res.describe()
    stalls = [s for s in res.stalls if s["phase"] == "scenario"]
    assert stalls, res.describe()
    assert 700 < stalls[0]["duration_ms"] < 3000
    assert "block_main_loop" in stalls[0]["samples"][0]["stack"]
    assert "main" in stalls[0]["wchan"]


def test_hang_is_detected_and_killed(editor, corpus):
    res = editor.run(st.block_main_loop, corpus["mixed-35k"],
                     params={"seconds": 30}, hang_s=3, timeout=60)
    assert res.hang and not res.ok
    assert res.returncode == 3
    assert any(s.get("hang") for s in res.stalls)
    assert "block_main_loop" in res.stderr          # faulthandler dump
    _assert_all_dead(res)


def _assert_all_dead(res):
    """Whatever the run left behind was killed by the runner."""
    from enye_harness import procfs
    for p in res.seen_processes:
        assert not procfs.alive(p["pid"], p["starttime"]), p


def test_scenario_error_is_reported(editor, corpus):
    res = editor.run(st.raise_error, corpus["mixed-35k"])
    assert not res.ok
    assert "boom from scenario" in res.error
    assert res.returncode == 0                       # still quit cleanly


def test_hard_timeout_kills_only_our_processes(editor, corpus):
    res = editor.run(st.wait_forever, corpus["mixed-35k"], timeout=15)
    assert res.timed_out and not res.ok
    assert "agent.py" in res.stderr                  # stack dump on timeout
    _assert_all_dead(res)


def test_events_park_and_kill(editor, corpus):
    import signal
    r = editor.start(st.emit_and_park, corpus["mixed-35k"])
    try:
        ev = r.read_until(lambda e: e.get("event") == "typed", timeout=120)
        assert ev["tail"] == "xyz" and ev["pid"] == r.pid
        r.send(signal.SIGKILL)
        assert r.wait_exit(10) == -signal.SIGKILL
    finally:
        r.kill_all()
    _assert_all_dead(r.finish())


def test_save_style_steps_scenario(editor, corpus):
    r = editor.start(st.steps, corpus["mixed-35k"], settle_s=0.3)
    try:
        assert r.read_until(lambda e: e.get("event") == "typed")["tail"] == "fin"
        r.read_until(lambda e: e.get("event") == "done")
        assert r.wait_exit(20) == 0
    finally:
        r.kill_all()


def test_env_override_and_settings(editor, corpus):
    res = editor.run(st.report_env_and_settings, corpus["mixed-35k"], settle_s=0.3,
                     params={"env_keys": ["PYTHONFAULTHANDLER", "ENYE_SELFTEST"],
                             "setting_keys": ["spellcheck", "autohide-headerbar"]},
                     env={"PYTHONFAULTHANDLER": None, "ENYE_SELFTEST": 7},
                     settings={"spellcheck": False, "autohide-headerbar": False})
    assert res.ok, res.describe()
    assert res.custom["env"] == {"PYTHONFAULTHANDLER": None, "ENYE_SELFTEST": "7"}
    assert res.custom["settings"] == {"spellcheck": False, "autohide-headerbar": False}
    # and the defaults, for contrast: without settings= both are True
    res = editor.run(st.report_env_and_settings, corpus["mixed-35k"], settle_s=0.3,
                     params={"setting_keys": ["spellcheck", "autohide-headerbar"]})
    assert res.custom["settings"] == {"spellcheck": True, "autohide-headerbar": True}


def test_startup_measurements(editor, corpus):
    """First frame, heartbeat split at it, blocked-in-kernel sampling until
    it, and the GPUs' runtime PM state at start / first frame / end."""
    res = editor.run(st.record_things, corpus["mixed-35k"], settle_s=0.3)
    assert res.ok, res.describe()
    ph = res.data["phases"]
    # (the window is found by polling, possibly after its first frame)
    assert 0 < ph["process_to_first_frame_ms"] < 60000
    assert 0 < ph["process_to_window_ms"] < 60000
    assert 0 < ph["first_frame_t_s"]
    before = res.data["heartbeat_before_first_frame"]
    after = res.data["heartbeat_after_first_frame"]
    assert before["beats"] == after["beats"] > 0      # same probe
    assert isinstance(ph["main_blocked_startup"], list)
    assert isinstance(ph["main_blocked_before_window"], list)
    for key in ("process_start", "first_frame", "end"):
        assert isinstance(res.data["gpus"][key], dict)
