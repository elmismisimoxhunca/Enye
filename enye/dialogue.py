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

"""Spanish dialogue dashes (raya, U+2014), pure Python, no GTK.

Writers often type dialogue with a plain hyphen ("- Hola - dijo Juan -.")
and Markdown then turns those paragraphs into bullet lists. This module
rewrites dialogue paragraphs with rayas following the Ortografía de la
lengua española (RAE, 2010):

* the opening raya is attached to the speech: ``—Hola.``
* a narrator's aside (inciso) has a space before its opening raya and none
  after it, and no space before its closing raya:
  ``—Hola —dijo Juan—. ¿Vienes?``
* punctuation goes after the closing raya: ``—Ya voy —respondió—, espera.``
* an aside that ends the paragraph has no closing raya:
  ``—Hola —dijo Juan.``
* speech that continues without punctuation: ``—No sé —dijo— si podré.``
* when the aside is introduced by a verb of saying (dijo, preguntó, le
  respondió...), a period typed before it belongs after it
  (``-No. - dijo él.`` -> ``—No —dijo él.``) and the verb is lowercase
  (``-¿Vienes? - Preguntó.`` -> ``—¿Vienes? —preguntó.``). Asides not
  introduced by such a verb keep the writer's punctuation and case
  (``—No. —Tomás se levantó.`` is correct as it is).

Public API:

``convert_paragraph(text) -> (new_text, changes, ambiguities)``
    Convert one paragraph (one line). ``changes`` is a list of
    ``(start, end, replacement)`` in ``text`` coordinates; ``ambiguities`` is
    a list of reason codes (see ``REASONS``) when the paragraph may not be
    dialogue or the parse is uncertain.

``scan_document(text, skip_ranges=(), only=None) -> [Proposal]``
    Find every dialogue paragraph of a Markdown document, decide with the
    paragraph's neighbours whether it really is dialogue (rather than a
    Markdown list), and return the proposed changes with document offsets
    (characters), a confidence flag and context.

``live_edit(line, col) -> (start, end, replacement) | None``
    The as-you-type rule: what to change on ``line`` right after the
    character before column ``col`` was typed.

Nothing here is ever applied inside code (spans and blocks), math, YAML
front matter, tables, link URLs or HTML.
"""

import difflib
from dataclasses import dataclass, field

import regex as re

from enye import markup_engine as engine

RAYA = '—'
EN_DASH = '–'
HBAR = '―'

# Reason codes for ambiguities, with a short English description (the GUI
# translates its own labels).
REASONS = {
    'list': 'may be a Markdown list item',
    'lowercase': 'starts with a lowercase letter',
    'bullet': 'starts with a bullet character (•, ◦), probably pasted from a word processor',
    'no-context': 'no neighbouring dialogue to confirm it',
    'speech-continuation': 'a dash inside the speech may start a new utterance',
    'markup': 'contains Markdown markup (links, code, emphasis at the start)',
}

# ----------------------------------------------------------------------------
# Verbs of saying (verba dicendi). An aside that starts with one of these
# (optionally after a pronoun, a clitic or a name) is attributive: the
# speech's period moves after it and the verb is lowercase.

# Verbs that introduce an attributive aside wherever they appear.
_CORE_AR = """preguntar contestar exclamar gritar susurrar murmurar comentar
explicar replicar confesar afirmar asegurar protestar suplicar opinar reclamar
rogar balbucear tartamudear mascullar musitar bromear puntualizar insinuar
chillar vociferar bramar rezongar refunfuñar agregar espetar farfullar
increpar terciar retrucar acotar sentenciar ironizar cuchichear razonar
argumentar matizar""".split()
_CORE_ER_IR = """responder añadir insistir gruñir inquirir""".split()
_CORE_IRREGULAR = """
dijo dijeron dije decía decían decíamos dijimos
concluyó concluyeron concluí concluía arguyó arguyeron
""".split()
# Present tense is only safe for a few verbs ("cuenta", "llama", "pide" are
# also nouns or narrative verbs).
_CORE_PRESENT = """dice dicen pregunta preguntan responde responden contesta
contestan exclama exclaman grita gritan susurra susurran murmura murmuran
comenta comentan añade añaden insiste insisten explica explican replica
replican""".split()
# Verbs that are also ordinary narrative verbs ("Pidió un café", "Negó con
# la cabeza", "Advirtió la mancha"): attributive only when nothing but a
# name, a pronoun or punctuation follows them ("—pidió Juan", "—negó—.").
_LOOSE_AR = """contar saludar avisar informar indicar animar consolar
agradecer quejar lamentar insultar amenazar suspirar sollozar jadear negar
pensar aclarar ordenar anunciar declarar interrumpir continuar terminar
llamar apuntar señalar observar recordar cortar atajar zanjar bufar resoplar
tranquilizar canturrear""".split()
_LOOSE_ER_IR = """prometer ofrecer admitir interrumpir decidir""".split()
_LOOSE_IRREGULAR = """
repitió repitieron repetí repetía repetían corrigió corrigieron corregí
corregía sugirió sugirieron sugerí sugería advirtió advirtieron advertí
advertía pidió pidieron pedí pedía mintió mintieron mentí mentía intervino
intervinieron intervine intervenía propuso propusieron propuse proponía
rio rió rieron reí reía reían sonrió sonrio sonrieron sonreí sonreía
sonreían gimió gimieron gemí gemía asintió asintieron asentí asentía
""".split()


