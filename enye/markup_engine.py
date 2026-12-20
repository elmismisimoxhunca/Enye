# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
#               2022-2026, Manuel Genovés (regular expressions in markup_regex)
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

"""Line-oriented Markdown styling engine (pure Python, no GTK).

Apostrophe ran ~15 regular expressions over the whole document on every
keystroke. Enye styles one *unit* at a time. A unit is a single line, or
two lines for a setext header ("Title" followed by "====="). Every inline
rule Apostrophe uses (bold, italic, code, links, ...) is confined to one
line, so the only information that crosses line boundaries is a small
*state*:

* whether we are inside a fenced code block (and which fence closes it),
  YAML front matter, a ``$$`` display-math block or a grid table;
* whether the previous line was blank (horizontal rules and grid tables
  must follow a blank line).

The style of a unit is a pure function of ``(state, line, next_line)``,
and the state after a unit is a pure function of the same inputs. That is
what makes incremental restyling exact: after an edit we restyle from the
unit before the edit and stop as soon as we reach an unchanged line whose
cached entry state equals the newly computed one.

Spans are ``(tag_key, start, end)`` with offsets relative to the start of
the line; ``end == EOL`` means "up to the start of the next line" (i.e.
including the line terminator), used for paragraph-level styles that must
also cover empty lines (code block background).
"""

import regex as re

from enye.markup_regex import (BLOCK_QUOTE, BOLD, BOLD_ITALIC, CODE, HEADER,
                               IMAGE, ITALIC_ASTERISK, ITALIC_UNDERSCORE,
                               LINK, LINK_ALT, MATH, STRIKETHROUGH)

EOL = -1

# Modes. A fenced code block is represented by a tuple ('F', char, length).
M_NORMAL = 0
M_FRONT = 1
M_MATH = 2
M_GRID = 3

# Entry state of the first line of the document.
START = (M_NORMAL, True)

# Tag keys. Margin/indent tags are ('margin', margin_level, indent_level).
T_ITALIC = 'italic'
T_BOLD = 'bold'
T_BOLD_ITALIC = 'bold_italic'
T_STRIKE = 'strikethrough'
T_CENTER = 'center'
T_WRAP_NONE = 'wrap_none'
T_GRAY = 'gray_text'
T_LINK = 'link_color_text'
T_CODE = 'code_text'
T_CODE_BLOCK = 'code_block'

MARGIN_QUOTE = ('margin', 2, -2)

# Line separators exactly as GTK/Pango define paragraphs.
LINE_SEPARATOR = re.compile('\r\n|[\r\n ]')

FENCE_OPEN = re.compile(r'^[ ]{0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$')
FENCE_CLOSE = re.compile(r'^[ ]{0,3}(?P<fence>`{3,}|~{3,})[ \t]*$')
HR_LINE = re.compile(
    r'^[ ]{0,3}(?P<symbols>(?:-[ ]{0,2}){3,}|(?:_[ ]{0,2}){3,}|(?:\*[ ]{0,2}){3,})[ \t]*$')
SETEXT_UNDERLINE = re.compile(r'^[=-]+[ \t]*$')
GRID_BORDER = re.compile(r'^[\-+]{5,}[ \t]*$')

# Inline rules, in Apostrophe's order. All of them are single-line
# (none uses DOTALL except MATH, which Enye confines to one line).
_INLINE_WHOLE = (
    (ITALIC_ASTERISK, T_ITALIC),
    (ITALIC_UNDERSCORE, T_ITALIC),
    (BOLD, T_BOLD),
    (BOLD_ITALIC, T_BOLD_ITALIC),
    (STRIKETHROUGH, T_STRIKE),
    (CODE, T_CODE),
    (MATH, T_CODE),
)
_INLINE_OUTSIDE_TEXT = (
    (LINK, T_LINK),
    (IMAGE, T_GRAY),
)

# Cheap pre-checks: skip a regex entirely when its trigger character is
# absent from the line. Purely an optimisation; results are identical.
_TRIGGERS = {
    ITALIC_ASTERISK: '*', ITALIC_UNDERSCORE: '_', BOLD: None,
    BOLD_ITALIC: None, STRIKETHROUGH: '~', CODE: '`', MATH: '$',
    LINK: '](', IMAGE: '![', LINK_ALT: '<',
}


def split_lines(text):
    """Split text into lines the way GTK does."""
    return LINE_SEPARATOR.split(text)


def count_line_breaks(text):
    return len(LINE_SEPARATOR.findall(text))


def is_blank(line):
    return not line.strip()


def _has_trigger(regex, line):
    trigger = _TRIGGERS.get(regex)
    if trigger is None:
        return '*' in line or '_' in line
    return trigger in line


