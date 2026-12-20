# Copyright (C) 2026, Manuel Genovés <manuel.genoves@gmail.com>
# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License version 3, as published
# by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful, but
# WITHOUT ANY WARRANTY; without even the implied warranties of
# MERCHANTABILITY, SATISFACTORY QUALITY, or FITNESS FOR A PARTICULAR
# PURPOSE.  See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program.  If not, see <http://www.gnu.org/licenses/>.
# END LICENSE

"""Document statistics: upstream's counting rules, computed incrementally.

The counting rules are Apostrophe's, unchanged: the text is stripped of
Markdown markup by a fixed sequence of regular-expression substitutions,
then characters, words, sentences and paragraphs are counted with four more
regular expressions.  ``count_text`` is that algorithm, verbatim.  Every
regular expression below is a frozen copy of upstream's (apostrophe commit
f7c518a), so that changes to the syntax-highlighting regexps in
markup_regex.py can never silently change the statistics, nor invalidate
the reasoning below.  tests/stats checks both facts.

``StatsEngine.count`` returns exactly what ``count_text`` returns, but only
recomputes the parts of the document that changed.  It works in three steps.

1. Local stages.  The first 13 substitutions (BOLD_ITALIC ... HEADER_UNDER)
   never look further than the neighbouring line.  The text is cut into
   chunks at line ends where the following line provably cannot interact
   with what precedes it (``_SOURCE_SPLIT``, see the comment there).  Each chunk
   goes through these stages on its own; results are cached by content.

2. Global stages.  CODE_BLOCK, TABLE, MATH, FOOTNOTE_ID, FOOTNOTE and
   HORIZONTAL_RULE can pair delimiters across the whole document, so they
   run on the whole intermediate text.  Each is skipped when a substring it
   needs is absent (an exact test), and MATH, by far the slowest regexp on
   documents with a few stray "$" (it rescans to the end of the document
   from each one), is computed by ``_math_sub``, an exact str.find based
   simulation of it.

3. Counting.  The final text is cut at lines (for characters, words and
   sentences) and at blank lines (for paragraphs) followed by a character
   that cannot extend a sentence match (``_LINE_SPLIT``,
   ``_PARAGRAPH_SPLIT``); counts of each piece are cached by content and
   summed.

Between counts of the same evolving text (a "slot": the document, the
selection), every level keeps its pieces and their results and only cuts
and computes again the middle between the common prefix and suffix of the
old and new text (``_Level``); the global stages skip work the same way
where they can (``_rule_sub`` only tries the regexp where a rule can
start).  A keystroke in a 1 MB document thus costs about 10-15 ms of
worker time, most of it in the global stages.

All of this is pure Python with no GTK: it runs on a worker thread
(see stats_counter.py), and tests/stats compares it with upstream's
function on a corpus and on randomized edits.
"""

import bisect

import regex as re


# --- Upstream's markup regexps, frozen (apostrophe/markup_regex.py) --------

BOLD_ITALIC = re.compile(
    r"""
    (?<!\\)         # Can't be preceded by \
    ((\*\*|__)([*_])|([*_])(\*\*|__))
    (?P<text>
        (?:         # either
            [^\s_*\\]   # a single character that is not whitespace, _, * or backslash
        |           # or
            [^\s*]      # Can't start with whitespace
            .*?
            [^\\]       # Can't end text with \
        )
    )
    (?:\5\4|\3\2)
    """,
    flags=re.VERBOSE)

ITALIC_ASTERISK = re.compile(
    r"""
    (?<![\\*])      # Can't start with \ or an extra *
    \*              # Start with *
    (?P<text>       # Text content group
        (?:         # either
            [^\s*\\]    # a single character that is not whitespace, _ or backslash
        |           # or
            [^\s*]      # Can't start text with whitespace or *
            .*?
            [^\\*]      # Can't end text with * or \
        )
    )
    \*              # End with *
    (?!\*)          # Can't end with extra *
    """,
    flags=re.VERBOSE
    )

ITALIC_UNDERSCORE = re.compile(
    r"""
    (?<![\\_\p{L}\p{N}])    # Can't be preceded by \, an extra _ or alphanumeric characters
    _                       # Start with _
    (?P<text>               # Text content group
        (?:                 # either
            [^\s_\\]            # a single character that is not whitespace, _ or backslash
        |                   # or
            [^\s_]              # Can't start text with whitespace or _
            .*?
            [^\\_]              # Can't end text with _ or \
        )
    )
    _                       # End with _
    (?![\p{L}\p{N}_])       # Can't follow up with alphanumeric character or _
    """,
    flags=re.VERBOSE
    )

