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

"""Spanish dialogue dashes (enye/dialogue.py): the converter, the document
scan and the as-you-type rule. Pure Python, no GTK."""

import pytest

from enye import markup_engine as engine
from enye.dialogue import (RAYA, advance_state, apply_proposals, block_skip_lines, convert_document,
                           convert_paragraph, line_skip_ranges, live_edit, scan_document)


def conv(text):
    new, changes, _amb = convert_paragraph(text)
    # The edits describe exactly the change.
    out, pos = [], 0
    for s, e, rep in changes:
        out.append(text[pos:s])
        out.append(rep)
        pos = e
    out.append(text[pos:])
    assert ''.join(out) == new
    return new


# ---------------------------------------------------------------------------
# RAE rules, from every input style the writer uses

RULES = [
    # Opening raya attached to the speech.
    ("- Hola.", "—Hola."),
    ("-Hola.", "—Hola."),
    ("-- Hola.", "—Hola."),
    ("--Hola.", "—Hola."),
    ("– Hola.", "—Hola."),
    ("–Hola.", "—Hola."),
    ("— Hola.", "—Hola."),
    ("―Hola.", "—Hola."),
    ("- Hola", "—Hola"),
    # Aside in the middle, followed by punctuation.
    ("- Hola -dijo Juan-. ¿Vienes?", "—Hola —dijo Juan—. ¿Vienes?"),
    ("- Hola - dijo Juan - . ¿Vienes?", "—Hola —dijo Juan—. ¿Vienes?"),
    ("-Hola – dijo Juan –. ¿Vienes?", "—Hola —dijo Juan—. ¿Vienes?"),
    ("-Hola -- dijo Juan --. ¿Vienes?", "—Hola —dijo Juan—. ¿Vienes?"),
    ("—Hola—dijo Juan—. ¿Vienes?", "—Hola —dijo Juan—. ¿Vienes?"),
    ("—Hola —dijo Juan — . ¿Vienes?", "—Hola —dijo Juan—. ¿Vienes?"),
    # The period typed before the aside goes after it (verb of saying).
    # No closing dash typed: none is invented.
    ("-Hola. - dijo Juan. ¿Vienes?", "—Hola —dijo Juan. ¿Vienes?"),
    ("-Hola. – Dijo Juan. -¿Vienes?", "—Hola —dijo Juan—. ¿Vienes?"),
    ("-Hola. – Dijo Juan -. ¿Vienes?", "—Hola —dijo Juan—. ¿Vienes?"),
    # Closing raya before a comma.
    ("- Ya voy - respondió -, espera.", "—Ya voy —respondió—, espera."),
    ("-Ya voy -respondió-, espera.", "—Ya voy —respondió—, espera."),
    ("-Ya voy, - respondió - espera.", "—Ya voy —respondió—, espera."),
    ("-Ya voy - respondió, - espera.", "—Ya voy —respondió—, espera."),
    # Aside at the end of the paragraph: no closing raya.
    ("- Hola -dijo Juan.", "—Hola —dijo Juan."),
    ("- Hola - dijo Juan - .", "—Hola —dijo Juan."),
    ("- Hola -dijo Juan-.", "—Hola —dijo Juan."),
    ("- Hola. - Dijo Juan.", "—Hola —dijo Juan."),
    ("-Hola. – Dijo Juan", "—Hola —dijo Juan."),
    ("—Hola —dijo Juan—.", "—Hola —dijo Juan."),
    ("- Hola - dijo Juan -", "—Hola —dijo Juan"),
    # Speech continues without punctuation.
    ("- No sé - dijo - si podré.", "—No sé —dijo— si podré."),
    ("-No sé -dijo- si podré.", "—No sé —dijo— si podré."),
    ("-No sé –dijo– si podré.", "—No sé —dijo— si podré."),
    # Question and exclamation marks stay; the verb is lowercase.
    ("-¿Vienes? - Preguntó Juan.", "—¿Vienes? —preguntó Juan."),
    ("- ¡Cuidado! – Gritó ella.", "—¡Cuidado! —gritó ella."),
    ("-¿Llueve todavía? ¿Qué crees? – Preguntó su vecina.",
     "—¿Llueve todavía? ¿Qué crees? —preguntó su vecina."),
    ("-¿Y tu primo? -Le preguntó Tomás, en voz baja.",
     "—¿Y tu primo? —le preguntó Tomás, en voz baja."),
    # Clitic, pronoun, name before the verb.
    ("-Sí. -Le respondió Ana.", "—Sí —le respondió Ana."),
    ("-Sí. -Se preguntaba Ana.", "—Sí —se preguntaba Ana."),
    ("-Sí. - Ella dijo, sin mirarlo.", "—Sí —ella dijo, sin mirarlo."),
    ("-Sí. - Tomás le dijo.", "—Sí —Tomás le dijo."),
    # Not a verb of saying: the writer's period and capital stay (RAE).
    ("-No. - Julián se levantó.", "—No. —Julián se levantó."),
    ("-Espero que no. -Miró el reloj-. ¿Aún hay tiempo?",
     "—Espero que no. —Miró el reloj—. ¿Aún hay tiempo?"),
    # Loose verbs only count with nothing (or a name) after them.
    ("-Por favor - pidió Juan.", "—Por favor —pidió Juan."),
    ("-Por favor. - Pidió Juan.", "—Por favor —pidió Juan."),
    ("-No. - Negó con la cabeza.", "—No. —Negó con la cabeza."),
    ("-Uno. - Pidió un café.", "—Uno. —Pidió un café."),
    # The writer's resumed speech after an aside that ends with a period.
    ("-No. – Le respondió Julián, sin pensarlo. -No tengo prisa.",
     "—No —le respondió Julián, sin pensarlo—. No tengo prisa."),
    ("-¿Y la cena? – Preguntó para cambiar de tema. –¿Salimos?",
     "—¿Y la cena? —preguntó para cambiar de tema—. ¿Salimos?"),
    # Multiple asides.
    ("- Hola - dijo Juan - . ¿Vienes? - preguntó luego - . Te espero.",
     "—Hola —dijo Juan—. ¿Vienes? —preguntó luego—. Te espero."),
    ("-Mira -señaló la puerta-, ahí está. -Y añadió-: no tardes.",
     "—Mira —señaló la puerta—, ahí está. —Y añadió—: no tardes."),
    ("-A -dijo-, b -repitió- y c -concluyó.",
     "—A —dijo—, b —repitió— y c —concluyó."),
    # Ellipsis.
    ("-Pues... - dijo.", "—Pues... —dijo."),
    ("-Pues… - dijo Juan -. Ya veremos.", "—Pues… —dijo Juan—. Ya veremos."),
    ("-...y entonces - dijo.", "—...y entonces —dijo."),
    ("- …y entonces.", "—…y entonces."),
    ("-Era hermosa… -Hablaba divagando.", "—Era hermosa… —Hablaba divagando."),
    # Openings with ¿ ¡ « and quotes.
    ("-¿Vienes?", "—¿Vienes?"),
    ("- ¡Vamos!", "—¡Vamos!"),
    ("-«Nunca más», dijo el cuervo.", "—«Nunca más», dijo el cuervo."),
    ('- "Nunca más", dijo el cuervo.', '—"Nunca más", dijo el cuervo.'),
    # Nested quotes: dashes inside quotes are the quote's own.
    ("- Él dijo «no - vengas» - susurró María.", "—Él dijo «no - vengas» —susurró María."),
    ("-Me dijo: «Vete -gritó- ahora». - Suspiró.", "—Me dijo: «Vete -gritó- ahora» —suspiró."),
    ("-Me dijo: «Vete -gritó- ahora». - Se fue.", "—Me dijo: «Vete -gritó- ahora». —Se fue."),
    ('-Me dijo "vete - ahora" - contó Ana.', '—Me dijo "vete - ahora" —contó Ana.'),
    ("-Leí «La - casa “de - papel”» - dijo.", "—Leí «La - casa “de - papel”» —dijo."),
    # Emphasis.
    ("- *Hola* - dijo Juan.", "—*Hola* —dijo Juan."),
    ("- Hola - dijo *Juan*.", "—Hola —dijo *Juan*."),
]