def _ar_forms(verb):
    stem = verb[:-2]
    first = stem + 'é'
    if stem.endswith('c'):
        first = stem[:-1] + 'qué'
    elif stem.endswith('g'):
        first = stem + 'ué'
    elif stem.endswith('z'):
        first = stem[:-1] + 'cé'
    return {stem + 'ó', stem + 'aron', first, stem + 'aba', stem + 'aban',
            stem + 'ábamos'}


def _er_ir_forms(verb):
    stem = verb[:-2]
    if stem.endswith('ñ'):
        pret, pl = stem + 'ó', stem + 'eron'
    else:
        pret, pl = stem + 'ió', stem + 'ieron'
    return {pret, pl, stem + 'í', stem + 'ía', stem + 'ían'}


def _forms(ar, er_ir, irregular):
    words = set(irregular)
    for verb in ar:
        words |= _ar_forms(verb)
    for verb in er_ir:
        words |= _er_ir_forms(verb)
    return words


DICENDI = frozenset(_forms(_CORE_AR, _CORE_ER_IR, _CORE_IRREGULAR) | set(_CORE_PRESENT))
DICENDI_LOOSE = frozenset(_forms(_LOOSE_AR, _LOOSE_ER_IR, _LOOSE_IRREGULAR) - DICENDI)
CLITICS = frozenset('le les se me te nos os lo la los las'.split())
PRONOUNS = frozenset('él ella ellos ellas yo tú usted ustedes nosotros nosotras '
                     'vosotros vosotras'.split())

# Capitalised words that are not names: "Y añadió" is a new sentence of the
# narrator, not "Juan añadió".
_NOT_NAMES = frozenset('''y e o u ni pero mas luego entonces después despues
mientras cuando así asi también tampoco aunque porque pues que como donde ya
solo sólo apenas finalmente al el un una unos unas esto eso aquello este esta
ese esa aquel aquella sin con por para en de a hasta tras ante bajo sobre
'''.split())

_WORD = re.compile(r'[^\W\d_]+')


def _attributive(aside):
    """(is_attributive, lowercase_first_word) for the text of an aside.

    Attributive: a verb of saying within the first three words, the words
    before it being a pronoun, clitics or a capitalised name ("dijo",
    "le respondió", "Ella dijo", "Julián le dijo"). A loose verb ("pidió",
    "negó") only counts when the aside ends right after it or a name or
    pronoun follows ("—pidió Juan", "—negó—.")."""
    words = []
    for m in _WORD.finditer(aside):
        # Only the leading run of words: "Ella, triste, dijo" is not matched.
        gap = aside[words[-1].end():m.start()] if words else aside[:m.start()]
        if gap.strip(' \t' if words else ' \t«"“\'‘¿¡('):
            break
        words.append(m)
        if len(words) == 4:
            break
    for i, m in enumerate(words[:3]):
        w = m.group()
        lw = w.lower()
        verb = lw in DICENDI
        if not verb and lw in DICENDI_LOOSE:
            after = aside[m.end():]
            nxt = words[i + 1].group() if i + 1 < len(words) else None
            stripped = after.lstrip(' \t')
            verb = (not stripped or stripped[0] in '.,;:?!…—–-'
                    or (nxt is not None and after[:len(after) - len(stripped)] != ''
                        and stripped.startswith(nxt)
                        and (nxt[0].isupper() or nxt.lower() in PRONOUNS)))
        if verb:
            before = [x.group() for x in words[:i]]
            ok = all(b.lower() in CLITICS or b.lower() in PRONOUNS or
                     (b[0].isupper() and j == 0 and b.lower() not in _NOT_NAMES)
                     for j, b in enumerate(before))
            if not ok:
                return False, False
            first = words[0].group().lower()
            return True, (first in DICENDI or first in DICENDI_LOOSE
                          or first in CLITICS or first in PRONOUNS)
        if not (lw in CLITICS or lw in PRONOUNS or
                (i == 0 and w[0].isupper() and lw not in _NOT_NAMES)):
            return False, False
    return False, False


def _lower_first_word(text):
    m = _WORD.search(text)
    if not m or not m.group()[0].isupper():
        return text
    s = m.start()
    return text[:s] + text[s].lower() + text[s + 1:]


# ----------------------------------------------------------------------------
# Inline regions where nothing is ever converted.

