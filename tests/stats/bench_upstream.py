#!/usr/bin/env python3
"""Measure upstream Apostrophe's statistics design in the same harness as
test_gtk.py, for comparison: per keystroke it reads the whole buffer and
sends it through a pipe to a worker process.

    xvfb-run -a python3 tests/stats/bench_upstream.py
"""

import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gtk_env  # noqa: E402,F401

import corpus  # noqa: E402
import test_gtk  # noqa: E402
from upstream_reference import upstream_count  # noqa: E402
from upstream_stats_counter import StatsCounter  # noqa: E402


class UpstreamHandler:
    """The counting half of upstream's StatsHandler, verbatim logic."""

    def __init__(self, stats_button, stats_button_short, text_view):
        self.timings = {}
        self.deliveries = []
        self.characters = self.words = self.sentences = 0
        self.paragraphs = 0
        self.read_time = (0, 0, 0)
        self.stats_counter = StatsCounter(self.update_stats)
        text_view.get_buffer().connect("changed", self.on_text_changed)

    def on_text_changed(self, buf):
        start = time.perf_counter()
        self.stats_counter.count(
            buf.get_text(
                buf.get_start_iter(),
                buf.get_end_iter(),
                False))
        self.timings.setdefault("keystroke", []).append(
            time.perf_counter() - start)

    def update_stats(self, stats):
        self.deliveries.append((time.monotonic(), stats))
        (self.characters, self.words, self.sentences, self.paragraphs,
         self.read_time) = stats

    def on_destroy(self):
        self.stats_counter.stop()


def main():
    docs = corpus.sized_documents()
    docs.update(corpus.extra_documents())
    for name, text in docs.items():
        editor = test_gtk.Editor(UpstreamHandler)
        try:
            editor.load(text)
            editor.handler.timings.clear()
            rnd = random.Random(len(text))
            lags = []
            for _ in range(3):
                test_gtk.type_text(editor, rnd, 25, 0.02)
                lags.append(test_gtk.measure_lag(editor, wait=8))
            mean, p50, p99, top = test_gtk.summary(
                editor.handler.timings["keystroke"])
            print("%-30s %8d chars  keystroke ms mean/p50/p99/max "
                  "%.3f/%.3f/%.3f/%.3f  exact after typing stops: "
                  "median %.0f ms, max %.0f ms"
                  % (name, len(text), mean, p50, p99, top,
                     sorted(lags)[1], max(lags)))
        finally:
            editor.close()
    assert upstream_count("") == (0, 0, 0, 0, (0, 0, 0))


if __name__ == "__main__":
    main()
