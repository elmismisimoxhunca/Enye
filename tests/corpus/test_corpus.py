"""The synthetic corpus must be deterministic: baselines and perf limits
are only comparable if every machine opens byte-identical documents."""

from pathlib import Path

import pytest

from enye_harness import corpus as gen

CHECKSUMS = dict(line.split() for line in
                 (Path(__file__).parent / "CHECKSUMS").read_text().splitlines()
                 if line.strip())


@pytest.mark.parametrize("name", sorted(gen.DOCUMENTS))
def test_corpus_is_deterministic(name, tmp_path):
    p = gen.path_for(name, out=tmp_path)
    assert gen.sha256(p) == CHECKSUMS[name], (
        f"{name} changed. If the generator change is deliberate, bump "
        "generate.VERSION and update tests/corpus/CHECKSUMS")


@pytest.mark.parametrize("name", sorted(gen.DOCUMENTS))
def test_corpus_has_required_features(name, tmp_path):
    profile, size, _ = gen.DOCUMENTS[name]
    text = gen.path_for(name, out=tmp_path).read_text(encoding="utf-8")
    info = gen.describe(text)
    assert size <= info["bytes"] < size * 1.15
    assert any(c in text for c in "áéíóúñ")
    assert info["links"] > 10
    assert info["longest_line"] > 500          # ~1000-char paragraphs
    if profile in ("tables", "mixed"):
        assert info["table_rows"] > 50
    if profile == "mixed":
        assert info["code_fences"] >= 1