_INLINE_CODE = re.compile(r'(`+)(?!`).+?(?<!`)\1(?!`)')
_INLINE_MATH = re.compile(r'(?<![\\$])\$(?!\s)[^$\n]*?(?<![\s\\])\$(?!\d)|\$\$.+?\$\$')
_LINK_URL = re.compile(r'\]\([^)\n]*\)|\]\[[^\]]*\]')
_AUTOLINK = re.compile(r'<[a-zA-Z][a-zA-Z0-9+.-]*:[^>\s]*>|<[^@\s>]+@[^>\s]+>')
_BARE_URL = re.compile(r'(?:https?|ftp|file)://\S+|www\.\S+|\S+@\S+\.\S+')
_HTML = re.compile(r'<!--.*?(?:-->|$)|</?[a-zA-Z][^>]*>')
_REF_DEF = re.compile(r'^\s{0,3}\[[^\]]+\]:\s')


def line_skip_ranges(line):
    """Sorted (start, end) ranges of ``line`` that are code, math, URLs or
    HTML. Cheap when the line has none of their trigger characters."""
    ranges = []
    if '`' in line:
        ranges += [m.span() for m in _INLINE_CODE.finditer(line)]
    if '$' in line:
        ranges += [m.span() for m in _INLINE_MATH.finditer(line)]
    if '](' in line or '][' in line:
        ranges += [m.span() for m in _LINK_URL.finditer(line)]
    if '<' in line:
        ranges += [m.span() for m in _AUTOLINK.finditer(line)]
        ranges += [m.span() for m in _HTML.finditer(line)]
    if '://' in line or 'www.' in line or '@' in line:
        ranges += [m.span() for m in _BARE_URL.finditer(line)]
    ranges.sort()
    return ranges


def _in_ranges(pos, ranges):
    for s, e in ranges:
        if s <= pos < e:
            return True
        if s > pos:
            break
    return False


# ----------------------------------------------------------------------------
# Paragraph conversion

# The mark that opens a dialogue paragraph. A single hyphen or "--" (never
# "---": front matter, rules), an en dash, a raya or a horizontal bar; or a
# bullet pasted from a word processor (always reported as ambiguous).
_OPENER = re.compile(
    r'^(?P<indent>[ \t]*)(?P<mark>--(?!-)|-(?!-)|[–—―]|[•◦▪‣](?=[ \t]))'
    r'(?P<space>[ \t]*)(?P<rest>.*)$', re.S)

# What may follow the opening mark for the paragraph to be speech.
_SPEECH_START = re.compile(r'[^\W\d_]|[¿¡«"“\'‘(…]|\.\.\.|[*_](?=[^\W\d_¿¡«"“])')

# Dash tokens inside a paragraph.
_TOKEN = re.compile(r'--(?!-)|(?<!-)-(?!-)|[–—―]')

_QUOTE_OPEN = '«“‘'
_QUOTE_CLOSE = {'«': '»', '“': '”', '‘': '’'}

_PUNCT_AFTER = set('.,;:?!…)»”’"\'')
_MOVABLE = {'.', ','}


def _is_space(c):
    return c is not None and c in ' \t'


def _alnum(c):
    return c is not None and c.isalnum()


def _quote_ranges(text):
    """Ranges inside «...», “...”, ‘...’ (when closed on the same line) and
    straight double quotes (paired)."""
    ranges = []
    stack = []
    straight = None
    for i, c in enumerate(text):
        if c in _QUOTE_OPEN:
            stack.append((c, i))
        elif stack and c == _QUOTE_CLOSE[stack[-1][0]]:
            _, s = stack.pop()
            if not stack:
                ranges.append((s, i + 1))
        elif c == '"' and not stack:
            if straight is None:
                straight = i
            else:
                ranges.append((straight, i + 1))
                straight = None
    ranges.sort()
    return ranges


def _structural_tokens(body, skip):
    """Dash tokens of ``body`` that may open or close an aside, as
    (start, end) pairs. Hyphens inside words or numbers, minus signs,
    arrows and dashes inside quotes, code, math or URLs are left out."""
    tokens = []
    n = len(body)
    for m in _TOKEN.finditer(body):
        a, b = m.span()
        if _in_ranges(a, skip):
            continue
        tok = m.group()
        p = body[a - 1] if a > 0 else None
        nx = body[b] if b < n else None
        if p == '<' or nx == '>':
            continue                                  # arrows, HTML comments
        # Nearest non-space characters.
        i = a - 1
        while i >= 0 and body[i] in ' \t':
            i -= 1
        pc = body[i] if i >= 0 else None
        j = b
        while j < n and body[j] in ' \t':
            j += 1
        nc = body[j] if j < n else None
        if tok in ('-', EN_DASH) and _alnum(p) and _alnum(nx):
            continue                                  # franco-alemán, 2020-2024
        if pc is not None and nc is not None and pc.isdigit() and nc.isdigit():
            continue                                  # 2020 - 2024
        if tok == '-' and nc is not None and nc.isdigit():
            continue                                  # -5 °C, "- 5 grados"
        if pc is None and nc is None:
            continue
        if tok == '-' and nx == '-':
            continue
        tokens.append((a, b))
    return tokens