@pytest.mark.parametrize("src,expected", RULES)
def test_rules(src, expected):
    assert conv(src) == expected


@pytest.mark.parametrize("src,expected", RULES)
def test_idempotent(src, expected):
    assert conv(expected) == expected
    assert conv(conv(src)) == conv(src)


ALREADY_CORRECT = [
    "—Hola.",
    "—Hola —dijo Juan—. ¿Vienes?",
    "—Ya voy —respondió—, espera.",
    "—Hola —dijo Juan.",
    "—No sé —dijo— si podré.",
    "—¿Vienes? —preguntó.",
    "—No. —Julián se levantó—. Me voy.",
    "—Pues… —dijo.",
]


@pytest.mark.parametrize("text", ALREADY_CORRECT)
def test_already_correct_unchanged(text):
    new, changes, amb = convert_paragraph(text)
    assert new == text and changes == [] and amb == []


# ---------------------------------------------------------------------------
# Never converted

KEEP_INSIDE = [
    "- Es franco-alemán.",
    "- Fue entre 2020-2024.",
    "- Fue entre 2020 - 2024.",
    "- Fue entre 2020–2024.",
    "- Escríbeme un e-mail.",
    "- Hace -5 °C fuera.",
    "- Hace - 5 grados, no −5.",
    "- Usa `a - b` y `x -dijo- y`.",
    "- La fórmula $a - b$ vale $-c$.",
    "- Mira [esto](http://ejemplo.com/a-b - c) bien.",
    "- Mira <http://ejemplo.com/a - b> bien.",
    "- Mira http://ejemplo.com/a-b-c bien.",
    "- Un <!-- comentario - aquí --> y ya.",
    "- Una flecha -> y otra <- aquí.",
    "- Es el anti- y el pro-.",
]


