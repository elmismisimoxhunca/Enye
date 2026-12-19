"""The recovery area and its rotation (enye.recovery.RecoveryStore)."""
import json
import os

from enye.recovery import (RecoveryStore, default_recovery_root,
                           restore_decision, text_hash)


def test_default_root_follows_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert default_recovery_root() == str(tmp_path / "enye" / "recovery")
    monkeypatch.delenv("XDG_DATA_HOME")
    assert default_recovery_root() == os.path.expanduser(
        "~/.local/share/enye/recovery")


def test_doc_ids(tmp_path):
    a = RecoveryStore.doc_id_for_path("/home/x/Mi novela.md")
    b = RecoveryStore.doc_id_for_path("/home/y/Mi novela.md")
    assert a.startswith("Mi novela-") and a != b and len(a.split("-")[-1]) == 12
    link = tmp_path / "l.md"
    (tmp_path / "r.md").write_text("")
    link.symlink_to("r.md")
    assert (RecoveryStore.doc_id_for_path(str(link)) ==
            RecoveryStore.doc_id_for_path(str(tmp_path / "r.md")))
    u = RecoveryStore.new_untitled_id()
    assert u.startswith("untitled-") and len(u) == len("untitled-") + 12


def test_write_and_read_sidecar(tmp_path):
    store = RecoveryStore(str(tmp_path / "rec"))
    doc = store.doc_id_for_path("/x/novel.md")
    store.write(doc, "texto ñ\n", "/x/novel.md", wall=1000.5)
    assert (tmp_path / "rec" / (doc + ".md")).read_text() == "texto ñ\n"
    meta = json.loads((tmp_path / "rec" / (doc + ".json")).read_text())
    assert meta["original_path"] == "/x/novel.md"
    assert meta["saved_at"] == 1000.5
    assert meta["sha256"] == text_hash("texto ñ\n")
    entry = store.entry_for_path("/x/novel.md")
    assert entry.saved_at == 1000.5 and store.load_text(entry) == "texto ñ\n"
    assert oct(os.stat(store.root).st_mode & 0o777) == "0o700"


def test_rotation_keeps_20(tmp_path):
    store = RecoveryStore(str(tmp_path))
    for i in range(35):
        store.write_snapshot("doc", f"version {i}", wall=1_700_000_000 + i * 600)
    snaps = store.list_snapshots("doc")
    assert len(snaps) == 20
    texts = [open(p).read() for p in snaps]
    assert texts == [f"version {i}" for i in range(15, 35)]
    # other documents are not affected
    store.write_snapshot("other", "x", wall=1)
    assert len(store.list_snapshots("doc")) == 20
    assert len(store.list_snapshots("other")) == 1


def test_archive_moves_into_history(tmp_path):
    store = RecoveryStore(str(tmp_path))
    store.write("doc", "unsaved words", "/x/a.md", wall=5)
    dest = store.archive("doc", wall=6)
    assert open(dest).read() == "unsaved words"
    assert store.read("doc") is None
    assert store.list_snapshots("doc") == [dest]


def test_hold_survives_new_copies_and_save(tmp_path):
    store = RecoveryStore(str(tmp_path))
    doc = store.doc_id_for_path("/x/a.md")
    store.write(doc, "crash text", "/x/a.md", wall=5)
    store.hold(doc)
    store.write(doc, "new text", "/x/a.md", wall=6)
    store.discard(doc)                       # a save of the document
    entry = store.entry_for_path("/x/a.md")  # still offered
    assert store.load_text(entry) == "crash text"


def test_orphans(tmp_path):
    store = RecoveryStore(str(tmp_path / "rec"))
    existing = tmp_path / "exists.md"
    existing.write_text("")
    store.write("untitled-aaaaaaaaaaaa", "u", None)
    store.write(store.doc_id_for_path(str(existing)), "e", str(existing))
    store.write(store.doc_id_for_path("/gone/x.md"), "g", "/gone/x.md")
    found = {e.doc_id for e in store.orphans()}
    assert "untitled-aaaaaaaaaaaa" in found
    assert store.doc_id_for_path("/gone/x.md") in found
    assert store.doc_id_for_path(str(existing)) not in found


def test_torn_sidecar_still_readable(tmp_path):
    store = RecoveryStore(str(tmp_path))
    store.write("doc", "text", "/x/a.md", wall=5)
    (tmp_path / "doc.json").write_text("{not json")
    entry = store.read("doc")
    assert entry is not None and store.load_text(entry) == "text"


class E:
    def __init__(self, saved_at):
        self.saved_at = saved_at


def test_restore_decision():
    assert restore_decision(E(200), "new", "old", 100) == "prompt"
    assert restore_decision(E(200), "same", "same", 100) == "discard"
    assert restore_decision(E(100), "new", "old", 200) == "archive"
    assert restore_decision(E(100), "new", "old", None) == "prompt"


def test_hold_twice_is_harmless(tmp_path):
    store = RecoveryStore(str(tmp_path))
    store.write("doc", "crash text", "/x/a.md", wall=5)
    store.hold("doc")
    store.hold("doc")
    assert store.load_text(store.read("doc~held")) == "crash text"


def test_identical_snapshot_not_duplicated(tmp_path):
    store = RecoveryStore(str(tmp_path))
    store.write_snapshot("doc", "same", wall=1)
    store.write_snapshot("doc", "same", wall=2)
    store.write_snapshot("doc", "other", wall=3)
    assert [open(p).read() for p in store.list_snapshots("doc")] == ["same", "other"]