@dataclass
class _Parse:
    text: str
    ambiguities: list = field(default_factory=list)
    attributive: bool = False     # an aside introduced by a verb of saying
    asides: int = 0


def _rstrip_spaces(s):
    return s.rstrip(' \t')


def _ends_with_single(s, chars):
    if not s or s[-1] not in chars:
        return False
    if s[-1] == '.' and len(s) >= 2 and s[-2] == '.':
        return False                                  # "..." stays
    return True


def _convert_body(body):
    """Convert the speech/aside structure of ``body`` (the paragraph after
    its opening mark and spaces). Returns a _Parse."""
    result = _Parse(body)
    skip = line_skip_ranges(body)
    if '«' in body or '“' in body or '"' in body or '‘' in body:
        skip = sorted(skip + _quote_ranges(body))
    tokens = _structural_tokens(body, skip)
    if not tokens:
        return result
    # Segments: seg[0] is the first speech; seg[i + 1] follows token i.
    bounds = [0]
    for a, b in tokens:
        bounds += [a, b]
    bounds.append(len(body))
    segs = [body[bounds[2 * i]:bounds[2 * i + 1]] for i in range(len(tokens) + 1)]
    attrib = [_attributive(s.lstrip(' \t')) for s in segs]

    out = segs[0].lstrip(' \t')
    aside = False
    pending = None
    for i in range(len(tokens)):
        nxt = segs[i + 1]
        rest = nxt.lstrip(' \t')
        tok_text = body[tokens[i][0]:tokens[i][1]]
        prev_char = body[tokens[i][0] - 1] if tokens[i][0] > 0 else None
        if not aside:
            if not rest:
                # A dash at the very end of the speech: leave it alone.
                out = out + body[tokens[i][0]:bounds[2 * i + 3]]
                continue
            is_attr, lower = attrib[i + 1]
            if (not is_attr and i + 2 < len(segs) and attrib[i + 2][0]
                    and rest[:1] in '¿¡«"“'):
                # "-A. -¿B? - dijo C.": the dash before ¿B? cannot open an
                # aside, since the next segment is the narrator's. Join.
                result.ambiguities.append('speech-continuation')
                out = _rstrip_spaces(out) + ' ' + rest
                continue
            if (tok_text == '-' and not _is_space(prev_char)
                    and _alnum(prev_char) and out):
                # "pre- y posguerra": a hyphen attached to a word cannot open
                # an aside. Keep it.
                out = out + body[tokens[i][0]:bounds[2 * i + 3]]
                continue
            speech = _rstrip_spaces(out)
            if is_attr:
                result.attributive = True
                if _ends_with_single(speech, _MOVABLE):
                    pending = speech[-1]
                    speech = speech[:-1]
                if lower:
                    rest = _lower_first_word(rest)
            out = (speech + ' ' if speech else '') + RAYA + rest
            aside = True
            result.asides += 1
        else:
            inside = _rstrip_spaces(out)
            own = None
            if _ends_with_single(inside, _MOVABLE | {';', ':'}):
                own = inside[-1]
                inside = inside[:-1]
            if not rest or re.fullmatch(r'[.…]+', rest):
                # The aside ends the paragraph: no closing raya.
                end = own or rest or (pending if pending == '.' else '')
                out = inside + end
            else:
                punct = own or ''
                if not punct and pending and rest[0] not in _PUNCT_AFTER:
                    if pending == '.' and (rest[0].isupper() or rest[0] in '¿¡«"“'):
                        punct = '.'
                    elif pending == ',' and not rest[0].isupper():
                        punct = ','
                if rest[0] in _PUNCT_AFTER and rest[0] not in '«“':
                    out = inside + RAYA + punct + rest
                else:
                    out = inside + RAYA + punct + ' ' + rest
            pending = None
            aside = False
    if aside and pending == '.' and not re.search(r'[.?!…]["»”’)]*$', _rstrip_spaces(out)):
        out = _rstrip_spaces(out) + '.'
    result.text = out
    return result


def _split_opener(text):
    m = _OPENER.match(text)
    if not m or not m.group('rest'):
        return None
    return m


def _diff(old, new):
    """Minimal (start, end, replacement) edits turning old into new."""
    if old == new:
        return []
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    return [(i1, i2, new[j1:j2]) for tag, i1, i2, j1, j2 in sm.get_opcodes()
            if tag != 'equal']


def _convert(text):
    """(new_text, ambiguities, parse) for one paragraph; new_text is None
    when the paragraph is not a dialogue candidate."""
    m = _split_opener(text)
    if m is None:
        return None, [], None
    mark, space, rest = m.group('mark'), m.group('space'), m.group('rest')
    if not _SPEECH_START.match(rest):
        return None, [], None
    ambiguities = []
    indent = m.group('indent')
    if mark in '•◦▪‣':
        ambiguities.append('bullet')
        indent = ''
    if rest[0].islower():
        ambiguities.append('lowercase')
    parse = _convert_body(rest)
    ambiguities += parse.ambiguities
    return indent + RAYA + parse.text, ambiguities, parse