BOLD = re.compile(
    r"""
    (?<!\\)         # Can't be preceded by \
    (\*\*|__)       # Delimiter start (** or __)
    (?P<text>       # Text content group
        (?:         # either
            [^\s_*\\]   # a single character that is not whitespace, _, * or backslash
        |           # or
            [^\s*]      # Can't start with whitespace
            .*?
            [^\\]       # Can't end text with \
        )
    )
    \1              # Delimiter (matches opening)
    """,
    flags=re.VERBOSE
    )

STRIKETHROUGH = re.compile(
    r"""
    (?<!\\)         # Can't be preceded by \
    ~~
    (?P<text>
        (?:         # either
            [^\s_*\\]   # a single character that is not whitespace, _, * or backslash
        |           # or
            [^\s*]      # Can't start with whitespace
            .*?
            [^\s\\]     # Can't end text with \ or whitespace
        )
    )
    ~~
    """,
    flags=re.VERBOSE)

IMAGE = re.compile(
    r"""
    !\[(?P<text>.*?)\]
    \(
        (?P<url>.+?)
        (?:[ ]\"(?P<title>.+)\")?
    \)
    """,
    flags=re.VERBOSE)

LINK = re.compile(
    r"""
    \[(?P<text>.*?)\]           # [link text]
    \(                          # opening parenthesis
        (?P<url>.+?)            # URL
        (?:[ ]\"(?P<title>.+)\")? # optional title
    \)
    """,
    flags=re.VERBOSE)

LINK_ALT = re.compile(
    r"""
    <(?P<text>(?P<url>((https?|ftp):[^'">\s]+)))>
    """,
    flags=re.VERBOSE)

LIST = re.compile(
    r"""
    (?:^|\n)                          # assert start of line or newline
    (?P<content>
        (?P<indent>(?:\t|[ ]{2})*)    # tab or 4 spaces, any number of times
        (?P<symbol>(?:[\-*+]))        # the bullet can be - * or +
        [ ](?!\[[xX ]\])              # don't match checklist ([ ]/ [x] / [X])
        (?:\t|[ ]{2})*                # tab or 4 spaces, any number of times
        (?P<text>
            .+
        )?                            # we don't match multiline text, but it's ok
    )
    """,
    flags=re.VERBOSE)

ORDERED_LIST = re.compile(
    r"""
    (?:^|\n)                          # assert start of line or newline
    (?P<content>
        (?P<indent>(?>\t|[ ]{2})*)    # tab or 4 spaces, any number of times
        (?P<prefix>
            (?:
                (?P<number>\d+)       # either a digit, any number of times
            |
                [a-z]+                # or a letter, any number of times
            )
            (?P<delimiter>[.)])       # . or ) as delimiter
        )
        [ \t]+                        # at least a tab or space after the delimiter
        (?P<text>
            .+
        )?
    )
    """,
    flags=re.VERBOSE)

BLOCK_QUOTE = re.compile(
    r"""
    ^[ ]{0,3}(?:>[ ]?)+(?P<text>.+)
    """,
    flags=re.VERBOSE|re.MULTILINE)

HEADER = re.compile(
    r"""
    ^                       # start of line
    (?P<level>\#{1,6})[ ]   # between 1 and 6 "#" followed by a space
    (?P<text>[^\n]+)        # any text until a newline
    """,
    flags=re.VERBOSE|re.MULTILINE)

HEADER_UNDER = re.compile(
    r"""
    ^                       # start of line
    (?P<text>.+)[ \t]*      # match any text (not including trailing whitespace)
    \n
    [=-]+[ \t]*             # any number of = or -, followed by optional trailing whitespace
    (?:\n)                # end with newline
    """,
    flags=re.VERBOSE|re.MULTILINE)

CODE_BLOCK = re.compile(
    r"""
    ^[ ]{0,3}
    (?P<block>
        ([`~]{3})           # ``` or ~~~
        (?P<text>.+?)       # any text
        (?<![ ])[ ]{0,3}    # no more than three spaces before the closing 
        \2                  # ``` or ~~~ (same as before)
    )
    (?:\s+?$|$)             # end with newline or spaces + newline
    """,
    flags=re.VERBOSE|re.DOTALL|re.MULTILINE)

TABLE = re.compile(
    r"^[\-+]{5,}\n(?P<text>.+?)\n[\-+]{5,}\n", re.S)

MATH = re.compile(
    r"""
    ([$]{1,2})              # $ or $$
    (?P<text>
        [^`\\ ]{1,2}        # if we have one/two chars, they can't be `,\ or space
        |
        [^` ].+?[^`\\ ])    # otherwise, the string can't start with `,space, or end with '',\ or space
    \1                      # $ or $$ (same as before)
    """,
    flags=re.VERBOSE|re.DOTALL|re.MULTILINE)

