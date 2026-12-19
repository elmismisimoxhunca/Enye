"""Reference implementation: Apostrophe's statistics counting, verbatim.

This is the body of ``count_worker`` from upstream Apostrophe
(apostrophe/stats_counter_worker.py at commit f7c518a), turned into a plain
function so the tests can compare Enye's counter against it.  The regular
expressions come from ``upstream_markup_regex.py``, an unmodified copy of
apostrophe/markup_regex.py at the same commit.  Do not "fix" anything here:
the point of this file is to be exactly what upstream does.
"""

import os
import sys

import regex as re

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from upstream_markup_regex import (BOLD, BOLD_ITALIC, BLOCK_QUOTE,  # noqa: E402
                                   CODE_BLOCK, FOOTNOTE, FOOTNOTE_ID,
                                   HEADER, HEADER_UNDER, HORIZONTAL_RULE,
                                   IMAGE, ITALIC_ASTERISK, ITALIC_UNDERSCORE,
                                   LINK, LINK_ALT, LIST, MATH, ORDERED_LIST,
                                   STRIKETHROUGH, TABLE)

CHARACTERS = re.compile(r"[^\s]|(?:[^\S\n](?!\s))")
WORDS = re.compile(r"[\u3040-\uffff]|(?:\w+\S?\w*)+", re.UNICODE)
SENTENCES = re.compile(r"[^\n][.。।෴۔።?՞;⸮؟？፧꘏⳺⳻⁇﹖⁈⁉‽!﹗！՜߹႟᥄\n]+")
PARAGRAPHS = re.compile(r"(?:[^\n]+\n?)+(?=\n{2,}|\Z)")

MARKUP_REGEXP_REPLACE = (
    BOLD_ITALIC, ITALIC_ASTERISK, ITALIC_UNDERSCORE, BOLD, STRIKETHROUGH,
    IMAGE, LINK, LINK_ALT, LIST, ORDERED_LIST, BLOCK_QUOTE, HEADER,
    HEADER_UNDER, CODE_BLOCK, TABLE, MATH, FOOTNOTE_ID, FOOTNOTE
)
MARKUP_REGEXP_REMOVE = (HORIZONTAL_RULE,)


def upstream_count(text):
    """Return (characters, words, sentences, paragraphs, (h, m, s))."""
    for regexp in MARKUP_REGEXP_REPLACE:
        text = re.sub(regexp, r"\g<text>", text)
    for regexp in MARKUP_REGEXP_REMOVE:
        text = re.sub(regexp, "", text)

    character_count = len(re.findall(CHARACTERS, text))
    word_count = len(re.findall(WORDS, text))
    sentence_count = len(re.findall(SENTENCES, text))
    paragraph_count = len(re.findall(PARAGRAPHS, text))

    read_m, read_s = divmod(word_count / 200 * 60, 60)
    read_h, read_m = divmod(read_m, 60)
    read_time = (int(read_h), int(read_m), int(read_s))

    return (character_count, word_count, sentence_count,
            paragraph_count, read_time)


# Upstream's count_worker, verbatim (apostrophe/stats_counter_worker.py).
def count_worker(child_conn):
    """Count statistics for text received over ``child_conn``.

    The result is in the format
    (characters, words, sentences, (hours, minutes, seconds))
    """

    while True:
        while True:
            try:
                text = child_conn.recv()
                if not child_conn.poll():
                    break
            except EOFError:
                child_conn.close()
                return

        for regexp in MARKUP_REGEXP_REPLACE:
            text = re.sub(regexp, r"\g<text>", text)
        for regexp in MARKUP_REGEXP_REMOVE:
            text = re.sub(regexp, "", text)

        character_count = len(re.findall(CHARACTERS, text))
        word_count = len(re.findall(WORDS, text))
        sentence_count = len(re.findall(SENTENCES, text))
        paragraph_count = len(re.findall(PARAGRAPHS, text))

        read_m, read_s = divmod(word_count / 200 * 60, 60)
        read_h, read_m = divmod(read_m, 60)
        read_time = (int(read_h), int(read_m), int(read_s))

        child_conn.send((character_count, word_count, sentence_count,
                         paragraph_count, read_time))
