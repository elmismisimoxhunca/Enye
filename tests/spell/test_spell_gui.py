"""Spell checking in the real application, run through the shared harness
(tests/harness: private Xvfb, D-Bus and HOME/XDG directories, in-memory
settings). Scenarios: scenarios_spell.py.

    python3 -m pytest tests/spell                     # everything
    ENYE_SPELL_DOCS=es-1m,bad-1m python3 -m pytest tests/spell -k perf

Extra documents (never committed, e.g. private manuscripts) can be added
with ENYE_SPELL_EXTRA_DOCS=/path/a.md:/path/b.md (language: es).
"""

import os

import pytest

from gen_docs import write as write_docs

pytestmark = pytest.mark.gui

HERE = os.path.dirname(os.path.abspath(__file__))


def _scen(name):
    """'tests/spell/scenarios_spell.py:<name>' (loaded in the editor)."""
    return os.path.join(HERE, "scenarios_spell.py") + ":" + name


def run(editor, scenario, doc=None, timeout=600, **params):
    """Run a spell scenario; settle_s=0: the scenario's own "load" phase
    starts as soon as the document is shown, as the old driver did."""
    res = editor.run(_scen(scenario), doc, timeout=timeout, settle_s=0, params=params)
    assert res.ok, res.describe() + "\n" + res.stderr[-3000:]
    return res.custom

ALL_DOCS = ["es-35k", "es-140k", "es-1m", "en-35k", "en-140k", "en-1m", "bad-1m"]
SELECTED = [d for d in os.environ.get("ENYE_SPELL_DOCS", ",".join(ALL_DOCS)).split(",") if d]
EXTRA = [p for p in os.environ.get("ENYE_SPELL_EXTRA_DOCS", "").split(":") if p]

# Spell checking's own main-thread time per keystroke (measured inside
# enye/spellcheck.py, so independent of the machine's rendering speed).
# Quiet machine: en-1m p95 3.0-3.3 ms, the slowest document; 5 ms leaves
# room for normal jitter. Numbers taken while the machine is busy (1-minute
# load average above ENYE_PERF_MAX_LOAD, default 3) are inconclusive: the
# test is xfailed instead of passing or failing on noise.
SPELL_KEYSTROKE_P95_MS = 5.0
SPELL_KEYSTROKE_MAX_MS = 20.0
SPELL_FRAME_MAX_MS = 20.0
MAX_LOAD = float(os.environ.get("ENYE_PERF_MAX_LOAD", "3"))


@pytest.fixture(scope="session")
def docs(tmp_path_factory):
    return write_docs(str(tmp_path_factory.mktemp("enye-spell-docs")))


def test_functional(editor, tmp_path):
    res = run(editor, "spell_functional", timeout=300, shots=str(tmp_path))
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


def _check_perf(res, load_before):
    assert res["impl"] == "enye" and res["loaded"]
    problems = []
    print("\nspell main-thread ms per keystroke (p95/max), spell frame max:")
    for name, phase in res["phases"].items():
        ks, fr = phase.get("keystroke_spell_ms", {}), phase.get("spell_frame_ms", {})
        print("  %-18s %s/%s  %s  stalls %s" % (name, ks.get("p95", "-"), ks.get("max", "-"),
                                              fr.get("max", "-"), phase["stalls_ms"]))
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
    if res["all_stalls_ms"]:
        problems.append("stalls during the run: %s" % res["all_stalls_ms"])
    load = max(load_before, os.getloadavg()[0])
    print("  load average %.1f" % load)
    if problems and load > MAX_LOAD:
        pytest.xfail("inconclusive: load average %.1f > %s (other work running)\n%s"
                     % (load, MAX_LOAD, "\n".join(problems)))
    assert not problems, "\n".join(problems)


@pytest.mark.perf
@pytest.mark.parametrize("doc", SELECTED)
def test_perf(doc, docs, editor):
    lang = "en_US" if doc.startswith("en") else "es"
    size = os.path.getsize(docs[doc])
    load = os.getloadavg()[0]
    res = run(editor, "spell_perf", docs[doc], timeout=900,
              lang=lang, min_chars=int(size * 0.9))
    _check_perf(res, load)


@pytest.mark.perf
@pytest.mark.parametrize("path", EXTRA)
def test_perf_extra(path, editor):
    # copied into the run directory by the harness: never opened in place
    load = os.getloadavg()[0]
    res = run(editor, "spell_perf", path, timeout=900,
              lang="es", min_chars=int(os.path.getsize(path) * 0.8))
    _check_perf(res, load)