FOOTNOTE_ID = re.compile(
    r"""
    (?P<text>[^\s]+)        # any text without spaces
    \[\^(?P<id>[^\s]+)\]    # [^id_without_spaces]
    """,
    flags=re.VERBOSE)

FOOTNOTE = re.compile(
    r"""
    [ ]{0,3}                        # trailing spaces
    \[\^(?P<id>[^\s]+)\]:           # [^id_without_spaces]
    [ ]{0,7}                        # trailing space
    (?P<text>
        (?:
            [^\n]+                  # either text without newlines
        |
            \n+(?=(?:\t|[ ]{4}))    # or a newline followed by a tab/ 4 spaces
        )+                          # any number of times
    )
    (?:\n+|$)                       # an extra newline or end of document
    """,
    flags=re.VERBOSE|re.MULTILINE)

HORIZONTAL_RULE = re.compile(
    r"""
    (?:^|\n{2,})[ ]{0,3}             # Maximum 3 spaces at the beginning of the line.
    (?P<symbols>
        (-[ ]{0,2}){3,} | # 3 or more hyphens, with 2 spaces maximum between each hyphen.
        (_[ ]{0,2}){3,} | # Idem, but with underscores.
        (\*[ ]{0,2}){3,}  # Idem, but with asterisks.
    )
    [ \t]*                # Optional trailing spaces or tabs.
    (?:\n{2,}|$)          # either two or more newlines, or end of document 
    """,
    flags=re.VERBOSE)

# --- Upstream's counting regexps, frozen (apostrophe/stats_counter_worker.py)

# Regexp that matches any character,
# except for newlines and subsequent spaces.
CHARACTERS = re.compile('[^\\s]|(?:[^\\S\\n](?!\\s))')

# Regexp that matches Asian letters, general symbols and hieroglyphs,
# as well as sequences of word characters optionally containing non-word
# characters in-between.
WORDS = re.compile('[\\u3040-\\uffff]|(?:\\w+\\S?\\w*)+', re.UNICODE)

# Regexp that matches sentence-ending punctuation characters, ie.
# full stop, question mark, exclamation mark, paragraph, and variants.
# (Written with escapes: some of these characters, like U+037E GREEK
# QUESTION MARK, are silently normalized by editors to other characters.)
SENTENCES = re.compile('[^\\n][.\u3002\u0964\u0df4\u06d4\u1362?\u055e\u037e\u2e2e\u061f\uff1f\u1367\ua60f\u2cfa\u2cfb\u2047\ufe56\u2048\u2049\u203d!\ufe57\uff01\u055c\u07f9\u109f\u1944\\n]+')

# Regexp that matches paragraphs, ie.
# anything separated by at least 2 newlines.
PARAGRAPHS = re.compile('(?:[^\\n]+\\n?)+(?=\\n{2,}|\\Z)')

# List of regexp whose matches should be replaced by their "text" group.
# Order is important.
MARKUP_REGEXP_REPLACE = (
    BOLD_ITALIC, ITALIC_ASTERISK, ITALIC_UNDERSCORE, BOLD, STRIKETHROUGH,
    IMAGE, LINK, LINK_ALT, LIST, ORDERED_LIST, BLOCK_QUOTE, HEADER,
    HEADER_UNDER, CODE_BLOCK, TABLE, MATH, FOOTNOTE_ID, FOOTNOTE
)

# List of regexp whose matches should be removed. Order is important.
MARKUP_REGEXP_REMOVE = (HORIZONTAL_RULE,)


def read_time(word_count):
    """Reading time (hours, minutes, seconds) at 200 words per minute."""
    read_m, read_s = divmod(word_count / 200 * 60, 60)
    read_h, read_m = divmod(read_m, 60)
    return (int(read_h), int(read_m), int(read_s))


def count_text(text):
    """Upstream's algorithm, unchanged.

    Returns (characters, words, sentences, paragraphs, (h, m, s)).
    Kept as the reference and for tests; StatsEngine is the fast path."""

    for regexp in MARKUP_REGEXP_REPLACE:
        text = re.sub(regexp, r"\g<text>", text)
    for regexp in MARKUP_REGEXP_REMOVE:
        text = re.sub(regexp, "", text)

    character_count = len(re.findall(CHARACTERS, text))
    word_count = len(re.findall(WORDS, text))
    sentence_count = len(re.findall(SENTENCES, text))
    paragraph_count = len(re.findall(PARAGRAPHS, text))

    return (character_count, word_count, sentence_count,
            paragraph_count, read_time(word_count))


# --- Step 1: local stages ----------------------------------------------------

_LOCAL_STAGES = MARKUP_REGEXP_REPLACE[:13]
assert _LOCAL_STAGES[-1] is HEADER_UNDER

