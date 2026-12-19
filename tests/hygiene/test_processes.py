"""Process hygiene: no orphan processes or threads after the editor ends.

Three ways to end: a normal quit (the app.quit action), SIGTERM, SIGKILL;
each with and without the preview (WebKit) open. Every process the editor
spawned (markup/stats workers, WebKit processes, pandoc...) must be gone
within 10 s of the editor's own process ending, whatever the way it ended.
"""

import signal
import time

import pytest

from enye_harness import scenarios_hygiene

pytestmark = [pytest.mark.gui, pytest.mark.hygiene]

GRACE_S = 10


def _end_and_collect(editor, doc, how, preview):
    r = editor.start(scenarios_hygiene.warm, doc,
                     params={"preview": preview},
                     quit="normal" if how == "quit" else "stay")
    try:
        assert r.wait_result(180), "scenario did not finish:\n" + r.stderr()[-3000:]
        time.sleep(0.5)
        children_before = [s["comm"] for s in r.seen.values()]
        if how == "sigterm":
            r.send(signal.SIGTERM)
        elif how == "sigkill":
            r.send(signal.SIGKILL)
        rc = r.wait_exit(20)
        end = time.monotonic() + GRACE_S
        survivors = r.survivors()
        while survivors and time.monotonic() < end:
            time.sleep(0.2)
            survivors = r.survivors()
        res = r.finish()
        return rc, survivors, res, children_before
    finally:
        r.kill_all()


@pytest.mark.parametrize("preview", [False, True], ids=["editor", "preview"])
@pytest.mark.parametrize("how", ["quit", "sigterm", "sigkill"])
def test_no_orphans(how, preview, editor, corpus, record):
    rc, survivors, res, children = _end_and_collect(editor, corpus["mixed-35k"], how, preview)
    record(f"hygiene {how} {'preview' if preview else 'editor'}", res)
    detail = (f"children seen while running: {sorted(set(children))}\n"
              f"stderr tail:\n{res.stderr[-1500:]}")
    assert rc is not None, f"editor did not exit after {how}\n{detail}"
    if how == "quit":
        assert rc == 0, detail
        assert res.ok, res.describe()
        ex = res.data.get("exit", {})
        assert ex.get("non_daemon_threads") == [], (
            f"non-daemon threads alive at exit: {ex.get('non_daemon_threads')}")
    assert survivors == [], (f"orphans {GRACE_S}s after {how}: "
                             f"{[(s['pid'], s['comm'], s['cmd'][:80]) for s in survivors]}\n"
                             + detail)
