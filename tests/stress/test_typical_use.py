"""Typical use over a long day must not accumulate memory, processes or
CPU: opening and closing documents, toggling the preview, idling.

  * closed windows end their preview's web process and its helpers
    (bwrap, xdg-dbus-proxy); upstream kept every closed window, and its
    web process (140 MB or more), until the application quit;
  * closed windows are freed, with their text view, buffer and preview
    (they were kept by signal handlers pointing back up the widget tree
    and by PyGObject's template callbacks: see enye/connections.py and
    enye/template_scope.py); memory grows < 0.3 MB per closed document;
  * toggling the preview 100 times reuses one web view: no growth;
  * an idle window paints nothing (upstream's hidden preview spinner
    repainted the window 60 times a second: ~6 % of a core).
"""

from pathlib import Path

import sys

import pytest

SCEN = str(Path(__file__).with_name("scenarios_typical.py"))
HELPERS = ("WebKitWebProces", "bwrap", "xdg-dbus-proxy")


@pytest.mark.gui
@pytest.mark.stress
def test_open_close_documents(editor, corpus, record):
    res = editor.run(SCEN + ":open_close_documents", corpus["prose-75k"],
                     params={"n": 20, "preview_every": 4}, timeout=600)
    record("open/close 20 documents", res)
    assert res.ok, res.describe()
    points = res.custom["points"]
    end = points[-1]
    for comm in HELPERS:
        assert end["children"].get(comm, 0) == 0, f"{comm} left behind: {points}"
    per_doc_mb = (end["rss_kb"] - points[1]["rss_kb"]) / 1024 / 15
    assert per_doc_mb < 4, f"{per_doc_mb:.1f} MB per closed document: {points}"
    assert end["threads"] <= points[1]["threads"] + 2, f"threads accumulate: {points}"
    print("\n  " + res.gc_pause_summary(), file=sys.stderr)
    assert not res.gc_pause_problems(), res.gc_pause_problems()


@pytest.mark.gui
@pytest.mark.stress
def test_toggle_preview_100(editor, corpus, record):
    res = editor.run(SCEN + ":toggle_preview_many", corpus["prose-75k"],
                     params={"n": 100}, timeout=900)
    record("toggle preview 100 times", res)
    assert res.ok, res.describe()
    points = res.custom["points"]
    growth_mb = (points[-1]["rss_kb"] - points[1]["rss_kb"]) / 1024
    assert growth_mb < 20, f"main process grows {growth_mb:.0f} MB: {points}"
    assert all(p.get("web_views", 1) <= 1 for p in points), points
    assert points[-1]["children"].get("WebKitWebProces", 0) <= 1, points
    assert points[-1]["threads"] <= points[1]["threads"] + 2, points


@pytest.mark.gui
@pytest.mark.stress
@pytest.mark.parametrize("preview_once", [False, True], ids=["fresh", "after-preview"])
def test_idle_paints_nothing(editor, corpus, record, preview_once):
    res = editor.run(SCEN + ":idle_frames", corpus["prose-75k"],
                     params={"seconds": 60, "preview_once": preview_once}, timeout=300)
    record(f"idle 60 s ({'after preview' if preview_once else 'fresh'})", res)
    assert res.ok, res.describe()
    assert res.custom["frames"] <= 5, f"{res.custom['frames']} frames painted while idle"
    # The harness heartbeat (100 Hz) and Enye's stall recorder (20 Hz)
    # cost about 1.2 % of the main thread; once the preview was shown,
    # WebKit's IPC with its (hidden) web process adds 1.5-2 %. The
    # repainting spinner cost 6 %.
    assert res.custom["main_cpu_pct"] < 5, res.custom


def _slope_mb_per_doc(rss_kb):
    xs = list(range(len(rss_kb)))
    mx, my = sum(xs) / len(xs), sum(rss_kb) / len(rss_kb)
    return (sum((x - mx) * (y - my) for x, y in zip(xs, rss_kb))
            / sum((x - mx) ** 2 for x in xs) / 1024)


@pytest.mark.gui
@pytest.mark.stress
@pytest.mark.parametrize("preview", [False, True], ids=["editor", "preview"])
def test_closed_windows_are_freed(editor, corpus, record, preview):
    """Every closed window is freed: no MainWindow, text view, buffer or
    preview survives, and memory stops growing after the first few
    documents (< 0.3 MB per document; it was ~2.5 MB when closed windows
    were kept by reference cycles)."""
    res = editor.run(SCEN + ":close_frees", corpus["prose-75k"],
                     params={"n": 20, "preview": preview}, timeout=900)
    record(f"close 20 documents ({'preview' if preview else 'editor'})", res)
    assert res.ok, res.describe()
    c = res.custom
    assert c["windows_alive"] == 0, c
    assert not any(c["survivors"].values()), c["survivors"]
    slope = _slope_mb_per_doc(c["rss_kb"][5:])
    assert slope < 0.3, f"{slope:.2f} MB per document after warm-up: {c['rss_kb']}"