# Source chunk boundaries come in two kinds.  Below, A is the text before
# the boundary, B the text after it, L1 the last line of A and L2 the first
# line of B.
#
# (S) After any newline, when L2 starts with a "strict" safe character:
#     anything except whitespace, digits, "=", ">", "#", list or emphasis
#     characters (- * + _ ~ ! [ <) and ASCII lowercase.  ASCII lowercase is
#     allowed when its run of letters is followed, on the same line, by a
#     character other than "." or ")" (which make "etc. foo" an ordered list
#     item) or an emphasis character.  The run must not reach the end of the
#     line: LIST can join the next line to it ("abc" + "\n- . x" gives
#     "abc. x"), and that would be an ordered list item again.
#
# (D) After a blank line, between its two last newlines (so A ends with
#     "\n" and B is "\n" + L2), when L2 starts with a safe character
#     (the strict set plus ">" and "#"), or with a "- ", "* ", "+ " or
#     "12. " list marker followed by a strict safe character.
#
# Why running stages 1-13 on A and B separately equals running them on A + B:
#
# * Stages 1-8 (emphasis, strikethrough, images, links) never match a
#   newline and look at most one character around a match: they are
#   line-local.  They delete characters only inside a match, and every
#   match starts with one of * _ ~ ! [ <, which no safe line starts with,
#   so later stages see L2 (and the text after its list marker) start
#   with the same character.
# * LIST and ORDERED_LIST match "\n" + a list line, consuming that
#   newline.  (S): L2 is not a list line, so no newline at the boundary
#   is consumed, and B alone does not match the "^" alternative either.
#   (D): only B's newline can be consumed (A's newlines are followed by
#   "\n"), and B alone consumes it the same way ("^" fails on B's leading
#   newline).  A's last line is then followed directly by the rest of L2,
#   which starts with a strict safe character: it is not an ordered list
#   item, a setext underline, nor a quote or a header that would become
#   one ("- # ===" gives "# ===", then "==="), so no later local stage
#   can join it to L1.
# * BLOCK_QUOTE and HEADER are single-line and consume no newline.  In (S)
#   their output is not a setext underline either, which is why (S)
#   excludes ">" and "#": "> ===" would become "===".
# * HEADER_UNDER ("Title\n===\n") spans two adjacent lines.  L2 is never an
#   underline, so L1 is never its title.  When L1 is an underline the
#   newline it consumes ends L1, and it is in A in both kinds of boundary.
# Nothing else in stages 1-13 reads across a line end.
_SOURCE_SPLIT = re.compile(r"""
    \n
    (?:
        (?=                                         # (D)
            \n
            (?:
                [-*+][ ]                            # a list item...
            |
                [0-9]++[.)][ \t]++
            )
            (?:[^\s\d\-*+_~!\[<=a-z>\#]|[a-z]++(?=[^.)*_~!\[<\n]))
        |
            \n                                      # ...or not
            (?:[^\s\d\-*+_~!\[<=a-z]|[a-z]++(?=[^.)*_~!\[<\n]))
        )
    |
        (?=                                         # (S)
            [^\s\d\-*+_~!\[<=a-z>\#]|[a-z]++(?=[^.)*_~!\[<\n])
        )
    )
    """, re.VERBOSE)

# --- Step 3: counting ------------------------------------------------------

# Characters, words and sentences are summed over pieces cut after a
# newline followed by a character outside the SENTENCES ending class (which
# contains "\n" itself): words and characters never span a newline, and a
# sentence match (one character, then a run of class characters) stops at
# that character in A + B just as at the end of A.
# Paragraphs span lines, so they are summed over coarser pieces cut after a
# run of two or more newlines followed by such a character: a paragraph
# followed by "\n\n" is matched the same way whatever comes next.
_SENTENCE_END_CLASS = SENTENCES.pattern[SENTENCES.pattern.index("][") + 1:
                                        SENTENCES.pattern.rindex("]+") + 1]
_LINE_SPLIT = re.compile(r"\n(?=[^" + _SENTENCE_END_CLASS[1:] + ")")
_PARAGRAPH_SPLIT = re.compile(r"\n{2,}+(?=[^" + _SENTENCE_END_CLASS[1:] + ")")

# Not every boundary is used: only those where a hash of the following text
# has its low bits clear (Python's string hash: stable within a process,
# which is all a cache needs).  Pieces then hold several lines or paragraphs
# (fewer regexp calls), and stay content-defined: an edit only changes the
# pieces around it, never the way the rest of the document is cut.
_LINE_MASK = 3
_PARAGRAPH_MASK = 3
_HASH_WINDOW = 16


def _scan(splitter, mask, text, pos=0):
    """Matches of splitter in text from pos: (start, end, used) triples,
    where used tells whether the content hash selects the boundary."""
    out = []
    for match in splitter.finditer(text, pos):
        end = match.end()
        out.append((match.start(), end,
                    not (mask and hash(text[end:end + _HASH_WINDOW]) & mask)))
    return out


