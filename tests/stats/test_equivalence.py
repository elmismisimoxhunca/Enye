#!/usr/bin/env python3
"""Enye's statistics must equal upstream Apostrophe's, exactly.

Runs without GTK: python3 tests/stats/test_equivalence.py
Set ENYE_STATS_FUZZ_SECONDS to fuzz for longer (default: a short run) and
ENYE_STATS_FUZZ_SEED to fuzz with other random texts.
"""

import os
import random
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, HERE)

import regex as re  # noqa: E402

import corpus  # noqa: E402
import upstream_markup_regex  # noqa: E402
import upstream_reference  # noqa: E402
from enye import stats_counter_worker as worker  # noqa: E402
from upstream_reference import upstream_count  # noqa: E402

FUZZ_SECONDS = float(os.environ.get("ENYE_STATS_FUZZ_SECONDS", "15"))
SEED = int(os.environ.get("ENYE_STATS_FUZZ_SEED", "0"))

# Pieces of Markdown chosen to exercise every regexp and every boundary rule.
TOKENS = [
    "\n", "\n", "\n\n", "\n\n\n", " ", "  ", "   ", "\t", "- ", "* ", "+ ",
    "1. ", "2) ", "a. ", "etc. ", "# ", "## ", "> ", ">", "---", "***", "___",
    "===", "- - -", "```", "~~~", "`", "``", "$", "$$", "[^1]", "[^1]: ",
    "    ", "[x](y)", "![i](u)", "<http://a.b>", "**", "*", "_", "__", "~~",
    "\\", "|", "-----", "+---+", "Hola", "mundo", "El", "é", "ñ", "¿",
    "word", "x", "y.", "!", "?", "。", "日本", "\U0001f600",
    ";", "…", "Ab", "ab", "z)", "[", "]", "(", ")", "<", ">",
    "[ ]", "[x]", " ", "\r",
]


# Line starts, where the chunk boundary rules matter most.
LINE_STARTS = [
    "", "", "", "- ", "* ", "+ ", "1. ", "12) ", "a. ", "b) ", "etc. ",
    "# ", "## ", "> ", "> > ", "   ", "    ", "\t", "===", "---", "- - -",
    "***", "___", "```", "~~~", "$", "$$", "[^1]: ", "|", "-----", "- [ ] ",
    "- # ", "- > ", "1. # ", "- ===", "abc", "abc.", "Abc", "\u00bfQu\u00e9",
    "**", "_", "~~", "![", "[", "<", "\u65e5", "\U0001f600 ", "- abc",
    "1. abc", "x)", "-", "abcdefghijklmnopqrstuvwxyz", "- abcdefghijklmnopqrst",
]