def convert_paragraph(text):
    """Convert one dialogue paragraph.

    Returns ``(new_text, changes, ambiguities)``: ``changes`` are
    ``(start, end, replacement)`` edits in ``text`` coordinates (empty when
    the paragraph is already correct or is not dialogue); ``ambiguities``
    are reason codes (keys of REASONS) about this paragraph alone. Whether
    a "- Hola" paragraph is dialogue or a list item depends on its
    neighbours: ``scan_document`` decides that.
    """
    new, ambiguities, parse = _convert(text)
    if new is None:
        return text, [], []
    m = _split_opener(text)
    if m.group('mark') == '-' and m.group('space') and not ambiguities:
        if not parse.attributive:
            ambiguities = ['list'] if _list_evidence(text) else []
    return new, _diff(text, new), ambiguities


# ----------------------------------------------------------------------------
# Document scan

LIST_ITEM = re.compile(r'^[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+\S')
_CHECKBOX = re.compile(r'^[ \t]*[-*+][ \t]+\[[ xX]\]')
_TABLE_DELIM = re.compile(r'^[ \t]*\|?[ \t]*:?-{1,}:?[ \t]*(?:\|[ \t]*:?-{1,}:?[ \t]*)+\|?[ \t]*$')
_LABEL = re.compile(r'^[^.?!:]{1,40}:(?:\s|$)')
_TERMINAL = re.compile(r'[.?!…]["»”’)*_]*[ \t]*$')


def _list_evidence(line):
    """Signs that a "- " line is a note in a Markdown list."""
    m = _OPENER.match(line)
    if not m:
        return True
    rest = m.group('rest')
    if _CHECKBOX.match(line):
        return True
    if len(m.group('indent').expandtabs(4)) >= 2:
        return True                          # nested list
    if rest[:1] in '[`#>!|' or rest.startswith('**'):
        return True
    if '](' in rest or '`' in rest or '://' in rest:
        return True
    if _LABEL.match(rest):
        return True                          # "Nota: comprar pan"
    if rest[:1].islower():
        return True
    return False


def _speechlike(line):
    """Medium evidence: reads like a line of speech."""
    m = _OPENER.match(line)
    rest = m.group('rest')
    if rest[:1] in '¿¡«':
        return True
    words = len(rest.split())
    return words >= 2 and rest[:1].isupper() and bool(_TERMINAL.search(rest))


@dataclass
class Proposal:
    """One proposed change: replace ``old`` at document offsets
    [start, end) with ``new``."""
    start: int
    end: int
    old: str
    new: str
    confident: bool
    reasons: tuple
    line: int                  # 0-based line number of the paragraph
    before: str                # the paragraph (context), shortened
    after: str                 # the converted paragraph, shortened
    para_start: int = 0        # offsets of the whole paragraph
    para_end: int = 0
    para_new: str = ''


def advance_state(state, lineno, line, next_line):
    """The styling engine's block-state transition without its spans:
    ``(n_lines, next_state)`` exactly as ``markup_engine.style_unit``
    returns them, at a fraction of the cost."""
    mode, prev_blank = state
    if mode == engine.M_NORMAL:
        if lineno == 0 and line.rstrip() == '---':
            return 1, (engine.M_FRONT, False)
        if line.lstrip(' ').startswith(('```', '~~~')):
            m = engine.FENCE_OPEN.match(line)
            if m and (m.group('fence')[0] == '~' or '`' not in m.group('info')):
                fence = m.group('fence')
                return 1, (('F', fence[0], len(fence)), False)
        if engine.is_blank(line):
            return 1, (engine.M_NORMAL, True)
        if '$$' in line and engine._opens_display_math(line):
            return 1, (engine.M_MATH, False)
        next_blank = next_line is None or engine.is_blank(next_line)
        if prev_blank:
            if next_blank:
                if engine.HR_LINE.match(line):
                    return 1, (engine.M_NORMAL, False)
            elif engine.GRID_BORDER.match(line):
                return 1, (engine.M_GRID, False)
        if next_line is not None and engine.SETEXT_UNDERLINE.match(next_line):
            return 2, (engine.M_NORMAL, False)
        return 1, (engine.M_NORMAL, False)
    if mode == engine.M_GRID:
        if engine.is_blank(line):
            return 1, (engine.M_NORMAL, True)
        return 1, (engine.M_GRID, False)
    if mode == engine.M_FRONT:
        if line.rstrip() in ('---', '...'):
            return 1, (engine.M_NORMAL, False)
        if engine.is_blank(line):
            return 1, (engine.M_NORMAL, True)
        return 1, (engine.M_FRONT, False)
    if mode == engine.M_MATH:
        if '$$' in line:
            return 1, (engine.M_NORMAL, False)
        if engine.is_blank(line):
            return 1, (engine.M_NORMAL, True)
        return 1, (engine.M_MATH, False)
    _, char, length = mode
    m = engine.FENCE_CLOSE.match(line) if char in line else None
    if m and m.group('fence')[0] == char and len(m.group('fence')) >= length:
        return 1, (engine.M_NORMAL, False)
    return 1, state