def _pieces(text, matches):
    """Cut text at the ends of the used matches."""
    pieces = []
    start = 0
    for _, pos, used in matches:
        if used and pos > start:
            pieces.append(text[start:pos])
            start = pos
    pieces.append(text[start:])
    return pieces


def _split(text, splitter, mask):
    """Cut text at the end of the splitter matches that are selected by
    the content hash."""
    return _pieces(text, _scan(splitter, mask, text))


_AFFIX_BLOCK = 4096


def _common_affixes(old, new):
    """Lengths of the common prefix and suffix of old and new, which don't
    overlap in either string."""
    limit = min(len(old), len(new))
    prefix = 0
    while (prefix + _AFFIX_BLOCK <= limit
           and old[prefix:prefix + _AFFIX_BLOCK]
           == new[prefix:prefix + _AFFIX_BLOCK]):
        prefix += _AFFIX_BLOCK
    while prefix < limit and old[prefix] == new[prefix]:
        prefix += 1
    limit -= prefix
    old_end = len(old)
    new_end = len(new)
    suffix = 0
    while (suffix + _AFFIX_BLOCK <= limit
           and old[old_end - suffix - _AFFIX_BLOCK:old_end - suffix]
           == new[new_end - suffix - _AFFIX_BLOCK:new_end - suffix]):
        suffix += _AFFIX_BLOCK
    while (suffix < limit
           and old[old_end - suffix - 1] == new[new_end - suffix - 1]):
        suffix += 1
    return prefix, suffix


class _Level:
    """One way of cutting a text into pieces, with a result per piece,
    updated incrementally from one text to the next.

    Pieces are stored as lengths, not positions, so the pieces after an
    edit need no update.  Given the common prefix and suffix of the old
    and new text, pieces at the start and at the end are reused when the
    boundaries around them provably fall in the same places (see
    ``_reusable_front`` and ``_reusable_back``); only the middle is cut
    again and its pieces computed (or found in the content cache)."""

    def __init__(self, splitter, mask, line_lookahead, paragraph_runs,
                 compute, cache):
        self.splitter = splitter
        self.mask = mask
        # _SOURCE_SPLIT's lookahead reads the line after the boundary.
        self.line_lookahead = line_lookahead
        # _PARAGRAPH_SPLIT matches whole runs of newlines.
        self.paragraph_runs = paragraph_runs
        self.compute = compute
        self.cache = cache
        self.text = None
        self.lengths = []
        self.results = []

    def _result(self, piece, checkpoint):
        result = self.cache.get(piece)
        if result is None:
            checkpoint()
            result = self.compute(piece)
            self.cache.put(piece, result)
        return result

    def _cut(self, text, start, end):
        """Pieces between start and end, both boundaries.  Returns None if
        no match ends exactly at end (when end is not the end of text)."""
        pieces = []
        piece_start = start
        reached = end == len(text)
        for match in self.splitter.finditer(text, start):
            pos = match.end()
            if pos >= end and end < len(text):
                reached = pos == end
                break
            if self.mask and hash(text[pos:pos + _HASH_WINDOW]) & self.mask:
                continue
            if pos > piece_start:
                pieces.append(text[piece_start:pos])
                piece_start = pos
        if not reached:
            return None
        pieces.append(text[piece_start:end])
        return pieces

    def _reusable_front(self, old, prefix):
        """How many leading pieces, and their total length, can be kept:
        those whose end boundary is decided by text inside the prefix (the
        boundary's match, its hash window and, for the source, the line
        after it; matches inside the piece read no further)."""
        lengths = self.lengths
        count = 0
        pos = 0
        last = len(lengths) - 1    # the last piece ends at the text's end
        while count < last:
            boundary = pos + lengths[count]
            if boundary + _HASH_WINDOW > prefix:
                break
            if self.line_lookahead:
                # The line after the boundary, which may start with the
                # newline at the boundary (rule D), up to its newline.
                line_end = old.find("\n", boundary + 1, prefix)
                if line_end < 0:
                    break
            pos = boundary
            count += 1
        return count, pos

    def _reusable_back(self, old, suffix, first):
        """Index of the first trailing piece that can be kept, and its
        start in the old text: pieces whose start boundary comes from a
        match that starts inside the suffix, after a character of the
        suffix.  Such a match is found and selected identically in both
        texts: no splitter looks behind a match, and the scan reaches it
        afresh (matches are newlines only; a paragraph match is a whole
        run of them, so it starts after a character that isn't one)."""
        lengths = self.lengths
        index = len(lengths)
        pos = len(old)
        limit = len(old) - suffix + 1
        while index - 1 > first:
            start = pos - lengths[index - 1]
            match_start = start - 1
            if self.paragraph_runs:
                while match_start > 0 and old[match_start - 1] == "\n":
                    match_start -= 1
            if match_start < limit:
                break
            index -= 1
            pos = start
        return index, pos

    def update(self, text, checkpoint, affixes=None):
        """Bring pieces and results up to date with text.  Returns the
        (start, end) indexes of the replaced results and the replaced
        results, for callers keeping totals; None after a full rebuild."""
        old = self.text
        if old is not None and (old is text or old == text):
            return (0, 0, [])
        if old is not None and self.lengths:
            if affixes is not None and affixes[0] is old:
                prefix, suffix = affixes[1:]
            else:
                prefix, suffix = _common_affixes(old, text)
            front, front_end = self._reusable_front(old, prefix)
            back, back_start = self._reusable_back(old, suffix, front)
            delta = len(text) - len(old)
            if back == len(self.lengths):
                end = len(text)
            else:
                end = back_start + delta
            pieces = self._cut(text, front_end, end)
            if pieces is not None:
                results = [self._result(piece, checkpoint)
                           for piece in pieces]
                replaced = self.results[front:back]
                self.lengths[front:back] = [len(piece) for piece in pieces]
                self.results[front:back] = results
                self.text = text
                return (front, front + len(results), replaced)
        pieces = _split(text, self.splitter, self.mask)
        self.results = [self._result(piece, checkpoint) for piece in pieces]
        self.lengths = [len(piece) for piece in pieces]
        self.text = text
        return None