@pytest.mark.parametrize("text", KEEP_INSIDE)
def test_never_inside(text):
    new = conv(text)
    # Only the opening mark changes.
    assert new.startswith(RAYA)
    assert new[1:] == text[2:]


NOT_DIALOGUE = [
    "---",
    "- - -",
    "***",
    "-5 °C esta noche.",
    "-->",
    "- [ ] Comprar pan.",
    "- 3 manzanas.",
    "- ",
    "-",
    "--",
    "Hola - dijo Juan.",
    "Narración sin raya.",
    "# - Título",
]


@pytest.mark.parametrize("text", NOT_DIALOGUE)
def test_not_dialogue(text):
    new, changes, amb = convert_paragraph(text)
    if text in ("- [ ] Comprar pan.", "# - Título", "- 3 manzanas."):
        # Not speech: the paragraph is left alone (or at most flagged).
        assert new == text or amb
    else:
        assert new == text and changes == []


def test_ambiguity_codes():
    assert convert_paragraph("- comprar pan")[2] == ['lowercase']
    assert convert_paragraph("• ¿Vienes?")[2] == ['bullet']
    assert convert_paragraph("• ¿Vienes?")[0] == "—¿Vienes?"
    assert convert_paragraph("        ◦ ¿Vienes?")[0] == "—¿Vienes?"
    assert convert_paragraph("- Nota: comprar pan.")[2] == ['list']
    new, _, amb = convert_paragraph("-Me cuesta. -¿Qué es? - Dijo Tomás.")
    assert new == "—Me cuesta. ¿Qué es? —dijo Tomás."
    assert amb == ['speech-continuation']


# ---------------------------------------------------------------------------
# Document scan

NOVEL = """---
title: Novela
author: - Alguien
---

# Capítulo uno

Marta miró por la ventana. Era tarde.

- ¿Llueve todavía? – Preguntó su vecina.
- No creo. Pero no quiero salir.

Ella sonrió.

- ¿Qué cenaste, querida?

Marta le dedicó una sonrisa.

-Ya era hora de que preguntaras.
- A veces pienso en otra época.

```
- Hola - dijo el código.
```

| a - b | -c |
|-------|----|
| - Hola - dijo | x |

$$
- a - b
$$

    - Hola - dijo el código indentado.

- - -

> - Hola - dijo la cita.

Fin del capítulo -dijo nadie-.
"""

NOVEL_OUT = NOVEL.replace("- ¿Llueve todavía? – Preguntó", "—¿Llueve todavía? —preguntó") \
    .replace("- No creo.", "—No creo.") \
    .replace("- ¿Qué cenaste", "—¿Qué cenaste") \
    .replace("-Ya era", "—Ya era") \
    .replace("- A veces", "—A veces")


def test_scan_novel():
    props = scan_document(NOVEL)
    assert all(p.confident for p in props), [(p.line, p.reasons) for p in props]
    assert len(props) == 5
    assert apply_proposals(NOVEL, props) == NOVEL_OUT
    assert convert_document(NOVEL) == NOVEL_OUT
    assert scan_document(NOVEL_OUT) == []
    for p in props:
        assert NOVEL[p.start:p.end] == p.old
        assert p.before and p.after and p.para_new


NOTES = """# Pendientes

- El inventario queda como está: primera tirada.
- Desde ahora se presenta con otro nombre.
- No se espera vender todo. Se vendieron unos pocos.
- Volver a abrir la librería.

Pendientes:
- Comprar pan.

* Otro estilo de lista.
* Con dos elementos.

1. Uno.
2. Dos.

- Use Perplexity first, then search.
- **Negrita** al principio.
- Un [enlace](http://x.y/a-b) aquí.
- [ ] Tarea.
"""