def block_skip_lines(lines):
    """Lines inside fenced code, YAML front matter, display math, grid or
    pipe tables, indented code, HTML blocks, headings, block quotes, or that
    are horizontal rules: never converted. Follows markup_engine's modes."""
    n = len(lines)
    skip = [False] * n
    mode = engine.M_NORMAL
    prev_blank = True
    for i, line in enumerate(lines):
        blank = not line.strip()
        if mode == engine.M_NORMAL:
            if i == 0 and line.rstrip() == '---':
                mode = engine.M_FRONT
                skip[i] = True
                prev_blank = False
                continue
            if line.lstrip(' ').startswith(('```', '~~~')):
                m = engine.FENCE_OPEN.match(line)
                if m and (m.group('fence')[0] == '~' or '`' not in m.group('info')):
                    fence = m.group('fence')
                    mode = ('F', fence[0], len(fence))
                    skip[i] = True
                    prev_blank = False
                    continue
            if blank:
                prev_blank = True
                continue
            if '$$' in line and engine._opens_display_math(line):
                mode = engine.M_MATH
                skip[i] = True
                prev_blank = False
                continue
            nxt = lines[i + 1] if i + 1 < n else None
            next_blank = nxt is None or not nxt.strip()
            if prev_blank and not next_blank and engine.GRID_BORDER.match(line):
                mode = engine.M_GRID
                skip[i] = True
                prev_blank = False
                continue
            if engine.HR_LINE.match(line) or engine.SETEXT_UNDERLINE.match(line):
                skip[i] = True
            stripped = line.lstrip(' \t')
            if stripped[:1] in '#><|':
                skip[i] = True
            if prev_blank and len(line) - len(line.lstrip(' ')) >= 4 and not \
                    stripped[:1] in '•◦▪‣':
                skip[i] = True              # indented code block
            if _REF_DEF.match(line):
                skip[i] = True
            prev_blank = False
            continue
        skip[i] = True
        if mode == engine.M_GRID:
            if blank:
                skip[i] = False
                mode = engine.M_NORMAL
                prev_blank = True
            continue
        if mode == engine.M_FRONT:
            if line.rstrip() in ('---', '...'):
                mode = engine.M_NORMAL
            elif blank:
                mode = engine.M_NORMAL
                prev_blank = True
                skip[i] = False
            continue
        if mode == engine.M_MATH:
            if '$$' in line:
                mode = engine.M_NORMAL
            elif blank:
                mode = engine.M_NORMAL
                prev_blank = True
                skip[i] = False
            continue
        _, char, length = mode
        m = engine.FENCE_CLOSE.match(line) if char in line else None
        if m and m.group('fence')[0] == char and len(m.group('fence')) >= length:
            mode = engine.M_NORMAL
            prev_blank = False
    # Pipe tables: a block of lines with "|" that has a delimiter row.
    i = 0
    while i < n:
        if '|' in lines[i] and lines[i].strip():
            j = i
            while j < n and '|' in lines[j] and lines[j].strip():
                j += 1
            if any(_TABLE_DELIM.match(lines[k]) for k in range(i, j)):
                for k in range(i, j):
                    skip[k] = True
            i = j
        else:
            i += 1
    return skip


def _line_spans(text):
    """[(start, end)] of every line (GTK's line separators)."""
    spans = []
    pos = 0
    for m in engine.LINE_SEPARATOR.finditer(text):
        spans.append((pos, m.start()))
        pos = m.end()
    spans.append((pos, len(text)))
    return spans


def _shorten(text, a, b, width=40):
    """``text`` around [a, b), at most about ``width`` characters each side."""
    s = max(0, a - width)
    e = min(len(text), b + width)
    if s > 0:
        sp = text.find(' ', s, a)
        s = sp + 1 if sp != -1 else s
    if e < len(text):
        sp = text.rfind(' ', b, e)
        e = sp if sp != -1 else e
    return ('…' if s > 0 else '') + text[s:e] + ('…' if e < len(text) else '')


# Classes of candidate lines.
_C_STRONG = 3
_C_MEDIUM = 2
_C_WEAK = 1
_C_NONE = 0