# --- Step 2: global stages -------------------------------------------------

_MATH_NOT_FIRST = "` "      # MATH's [^` ]
_MATH_NOT_EDGE = "`\\ "     # MATH's [^`\\ ]


def _math_match(text, i):
    """Simulate MATH.match(text, i) for text[i] == "$".

    Returns (end, text_start, text_end) or None.  MATH is

        ([$]{1,2})                    greedy: try "$$" first, then "$"
        (?P<text> [^`\\ ]{1,2}        greedy: two characters, then one
                | [^` ] .+? [^`\\ ])  lazy: the nearest valid closing
        \\1                            (DOTALL: "." matches anything)

    and the alternatives below are tried in exactly that order."""
    length = len(text)
    for width in (2, 1):
        delim = "$" * width
        if width == 2 and not text.startswith("$$", i):
            continue
        j = i + width
        # [^`\\ ]{1,2} then the closing delimiter.
        if (j + 1 < length and text[j] not in _MATH_NOT_EDGE
                and text[j + 1] not in _MATH_NOT_EDGE
                and text.startswith(delim, j + 2)):
            return (j + 2 + width, j, j + 2)
        if (j < length and text[j] not in _MATH_NOT_EDGE
                and text.startswith(delim, j + 1)):
            return (j + 1 + width, j, j + 1)
        # [^` ] .+? [^`\\ ] then the closing delimiter, at the nearest
        # closing position c >= j + 3 whose previous character is allowed.
        if j < length and text[j] not in _MATH_NOT_FIRST:
            close = text.find(delim, j + 3)
            while close >= 0:
                if text[close - 1] not in _MATH_NOT_EDGE:
                    return (close + width, j, close)
                close = text.find(delim, close + 1)
    return None


def _math_sub(text):
    """Exact equivalent of MATH.sub(r"\\g<text>", text)."""
    out = []
    copied = 0
    pos = 0
    find = text.find
    while True:
        i = find("$", pos)
        if i < 0:
            break
        match = _math_match(text, i)
        if match is None:
            pos = i + 1
            continue
        end, text_start, text_end = match
        out.append(text[copied:i])
        out.append(text[text_start:text_end])
        copied = pos = end
    if not out:
        return text
    out.append(text[copied:])
    return "".join(out)


# Necessary conditions for a CODE_BLOCK match: its multiline "^" is the
# start of the text or follows a newline, then up to 3 spaces and a fence.
_CODE_BLOCK_AT_START = re.compile(r"[ ]{0,3}[`~]{3}")
_CODE_BLOCK_AFTER_NEWLINE = re.compile(r"\n[ ]{0,3}[`~]{3}")
# Same for HORIZONTAL_RULE: "^" (start of text) or the last two newlines of
# a run, then up to 3 spaces and the first three symbols of the rule.
_RULE_SYMBOLS = r"(?:-[ ]{0,2}-[ ]{0,2}-|_[ ]{0,2}_[ ]{0,2}_|\*[ ]{0,2}\*[ ]{0,2}\*)"
_RULE_AT_START = re.compile(r"[ ]{0,3}" + _RULE_SYMBOLS)
_RULE_AFTER_BLANK = re.compile(r"\n\n[ ]{0,3}" + _RULE_SYMBOLS)