def inline_spans(line):
    """Inline styles of one line (bold, italic, code, links, ...)."""
    spans = []
    if not line:
        return spans
    for regex, tag in _INLINE_WHOLE:
        if _has_trigger(regex, line):
            for m in regex.finditer(line):
                spans.append((tag, m.start(), m.end()))
    for regex, tag in _INLINE_OUTSIDE_TEXT:
        if _has_trigger(regex, line):
            for m in regex.finditer(line):
                spans.append((tag, m.start(), m.start('text')))
                spans.append((tag, m.end('text'), m.end()))
    if '<' in line:
        for m in LINK_ALT.finditer(line):
            spans.append((T_GRAY, m.start('text'), m.end('text')))
    return spans


def text_line_spans(line):
    """Styles of an ordinary text line: inline + headers + block quotes."""
    spans = inline_spans(line)
    if '>' in line:
        for m in BLOCK_QUOTE.finditer(line):
            spans.append((MARGIN_QUOTE, m.start(), m.end()))
    if line.startswith('#'):
        m = HEADER.match(line)
        if m:
            margin = -len(m.group('level')) - 1
            spans.append((('margin', margin, 0), m.start(), m.end()))
            spans.append((T_BOLD, m.start(), m.end()))
    return spans


def _opens_display_math(line):
    stripped = line.strip()
    return stripped.startswith('$$') and stripped.count('$$') == 1


def style_unit(state, lineno, line, next_line):
    """Style the unit starting at ``line``.

    :param state: entry state of the line
    :param lineno: index of the line in the document (only line 0 can open
        front matter)
    :param line: text of the line, without terminator
    :param next_line: text of the following line, or None at end of document
    :returns: ``(n_lines, spans_per_line, next_state)`` where ``n_lines`` is
        1 or 2 and ``spans_per_line`` has ``n_lines`` lists of spans.
    """
    mode, prev_blank = state

    if mode == M_NORMAL:
        if lineno == 0 and line.rstrip() == '---':
            return 1, ([],), (M_FRONT, False)
        if line.lstrip(' ').startswith(('```', '~~~')):
            m = FENCE_OPEN.match(line)
            if m and (m.group('fence')[0] == '~' or '`' not in m.group('info')):
                fence = m.group('fence')
                return (1, ([(T_CODE_BLOCK, 0, EOL)],),
                        (('F', fence[0], len(fence)), False))
        if is_blank(line):
            return 1, ([],), (M_NORMAL, True)
        if '$$' in line and _opens_display_math(line):
            return 1, ([(T_CODE, 0, len(line))],), (M_MATH, False)

        next_blank = next_line is None or is_blank(next_line)
        if prev_blank:
            if next_blank:
                m = HR_LINE.match(line)
                if m:
                    return (1, ([(T_CENTER, m.start('symbols'), m.end('symbols'))],),
                            (M_NORMAL, False))
            elif GRID_BORDER.match(line):
                spans = inline_spans(line)
                spans.append((T_WRAP_NONE, 0, len(line)))
                return 1, (spans,), (M_GRID, False)
        if (next_line is not None and SETEXT_UNDERLINE.match(next_line)):
            first = text_line_spans(line)
            first.append((T_BOLD, 0, len(line)))
            second = inline_spans(next_line)
            second.append((T_BOLD, 0, len(next_line)))
            return 2, (first, second), (M_NORMAL, False)
        return 1, (text_line_spans(line),), (M_NORMAL, False)

    if mode == M_GRID:
        if is_blank(line):
            return 1, ([],), (M_NORMAL, True)
        spans = inline_spans(line)
        spans.append((T_WRAP_NONE, 0, len(line)))
        return 1, (spans,), (M_GRID, False)

    if mode == M_FRONT:
        if line.rstrip() in ('---', '...'):
            return 1, ([],), (M_NORMAL, False)
        if is_blank(line):
            return 1, ([],), (M_NORMAL, True)
        return 1, ([],), (M_FRONT, False)

    if mode == M_MATH:
        if '$$' in line:
            return 1, ([(T_CODE, 0, len(line))],), (M_NORMAL, False)
        if is_blank(line):
            return 1, ([],), (M_NORMAL, True)
        return 1, ([(T_CODE, 0, len(line))],), (M_MATH, False)

    # Fenced code block: ('F', char, length)
    _, char, length = mode
    m = FENCE_CLOSE.match(line) if char in line else None
    if m and m.group('fence')[0] == char and len(m.group('fence')) >= length:
        return 1, ([(T_CODE_BLOCK, 0, EOL)],), (M_NORMAL, False)
    return 1, ([(T_CODE_BLOCK, 0, EOL)],), state


def style_document(text):
    """Style a whole document from scratch.

    Returns a list, one entry per line, of span lists (line-relative).
    Used by tests as the reference the incremental engine must match.
    """
    return style_lines(split_lines(text))


def style_lines(lines):
    """Like style_document, for an explicit list of lines."""
    result = []
    state = START
    i = 0
    n = len(lines)
    while i < n:
        nxt = lines[i + 1] if i + 1 < n else None
        k, spans, state = style_unit(state, i, lines[i], nxt)
        result.extend(spans)
        i += k
    return result