def _classify(line, parse, ambiguities):
    """(evidence class, list-like) of a dialogue candidate line."""
    m = _OPENER.match(line)
    mark, space = m.group('mark'), m.group('space')
    rest = m.group('rest')
    if 'bullet' in ambiguities:
        ev = _C_STRONG if parse.attributive else (_C_MEDIUM if _speechlike(line) else _C_NONE)
        return ev, False
    if mark in (RAYA, HBAR):
        return _C_STRONG, False
    listy = mark == '-' and bool(space) and _list_evidence(line)
    if mark == '-' and not space:
        if rest[:1].isupper() or rest[:1] in '¿¡«"“…':
            return _C_STRONG, False
        if parse.attributive:
            return _C_MEDIUM, False
        return _C_NONE, False
    if mark in (EN_DASH, '--'):
        if rest[:1].isupper() or rest[:1] in '¿¡«"“…':
            return _C_STRONG, False
        return (_C_MEDIUM if parse.attributive else _C_NONE), False
    # "- " (a Markdown list marker)
    if parse.attributive:
        return _C_STRONG, listy
    if _speechlike(line):
        return _C_MEDIUM, listy
    return _C_WEAK, listy


def scan_document(text, skip_ranges=(), only=None):
    """Propose dialogue-dash changes for a whole Markdown document.

    :param skip_ranges: extra (start, end) document offsets never touched.
    :param only: optional (start, end) offsets; only paragraphs that
        intersect it are proposed (the rest still serves as context).
    :returns: list of Proposal, in document order.
    """
    spans = _line_spans(text)
    lines = [text[s:e] for s, e in spans]
    n = len(lines)
    skip = block_skip_lines(lines)
    skip_ranges = sorted(skip_ranges)

    cand = {}                    # line -> (new, ambiguities, evidence, listy)
    for i, line in enumerate(lines):
        if skip[i] or not line or line.lstrip(' \t')[:1] not in '-–—―•◦▪‣':
            continue
        new, amb, parse = _convert(line)
        if new is None:
            continue
        ev, listy = _classify(line, parse, amb)
        if ev == _C_NONE:
            continue
        cand[i] = (new, amb, ev, listy)

    def neighbours(i):
        """Nearest non-blank line before and after (at most one blank line
        in between), or None."""
        res = []
        for step in (-1, 1):
            j = i + step
            blanks = 0
            while 0 <= j < n and not lines[j].strip() and blanks < 1:
                j += step
                blanks += 1
            res.append(j if 0 <= j < n and lines[j].strip() else None)
        return res

    # Runs of Markdown list items (adjacent "- x", "* x", "1. x" lines).
    run_of = {}
    runs = []
    for i in range(n):
        if skip[i] or i in run_of or not LIST_ITEM.match(lines[i]):
            continue
        run = [i]
        run_of[i] = len(runs)
        j = i
        while True:
            nxt = neighbours(j)[1]
            if nxt is None or skip[nxt] or not LIST_ITEM.match(lines[nxt]):
                break
            run.append(nxt)
            run_of[nxt] = len(runs)
            j = nxt
        runs.append(run)

    def prev_intro(i):
        """The previous non-blank line introduces a list ("Pendientes:")."""
        j = neighbours(i)[0]
        return j is not None and lines[j].rstrip().endswith(':')

    # Dialogue status: confident when its own evidence is strong, or when
    # it reads like speech next to (or near, for a lone "- " line between
    # prose paragraphs) confident dialogue. Propagate.
    confident = {i for i, c in cand.items() if c[2] == _C_STRONG and not c[3]
                 and 'bullet' not in c[1]}
    changed = True
    while changed:
        changed = False
        for i, (new, amb, ev, listy) in cand.items():
            if i in confident or listy or 'bullet' in amb or 'lowercase' in amb:
                continue
            nb = [j for j in neighbours(i) if j is not None]
            near = sum(1 for j in nb if j in confident)
            lone = i not in run_of or len(runs[run_of[i]]) == 1
            if ((ev == _C_MEDIUM and near >= 1)
                    or (ev == _C_WEAK and near >= 2)
                    or (ev == _C_WEAK and near == 1 and len(nb) == 1)
                    or (ev == _C_MEDIUM and lone and not prev_intro(i) and
                        any(j in confident for j in range(max(0, i - 10), min(n, i + 11))))):
                confident.add(i)
                changed = True

    def list_run(i):
        """In a run of two or more list items none of which is dialogue."""
        if i not in run_of:
            return False
        run = runs[run_of[i]]
        return len(run) >= 2 and not any(j in confident for j in run)

    proposals = []
    for i in sorted(cand):
        new, amb, ev, listy = cand[i]
        line = lines[i]
        ps, pe = spans[i]
        if new == line:
            continue
        if only is not None and (pe < only[0] or ps > only[1] or
                                 (pe == only[0] and ps != pe)):
            continue
        if any(s < pe and e > ps for s, e in skip_ranges):
            continue
        reasons = list(amb)
        is_conf = i in confident and not amb
        if not is_conf:
            if listy and 'list' not in reasons:
                reasons.append('list')
            if not reasons:
                reasons.append('no-context')
            # Notes: a list, and nothing in it is dialogue. Not proposed.
            if list_run(i) and 'bullet' not in amb:
                continue
            if listy and ev < _C_STRONG:
                continue
            if ev == _C_WEAK and not any(j in confident for j in neighbours(i) if j is not None):
                continue
        # Minimal changed region of the paragraph.
        a = 0
        while a < len(line) and a < len(new) and line[a] == new[a]:
            a += 1
        b = 0
        while (b < len(line) - a and b < len(new) - a and
               line[len(line) - 1 - b] == new[len(new) - 1 - b]):
            b += 1
        old_part = line[a:len(line) - b]
        new_part = new[a:len(new) - b]
        proposals.append(Proposal(
            start=ps + a, end=ps + len(line) - b, old=old_part, new=new_part,
            confident=is_conf, reasons=tuple(reasons), line=i,
            before=_shorten(line, a, len(line) - b),
            after=_shorten(new, a, len(new) - b),
            para_start=ps, para_end=pe, para_new=new))
    return proposals