def _code_block_match(text, i):
    r"""Simulate CODE_BLOCK.match(text, i) at a line start i.

    CODE_BLOCK (DOTALL, MULTILINE) is

        ^[ ]{0,3} ([`~]{3})         a fence F, after up to 3 spaces
        (?P<text>.+?)               lazy: the nearest valid closing
        (?<![ ])[ ]{0,3} \2         F again, after up to 3 spaces that
                                    are not preceded by another space
        (?:\s+?$|$)                 then the end of a line

    Returns (end, text_start, text_end) or None."""
    length = len(text)
    j = i
    while j < length and j - i < 3 and text[j] == " ":
        j += 1
    # Fewer spaces would leave a space where the fence must start.
    fence = text[j:j + 3]
    if len(fence) != 3 or fence.strip("`~"):
        return None
    text_start = j + 3
    close = text.find(fence, text_start + 1)
    while close >= 0:
        # (?<![ ])[ ]{0,3}: the text ends where the run of spaces before
        # the closing fence starts; that run is at most 3 long and the
        # text is not empty.
        k = close
        while k > 0 and text[k - 1] == " ":
            k -= 1
        if close - k <= 3 and k >= text_start + 1:
            end = close + 3
            # \s+?$: the shortest run of whitespace ending at a line end.
            e = end
            while e < length and _is_re_space(text[e]):
                e += 1
                if e == length or text[e] == "\n":
                    return (e, text_start, k)
            # $
            if end == length or text[end] == "\n":
                return (end, text_start, k)
        close = text.find(fence, close + 1)
    return None


def _code_block_sub(text):
    """Exact equivalent of CODE_BLOCK.sub(r"\\g<text>", text)."""
    out = []
    copied = 0
    pos = 0
    if _CODE_BLOCK_AT_START.match(text):
        candidates = [0]
    else:
        candidates = []
    search = _CODE_BLOCK_AFTER_NEWLINE.search
    while True:
        if candidates:
            i = candidates.pop()
        else:
            found = search(text, max(pos - 1, 0))
            if found is None:
                break
            i = found.start() + 1
        if i < pos:
            continue
        match = _code_block_match(text, i)
        if match is None:
            pos = i + 1
            continue
        end, text_start, text_end = match
        out.append(text[copied:i])
        out.append(text[text_start:text_end])
        copied = pos = end
    if not out:
        return text
    out.append(text[copied:])
    return "".join(out)


def _footnote_id_sub(text):
    """Exact equivalent of FOOTNOTE_ID.sub(r"\\g<text>", text).

    Every part of a FOOTNOTE_ID match excludes whitespace and it has no
    lookaround, so matches never cross a newline and each line can be
    substituted on its own: only lines containing "[^" can change."""
    out = []
    copied = 0
    pos = text.find("[^")
    while pos >= 0:
        line_start = text.rfind("\n", 0, pos) + 1
        line_end = text.find("\n", pos)
        if line_end < 0:
            line_end = len(text)
        out.append(text[copied:line_start])
        out.append(FOOTNOTE_ID.sub(r"\g<text>", text[line_start:line_end]))
        copied = line_end
        pos = text.find("[^", line_end)
    if not out:
        return text
    out.append(text[copied:])
    return "".join(out)


_RE_SPACE = re.compile(r"\s")


def _is_re_space(char):
    """Whether the regex module's \\s matches char."""
    return _RE_SPACE.match(char) is not None


def _rule_sub(text):
    """Exact equivalent of HORIZONTAL_RULE.sub("", text), trying the regexp
    only where a match can start.

    A match starts at 0 (its non-MULTILINE "^") or at a run of two or more
    newlines followed by up to 3 spaces and three rule symbols, which is
    what _RULE_AFTER_BLANK finds (at the last two newlines of the run).
    The regexp scan would try every newline of the run; the greedy \\n{2,}
    makes all those attempts succeed or fail together, so trying the first
    one is enough.  A previous match ends at the end of a newline run
    (greedy) or of the text, so it either leaves a run alone or eats all of
    it."""
    out = []
    copied = 0
    pos = 0
    match = HORIZONTAL_RULE.match(text, 0)
    if match:
        out.append("")
        copied = pos = match.end()
    for candidate in _RULE_AFTER_BLANK.finditer(text, pos):
        start = candidate.start()
        while start > pos and text[start - 1] == "\n":
            start -= 1
        if start < pos:
            continue
        match = HORIZONTAL_RULE.match(text, start)
        if match is None:
            continue
        out.append(text[copied:start])
        copied = pos = match.end()
    if not out:
        return text
    out.append(text[copied:])
    return "".join(out)