def test_scan_notes_are_lists():
    assert scan_document(NOTES) == []


def test_lone_item_after_prose_is_flagged_not_converted():
    text = "Un párrafo de prosa.\n\n- ¿Qué hora es?\n\nOtro párrafo.\n"
    props = scan_document(text)
    assert len(props) == 1 and not props[0].confident
    assert props[0].reasons == ('no-context',)
    assert convert_document(text) == text


def test_lone_item_near_dialogue_is_confident():
    text = ("Narración.\n- ¿Qué cenaste?\nElla sonrió.\n"
            "-Ya era hora.\n")
    props = scan_document(text)
    assert [p.confident for p in props] == [True, True]


def test_dialogue_run_mixed_styles():
    text = "-Hola.\n- ¿Qué tal?\n- Bien, gracias.\n- Me alegro.\n"
    assert convert_document(text) == "—Hola.\n—¿Qué tal?\n—Bien, gracias.\n—Me alegro.\n"


def test_list_run_with_one_inciso_is_dialogue():
    text = "- ¿Vienes? - preguntó Juan.\n- No puedo.\n- Vamos.\n"
    assert convert_document(text) == "—¿Vienes? —preguntó Juan.\n—No puedo.\n—Vamos.\n"


def test_bullets_flagged():
    text = "Narración.\n\n• ¿Vienes? –Preguntó ella.\n\n-Sí.\n"
    props = scan_document(text)
    assert [(p.confident, p.reasons) for p in props] == [(False, ('bullet',)), (True, ())]
    assert apply_proposals(text, props) == "Narración.\n\n—¿Vienes? —preguntó ella.\n\n—Sí.\n"


def test_scan_only_and_skip_ranges():
    text = "-Hola.\n-Adiós.\n-Otra vez.\n"
    second = text.index("-Adiós")
    props = scan_document(text, only=(second + 2, second + 3))
    assert [p.line for p in props] == [1]
    props = scan_document(text, skip_ranges=[(second, second + 3)])
    assert [p.line for p in props] == [0, 2]
    # A selection covering several paragraphs.
    props = scan_document(text, only=(0, second + 1))
    assert [p.line for p in props] == [0, 1]


def test_scan_offsets_with_crlf_and_unicode():
    text = "Ñandú.\r\n\r\n-¿Sí? - Preguntó él.\r\n-No. -Bueno.\r\n"
    props = scan_document(text)
    out = apply_proposals(text, props)
    assert out == "Ñandú.\r\n\r\n—¿Sí? —preguntó él.\r\n—No. —Bueno.\r\n"


def test_front_matter_and_rules_untouched():
    text = "---\ntitle: x\n---\n\n-Hola.\n\n---\n\n- - -\n\n-Adiós.\n"
    assert convert_document(text) == "---\ntitle: x\n---\n\n—Hola.\n\n---\n\n- - -\n\n—Adiós.\n"


def test_block_skip_matches_engine_modes():
    """The light block scanner skips every line the styling engine puts in
    code, front matter, math or a grid table."""
    import os
    from pathlib import Path
    cache = Path(os.environ.get("ENYE_TEST_CACHE", Path.home() / ".cache" / "enye-tests"))
    docs = list((cache / "corpus" / "v1").glob("*.md"))
    texts = [p.read_text(encoding="utf-8") for p in docs if p.stat().st_size < 200_000]
    texts.append(NOVEL)
    for text in texts:
        lines = engine.split_lines(text)
        skip = block_skip_lines(lines)
        state = engine.START
        i = 0
        while i < len(lines):
            nxt = lines[i + 1] if i + 1 < len(lines) else None
            k, _spans, new_state = engine.style_unit(state, i, lines[i], nxt)
            if state[0] != engine.M_NORMAL and lines[i].strip():
                assert skip[i], (i, lines[i])
            if new_state[0] != engine.M_NORMAL and lines[i].strip():
                assert skip[i], (i, lines[i])
            state = new_state
            i += k


def test_line_skip_ranges():
    line = "a `b - c` $d - e$ [f](http://g-h) <http://i-j> https://k-l/m"
    r = line_skip_ranges(line)
    for frag in ("`b - c`", "$d - e$", "(http://g-h)", "<http://i-j>", "https://k-l/m"):
        s = line.index(frag)
        assert any(a <= s and s + len(frag) <= b + 1 for a, b in r), frag


# ---------------------------------------------------------------------------
# As you type

