"""Spell checking in the real application (Xvfb, private D-Bus and XDG
directories, in-memory settings; see tests/watchdog/harness.py).

    python3 -m pytest tests/spell                     # everything
    ENYE_SPELL_DOCS=es-1m,bad-1m python3 -m pytest tests/spell -k perf

Extra documents (never committed, e.g. private manuscripts) can be added
with ENYE_SPELL_EXTRA_DOCS=/path/a.md:/path/b.md (language: es).
"""

import os
import shutil
import tempfile

import pytest

import harness

pytestmark = [pytest.mark.gui,
              pytest.mark.skipif(shutil.which("xvfb-run") is None
                                 or shutil.which("dbus-run-session") is None,
                                 reason="needs xvfb-run and dbus-run-session")]

ALL_DOCS = ["es-35k", "es-140k", "es-1m", "en-35k", "en-140k", "en-1m", "bad-1m"]
SELECTED = [d for d in os.environ.get("ENYE_SPELL_DOCS", ",".join(ALL_DOCS)).split(",") if d]
EXTRA = [p for p in os.environ.get("ENYE_SPELL_EXTRA_DOCS", "").split(":") if p]

# Spell checking's own main-thread time per keystroke (measured inside
# enye/spellcheck.py, so independent of the machine's rendering speed).
SPELL_KEYSTROKE_P95_MS = 4.0
SPELL_KEYSTROKE_MAX_MS = 20.0
SPELL_FRAME_MAX_MS = 20.0


@pytest.fixture(scope="session")
def docs():
    path = os.path.join(tempfile.gettempdir(), "enye-spell-docs")
    return harness.write_docs(path)


def test_functional(tmp_path):
    res = harness.run("spell_functional", params={"shots": str(tmp_path)}, timeout=300)
    assert not res.get("error"), res.get("error")
    c = res["checks"]
    # Results match the dictionary: misspellings marked, correct Spanish
    # (accents, ñ, ü, ¿?) and code / links / URLs not.
    assert c["idle_es"]
    assert c["marked_es"] == ["errorr", "malescrito", "palabraa", "zzxqw"]
    assert c["strokes_es"] > 0 and c["shot_es"]
    # Context menu: target, suggestions, correct.
    assert c["target"][3] == "errorr"
    assert "error" in c["corrections_errorr"]
    assert c["add_enabled"] and c["extra_menu_items"] == 2
    assert c["after_correct"]
    assert c["marked_after_correct"] == ["malescrito", "palabraa", "zzxqw"]
    assert c["target_correct_word"] is None and not c["add_enabled_correct_word"]
    # Add to dictionary (persisted in the private XDG config dir) and ignore.
    assert c["marked_after_add"] == ["malescrito", "zzxqw"]
    assert any(p.endswith("/es.dic") and "palabraa" in t
               for p, t in res["personal_dicts"].items())
    assert c["marked_after_ignore"] == ["malescrito"]
    # Language selection through the menu action.
    assert c["language_after_switch"] == "en_US"
    assert "ñandú" in c["marked_en"] and "pingüino" in c["marked_en"]
    assert c["idle_en"] and c["idle_es2"]
    # The word being typed is not marked until typing pauses.
    assert c["typing_hidden"] and not c["typing_hidden_after_pause"]
    assert "frasqz" in c["typing_marked_after_pause"]
    # Toggle: nothing drawn while off, drawn again when on.
    assert c["strokes_while_off"] == 0 and not c["action_enabled_state_off"]
    assert c["strokes_back_on"] > 0
    # Focus mode hides spell checking without changing the setting.
    assert not c["focus_active"] and c["focus_setting"] and c["after_focus_active"]
    assert res["recorder_events_total"] == 0


def _check_perf(res):
    assert not res.get("error"), res.get("error")
    assert res["impl"] == "enye" and res["loaded"]
    problems = []
    for name, phase in res["phases"].items():
        if phase["stalls_ms"]:
            problems.append("%s: stalls %s" % (name, phase["stalls_ms"]))
        frame = phase.get("spell_frame_ms", {})
        if frame.get("n") and frame["max"] > SPELL_FRAME_MAX_MS:
            problems.append("%s: spell frame max %.1f ms" % (name, frame["max"]))
        ks = phase.get("keystroke_spell_ms", {})
        if ks.get("n"):
            if ks["p95"] > SPELL_KEYSTROKE_P95_MS:
                problems.append("%s: spell p95 %.1f ms per keystroke" % (name, ks["p95"]))
            if ks["max"] > SPELL_KEYSTROKE_MAX_MS:
                problems.append("%s: spell max %.1f ms per keystroke" % (name, ks["max"]))
    assert not problems, "\n".join(problems)
    assert not res["all_stalls_ms"]


@pytest.mark.perf
@pytest.mark.parametrize("doc", SELECTED)
def test_perf(doc, docs):
    lang = "en_US" if doc.startswith("en") else "es"
    size = os.path.getsize(docs[doc])
    res = harness.run("spell_perf", [docs[doc]], timeout=900,
                      params={"lang": lang, "min_chars": int(size * 0.9)})
    _check_perf(res)


@pytest.mark.perf
@pytest.mark.parametrize("path", EXTRA)
def test_perf_extra(path):
    res = harness.run("spell_perf", [path], timeout=900,
                      params={"lang": "es", "min_chars": int(os.path.getsize(path) * 0.8)})
    _check_perf(res)