def random_text(rnd, length):
    if rnd.random() < 0.5:
        return "".join(rnd.choice(TOKENS) for _ in range(length))
    lines = []
    for _ in range(max(1, length // 4)):
        lines.append(rnd.choice(LINE_STARTS) + "".join(
            rnd.choice(TOKENS[4:]).replace("\n", "")
            for _ in range(rnd.randint(0, 3))))
        lines.append(rnd.choice(("\n", "\n", "\n\n", "\n\n", "\n\n\n")))
    return "".join(lines)


class FrozenRegexpTest(unittest.TestCase):
    """The engine's regexps are upstream's, character for character."""

    def test_markup_regexps(self):
        names = ["BOLD_ITALIC", "ITALIC_ASTERISK", "ITALIC_UNDERSCORE",
                 "BOLD", "STRIKETHROUGH", "IMAGE", "LINK", "LINK_ALT",
                 "LIST", "ORDERED_LIST", "BLOCK_QUOTE", "HEADER",
                 "HEADER_UNDER", "CODE_BLOCK", "TABLE", "MATH",
                 "FOOTNOTE_ID", "FOOTNOTE", "HORIZONTAL_RULE"]
        for name in names:
            mine = getattr(worker, name)
            theirs = getattr(upstream_markup_regex, name)
            self.assertEqual(mine.pattern, theirs.pattern, name)
            self.assertEqual(mine.flags, theirs.flags, name)

    def test_counting_regexps(self):
        for name in ["CHARACTERS", "WORDS", "SENTENCES", "PARAGRAPHS"]:
            mine = getattr(worker, name)
            theirs = getattr(upstream_reference, name)
            self.assertEqual(mine.pattern, theirs.pattern, name)
            self.assertEqual(mine.flags, theirs.flags, name)

    def test_stage_order(self):
        self.assertEqual(
            [r.pattern for r in worker.MARKUP_REGEXP_REPLACE],
            [r.pattern for r in upstream_reference.MARKUP_REGEXP_REPLACE])
        self.assertEqual(
            [r.pattern for r in worker.MARKUP_REGEXP_REMOVE],
            [r.pattern for r in upstream_reference.MARKUP_REGEXP_REMOVE])


class MathSimulationTest(unittest.TestCase):
    """_math_sub is an exact replacement for the MATH substitution."""

    def test_exhaustive_short(self):
        alphabet = "$`\\ a\n"
        mismatches = 0
        count = 0
        texts = [""]
        for _ in range(7):
            texts = [t + c for t in texts for c in alphabet]
            for text in texts:
                count += 1
                if (worker._math_sub(text)
                        != re.sub(upstream_markup_regex.MATH, r"\g<text>",
                                  text)):
                    mismatches += 1
        self.assertGreater(count, 300000)
        self.assertEqual(mismatches, 0)

    def test_random(self):
        rnd = random.Random(669)
        alphabet = "$$$`\\ ab\n"
        deadline = time.monotonic() + FUZZ_SECONDS / 3
        count = 0
        while time.monotonic() < deadline:
            text = "".join(rnd.choice(alphabet)
                           for _ in range(rnd.randint(0, 60)))
            expected = re.sub(upstream_markup_regex.MATH, r"\g<text>", text)
            self.assertEqual(worker._math_sub(text), expected, repr(text))
            count += 1
        self.assertGreater(count, 1000)


class EquivalenceTest(unittest.TestCase):

    def assert_same(self, engine, text, label):
        expected = upstream_count(text)
        self.assertEqual(engine.count(text), expected, label)
        self.assertEqual(worker.count_text(text), expected, label)

    def test_corpus(self):
        engine = worker.StatsEngine()
        docs = corpus.corpus()
        for name, text in docs.items():
            self.assert_same(engine, text, name)
            # and from a cold engine
            self.assert_same(worker.StatsEngine(), text, name)
        print("\n  corpus: %d documents, %d characters, 0 mismatches"
              % (len(docs), sum(map(len, docs.values()))), file=sys.stderr)

    def _edit_documents(self, docs, rnd, edits_per_doc):
        total = 0
        for name, text in docs.items():
            engine = worker.StatsEngine()
            self.assert_same(engine, text, name)
            for i in range(edits_per_doc):
                position = rnd.randint(0, len(text))
                end = min(len(text), position + rnd.choice((0, 0, 1, 3, 40)))
                insert = random_text(rnd, rnd.choice((0, 1, 1, 2, 5)))
                text = text[:position] + insert + text[end:]
                self.assert_same(engine, text, "%s edit %d" % (name, i))
                total += 1
        return total

    def test_corpus_with_random_edits(self):
        rnd = random.Random(2026)
        docs = {name: text for name, text in corpus.corpus().items()
                if 200 < len(text) < 50000}
        total = self._edit_documents(docs, rnd, 25)
        print("\n  random edits on corpus documents: %d, 0 mismatches"
              % total, file=sys.stderr)

    def _fuzz(self, seconds, seed):
        rnd = random.Random(seed)
        engine = worker.StatsEngine()
        deadline = time.monotonic() + seconds
        docs = edits = 0
        while time.monotonic() < deadline:
            text = random_text(rnd, rnd.randint(0, 80))
            self.assert_same(engine, text, repr(text))
            docs += 1
            for _ in range(5):
                position = rnd.randint(0, len(text))
                end = min(len(text), position + rnd.randint(0, 6))
                text = (text[:position] + random_text(rnd, rnd.randint(0, 3))
                        + text[end:])
                self.assert_same(engine, text, repr(text))
                edits += 1
        return docs, edits

    def test_fuzz_every_boundary(self):
        """With grouping disabled every allowed boundary is a cut, which
        tests the boundary rules as hard as possible."""
        saved = worker._LINE_MASK, worker._PARAGRAPH_MASK
        worker._LINE_MASK = worker._PARAGRAPH_MASK = 0
        try:
            docs, edits = self._fuzz(FUZZ_SECONDS / 2, SEED + 1)
        finally:
            worker._LINE_MASK, worker._PARAGRAPH_MASK = saved
        print("\n  fuzz (all boundaries): %d documents + %d edits, "
              "0 mismatches" % (docs, edits), file=sys.stderr)

    def test_fuzz_default_grouping(self):
        docs, edits = self._fuzz(FUZZ_SECONDS / 4, SEED + 2)
        print("\n  fuzz (default grouping): %d documents + %d edits, "
              "0 mismatches" % (docs, edits), file=sys.stderr)

    def test_incremental_cuts_equal_full_cuts(self):
        """The pieces kept between counts are exactly those a full cut of
        the new text gives, for every level, after every edit."""
        rnd = random.Random(SEED + 7)
        saved = worker._LINE_MASK, worker._PARAGRAPH_MASK
        deadline = time.monotonic() + FUZZ_SECONDS / 4
        checked = 0
        try:
            while time.monotonic() < deadline:
                mask = rnd.choice((0, 1, 3))
                worker._LINE_MASK = worker._PARAGRAPH_MASK = mask
                engine = worker.StatsEngine()
                text = random_text(rnd, rnd.randint(20, 200))
                for _ in range(10):
                    engine.count(text)
                    state = engine._slots["document"]
                    for level, cut in (
                            (state.source, text),
                            (state.lines, state.final),
                            (state.paragraphs, state.final)):
                        expected = worker._split(cut, level.splitter,
                                                 level.mask)
                        self.assertEqual(level.lengths,
                                         [len(p) for p in expected])
                        self.assertEqual(level.results,
                                         [level.compute(p) for p in expected])
                    checked += 1
                    position = rnd.randint(0, len(text))
                    end = min(len(text), position + rnd.randint(0, 8))
                    text = (text[:position]
                            + random_text(rnd, rnd.randint(0, 3))
                            + text[end:])
        finally:
            worker._LINE_MASK, worker._PARAGRAPH_MASK = saved
        print("\n  incremental cuts: %d texts, all equal to full cuts"
              % checked, file=sys.stderr)

    def test_boundary_rules_are_needed(self):
        """Sanity check of the fuzzer: a wrong boundary rule is caught."""
        saved = (worker._SOURCE_SPLIT, worker._LINE_MASK,
                 worker._PARAGRAPH_MASK)
        worker._SOURCE_SPLIT = re.compile(r"\n")   # cut at every line
        worker._LINE_MASK = worker._PARAGRAPH_MASK = 0
        try:
            rnd = random.Random(3)
            engine = worker.StatsEngine()
            caught = False
            for _ in range(20000):
                text = random_text(rnd, rnd.randint(0, 80))
                if engine.count(text) != upstream_count(text):
                    caught = True
                    break
            self.assertTrue(caught)
        finally:
            (worker._SOURCE_SPLIT, worker._LINE_MASK,
             worker._PARAGRAPH_MASK) = saved


if __name__ == "__main__":
    unittest.main(verbosity=2)