def typed(line, col, prev=None):
    edit = live_edit(line, col, prev)
    if edit is None:
        return None
    s, e, rep = edit
    return line[:s] + rep + line[e:]


LIVE = [
    # (line after typing, column after the typed character, expected)
    ("- ", 2, "—"),
    ("-H", 2, "—H"),
    ("-¿", 2, "—¿"),
    ("-«", 2, "—«"),
    ("-- ", 3, "—"),
    ("--H", 3, "—H"),
    ("-5", 2, None),
    ("--", 2, None),
    ("---", 3, None),
    ("-[", 2, None),
    ("-*", 2, None),
    ("Hola - ", 7, None),                          # not a dialogue paragraph
    ("—Hola - ", 8, "—Hola —"),                     # opening an aside
    ("—Hola -d", 8, "—Hola —d"),
    ("—Hola —dijo Juan - ", 19, "—Hola —dijo Juan— "),  # closing
    ("—Hola —dijo Juan -.", 19, "—Hola —dijo Juan—."),
    ("—Hola —dijo Juan-.", 18, "—Hola —dijo Juan—."),
    ("—Hola —dijo Juan-,", 18, "—Hola —dijo Juan—,"),
    ("—Hola —dijo- ", 13, "—Hola —dijo— "),
    ("—Hola —dijo Juan— .", 19, "—Hola —dijo Juan—."),   # space before punctuation
    ("—Es franco-a", 12, None),                    # compound word
    ("—Es franco- ", 12, None),                    # no aside open
    ("—Hola —dijo franco-a", 20, None),
    ("—Hace -5", 8, None),
    ("—Usa `a - ", 10, None),                      # inside code (unclosed)
    ("—Usa `a - b` -d", 15, "—Usa `a - b` —d"),
    ("—Usa `a —b` -d", 14, "—Usa `a —b` —d"),     # raya in code doesn't count
    ("—Dijo «no - ", 12, "—Dijo «no —"),          # quote not closed yet
    ("—Dijo «no - y» -s", 17, "—Dijo «no - y» —s"),
]


@pytest.mark.parametrize("line,col,expected", LIVE)
def test_live_edit(line, col, expected):
    assert typed(line, col) == expected


def test_live_edit_keeps_markdown_lists():
    assert typed("- ", 2, prev="- primer elemento") is None
    assert typed("- ", 2, prev="1. uno") is None
    assert typed("- ", 2, prev="Texto.") == "—"
    assert typed("- ", 2, prev="") == "—"


def test_live_edit_only_at_caret():
    # The rule looks at the character just typed, nothing else.
    assert typed("- Hola", 6) is None
    assert typed("—Hola -dijo", 11) is None


def test_live_then_batch_agree():
    """Typing the paragraph with the live rule gives what the batch
    converter gives."""
    for src, expected in [("- Hola - dijo Juan - . ¿Vienes?", "—Hola —dijo Juan—. ¿Vienes?"),
                          ("- Ya voy -respondió-, espera.", "—Ya voy —respondió—, espera."),
                          ("-No sé -dijo- si podré.", "—No sé —dijo— si podré.")]:
        line = ""
        for ch in src:
            line += ch
            edit = live_edit(line, len(line))
            if edit:
                s, e, rep = edit
                line = line[:s] + rep + line[e:]
        assert line == expected, (src, line)
        assert conv(line) == expected


def test_live_edit_is_cheap():
    import time
    line = "—" + "palabra " * 150 + "-"
    t0 = time.perf_counter()
    for _ in range(1000):
        live_edit(line + " ", len(line) + 1)
    per_call = (time.perf_counter() - t0) / 1000
    assert per_call < 0.002, per_call


def test_advance_state_matches_engine():
    import os
    from pathlib import Path
    cache = Path(os.environ.get("ENYE_TEST_CACHE", Path.home() / ".cache" / "enye-tests"))
    texts = [p.read_text(encoding="utf-8") for p in (cache / "corpus" / "v1").glob("*.md")]
    texts += [NOVEL, NOTES, "Título\n---\n\n+-----+\n| a |\n+-----+\n\n$$\nx\n$$\n~~~\n- a\n~~~\n"]
    for text in texts:
        lines = engine.split_lines(text)
        a = b = engine.START
        i = 0
        while i < len(lines):
            nxt = lines[i + 1] if i + 1 < len(lines) else None
            k1, _spans, a = engine.style_unit(a, i, lines[i], nxt)
            k2, b = advance_state(b, i, lines[i], nxt)
            assert (k1, a) == (k2, b), (i, lines[i])
            i += k1