def apply_proposals(text, proposals):
    """Apply proposals (non-overlapping) to ``text``; for tests and tools."""
    out = []
    pos = 0
    for p in sorted(proposals, key=lambda p: p.start):
        out.append(text[pos:p.start])
        out.append(p.new)
        pos = p.end
    out.append(text[pos:])
    return ''.join(out)


def convert_document(text):
    """Apply every confident proposal (idempotent)."""
    return apply_proposals(text, [p for p in scan_document(text) if p.confident])


# ----------------------------------------------------------------------------
# As you type

_LIVE_SPEECH = re.compile(r'[^\W\d_]|[¿¡«"“\'‘(…]')
_LIVE_CLOSE_PUNCT = set('.,;:?!…')


def _aside_open(line, upto, skip):
    """Whether an aside is open at column ``upto`` of a dialogue line (an
    odd number of rayas after the opening one, outside code/URLs)."""
    count = 0
    for i in range(1, upto):
        if line[i] == RAYA and not _in_ranges(i, skip):
            count += 1
    return count % 2 == 1


def live_edit(line, col, prev_line=None):
    """The edit to make right after the character at ``col - 1`` of
    ``line`` was typed, or None.

    Returns ``(start, end, replacement)`` in line columns. ``prev_line`` is
    the previous line of the document (to keep "- " in Markdown lists).
    The caller makes sure the line is not inside code, math, front matter
    or a table.
    """
    if col < 2 or col > len(line):
        return None
    c = line[col - 1]
    h = col - 2
    d = line[h]
    if d == ' ' and c in _LIVE_CLOSE_PUNCT and h >= 2 and line[h - 1] == RAYA \
            and line[0] == RAYA and line[h - 2] not in ' \t':
        # "—dijo Juan— ." : a closing raya, then a space, then punctuation:
        # the space goes.
        skip = line_skip_ranges(line) if line.count('`') or '$' in line else []
        if _aside_open(line, h - 1, skip) and not _in_ranges(h, skip):
            return (h, h + 1, '')
        return None
    if d != '-':
        return None
    # Paragraph start: "-" then a space or the first letter of the speech.
    if h == 0 or (h == 1 and line[0] == '-'):
        if line[0] != '-':
            return None
        if c == ' ':
            if prev_line is not None and LIST_ITEM.match(prev_line):
                return None                    # continuing a Markdown list
            return (0, col, RAYA)
        if _LIVE_SPEECH.match(c) and not c.isdigit():
            if h == 1 and not c.isalpha() and c not in '¿¡«"“':
                return None
            return (0, h + 1, RAYA)
        return None
    # Inside a dialogue paragraph.
    if line[0] != RAYA:
        return None
    p = line[h - 1]
    if h >= 2 and p == '-':
        return None
    if line.count('`', 0, h) % 2 == 1:
        return None                            # typing inside a code span
    skip = line_skip_ranges(line)
    if _in_ranges(h, skip):
        return None
    if '«' in line or '“' in line or '"' in line:
        if _in_ranges(h, _quote_ranges(line)):
            return None
    is_open = _aside_open(line, h, skip)
    if p in ' \t':
        if c == ' ':
            if is_open:
                # "dijo Juan - " closes the aside: "dijo Juan— "
                s = h - 1
                while s > 1 and line[s - 1] in ' \t':
                    s -= 1
                return (s, h + 1, RAYA)
            return (h, col, RAYA)              # "Hola - " opens: "Hola —"
        if c.isalpha() or c in '¿¡«"“':
            if is_open:
                return None
            return (h, h + 1, RAYA)            # "Hola -dijo"
        if c in _LIVE_CLOSE_PUNCT and is_open:
            s = h - 1
            while s > 1 and line[s - 1] in ' \t':
                s -= 1
            return (s, h + 1, RAYA)            # "dijo Juan -." -> "Juan—."
        return None
    if p.isalpha() or p in '?!…»”"\'.' :
        if c == ' ' or c in _LIVE_CLOSE_PUNCT:
            if is_open:
                return (h, h + 1, RAYA)        # "dijo Juan-." / "dijo- si"
        return None                            # franco-alemán
    return None