def _global_stages(text, checkpoint):
    """Stages 14-18 and the horizontal rule removal, on the whole text.

    Each stage is skipped when the text lacks something every match of
    its regexp must contain: the result is the same, only faster."""
    if (_CODE_BLOCK_AT_START.match(text)
            or _CODE_BLOCK_AFTER_NEWLINE.search(text)):
        text = _code_block_sub(text)
        checkpoint()
    # TABLE starts with a non-MULTILINE "^": it can only match at 0.
    if TABLE.match(text):
        text = TABLE.sub(r"\g<text>", text)
    if "$" in text:
        text = _math_sub(text)
        checkpoint()
    if "[^" in text:
        text = _footnote_id_sub(text)
        checkpoint()
    if "[^" in text:
        text = FOOTNOTE.sub(r"\g<text>", text)
        checkpoint()
    text = _rule_sub(text)
    checkpoint()
    return text


# --- The engine --------------------------------------------------------------

def _no_checkpoint():
    pass


class _Cache:
    """Results by content, kept for the last two counts.

    Two generations, so that the document and the selection (or two
    alternating texts) can share one engine without evicting each other."""

    def __init__(self):
        self.current = {}
        self.previous = {}
        self.older = {}

    def get(self, key):
        value = self.current.get(key)
        if value is None:
            value = self.previous.get(key)
            if value is None:
                value = self.older.get(key)
            if value is not None:
                self.current[key] = value
        return value

    def put(self, key, value):
        self.current[key] = value

    def next_generation(self):
        self.older = self.previous
        self.previous = self.current
        self.current = {}


def _local_stages(chunk):
    for regexp in _LOCAL_STAGES:
        chunk = regexp.sub(r"\g<text>", chunk)
    return chunk


def _line_counts(piece):
    return (len(CHARACTERS.findall(piece)), len(WORDS.findall(piece)),
            len(SENTENCES.findall(piece)))


def _paragraph_count(piece):
    return len(PARAGRAPHS.findall(piece))


class _Slot:
    """The incremental state for one evolving text (document, selection)."""

    def __init__(self, engine):
        self.source = _Level(_SOURCE_SPLIT, _LINE_MASK, True, False,
                             _local_stages, engine._stages)
        self.lines = _Level(_LINE_SPLIT, _LINE_MASK, False, False,
                            _line_counts, engine._counts)
        self.paragraphs = _Level(_PARAGRAPH_SPLIT, _PARAGRAPH_MASK, False,
                                 True, _paragraph_count, engine._paragraphs)
        self.final = None
        self.totals = None
        self.paragraph_total = None


class StatsEngine:
    """Counts like ``count_text``, caching work between calls.

    ``checkpoint`` is called between pieces of work; it may raise to
    abandon a count.  Not thread-safe: use it from one thread."""

    def __init__(self, checkpoint=None):
        self._checkpoint = checkpoint or _no_checkpoint
        self.clear()

    def clear(self):
        self._stages = _Cache()
        self._counts = _Cache()
        self._paragraphs = _Cache()
        self._slots = {}

    def count(self, text, slot="document"):
        """Statistics of text.  Texts counted in the same slot are
        processed incrementally, so use one slot per evolving text (the
        document, the selection)."""
        checkpoint = self._checkpoint
        state = self._slots.get(slot)
        if state is None:
            state = self._slots[slot] = _Slot(self)
        try:
            return self._count(text, state, checkpoint)
        except BaseException:
            # Half-updated state must not be reused.
            del self._slots[slot]
            raise

    def _count(self, text, state, checkpoint):
        for cache in (self._stages, self._counts, self._paragraphs):
            cache.next_generation()

        state.source.update(text, checkpoint)
        checkpoint()
        final = _global_stages("".join(state.source.results), checkpoint)
        checkpoint()

        affixes = None
        if state.final is not None and state.final != final:
            affixes = (state.final,) + _common_affixes(state.final, final)
        state.final = final

        change = state.lines.update(final, checkpoint, affixes)
        if change is None or state.totals is None:
            results = state.lines.results
            state.totals = [sum(r[0] for r in results),
                            sum(r[1] for r in results),
                            sum(r[2] for r in results)]
        else:
            start, end, replaced = change
            totals = state.totals
            for counts in replaced:
                totals[0] -= counts[0]
                totals[1] -= counts[1]
                totals[2] -= counts[2]
            for counts in state.lines.results[start:end]:
                totals[0] += counts[0]
                totals[1] += counts[1]
                totals[2] += counts[2]

        checkpoint()
        change = state.paragraphs.update(final, checkpoint, affixes)
        if change is None or state.paragraph_total is None:
            state.paragraph_total = sum(state.paragraphs.results)
        else:
            start, end, replaced = change
            state.paragraph_total += (sum(state.paragraphs.results[start:end])
                                      - sum(replaced))

        characters, words, sentences = state.totals
        return (characters, words, sentences, state.paragraph_total,
                read_time(words))
