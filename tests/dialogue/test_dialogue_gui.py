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

"""Spanish dialogue dashes in the real application, through the shared
harness (private Xvfb, D-Bus, HOME/XDG directories, in-memory settings).
Scenarios: scenarios_dialogue.py."""

import os
import random

import pytest

pytestmark = pytest.mark.gui

HERE = os.path.dirname(os.path.abspath(__file__))

DOC = """---
title: Prueba
---

# Capítulo

Marta miró por la ventana.

```
CODE-LINE
```

| a | b |
|---|---|
| x - y | z |

Fin.
"""

COMMAND_DOC = """# Capítulo

Marta miró por la ventana.

- ¿Llueve todavía? – Preguntó su vecina.
- No creo.

-Primero. - Le respondió Ana.

-Segundo -dijo- y tercero.

Una nota suelta:

- Comprar pan.
- Llamar a Juan.

• ¿Y tú? –Preguntó ella.

```
- Hola - dijo el código.
```
"""


def _scen(name):
    return os.path.join(HERE, "scenarios_dialogue.py") + ":" + name


def _doc(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def run(editor, scenario, doc, settings=None, timeout=300, **kw):
    res = editor.run(_scen(scenario), doc, timeout=timeout,
                     settings=settings or {}, **kw)
    assert res.ok, res.describe() + "\n" + res.stderr[-3000:]
    return res


def test_typing(editor, tmp_path, record):
    res = run(editor, "typing", _doc(tmp_path, "typing.md", DOC),
              settings={"spanish-dialogue-dashes": True})
    record("dialogue typing", res)
    c = res.custom
    assert c["enabled"] is True
    assert c["aside"] == "—Hola —dijo Juan—. ¿Vienes?"
    assert c["continues"] == "—No sé —dijo— si podré."
    assert c["narration"] == "Es franco-alemán - dijo."
    assert c["before_undo"] == "—"
    assert c["after_undo"] == "- "
    assert c["after_undo_typed"] == "- Lista"
    assert c["retyped"] == "- Lista"
    assert c["code"] == "- Hola - dijo el código -."
    assert c["front"] == "- Hola"
    assert c["table"] == "| x - y | - Hola z |"
    assert c["inline_code"] == "—Usa `a - b` y —sigue"
    # Per-keystroke main-thread cost of the feature (pre-check only).
    assert c["on_typed_ms"]["p95"] < 0.1, c["on_typed_ms"]
    assert c["run_ms"]["max"] < 5, c["run_ms"]
    assert res.max_stall_ms() < 250, res.describe()


def test_typing_disabled_by_default(editor, tmp_path):
    res = run(editor, "typing_disabled", _doc(tmp_path, "off.md", DOC))
    assert res.custom["line"] == "- Hola - dijo Juan."


def test_command(editor, tmp_path, record):
    res = run(editor, "command", _doc(tmp_path, "command.md", COMMAND_DOC))
    record("dialogue command", res)
    c = res.custom
    # Four confident paragraphs, the bullet one to review; the list and the
    # code block are not proposed.
    assert c["items"] == 5, c
    assert c["checked"] == 4
    assert c["unchecked_reasons"] == [["bullet"]]
    assert c["dialog_closed"]
    expected = (COMMAND_DOC
                .replace("- ¿Llueve todavía? – Preguntó", "—¿Llueve todavía? —preguntó")
                .replace("- No creo.", "—No creo.")
                .replace("-Primero. - Le respondió", "—Primero —le respondió")
                .replace("-Segundo -dijo- y", "—Segundo —dijo— y"))
    assert c["converted"] == expected
    assert c["undo_restores"] is True        # one undo step
    assert c["redo_text"] == expected
    assert c["sel_items"] == 1
    assert c["sel_text"] == COMMAND_DOC.replace("-Segundo -dijo- y", "—Segundo —dijo— y")
    assert res.max_stall_ms() < 250, res.describe()


def make_big_dialogue(path, size=1_000_000, seed=7):
    """About ``size`` bytes of novel-like text: narration, dialogue typed
    with hyphens in every style, lists and code."""
    rng = random.Random(seed)
    words = ("casa mar libro noche tiempo ciudad guerra amor puerta luz camino "
             "ventana silencio memoria río sombra fuego palabra calle pintura").split()
    names = ["Marta", "Tomás", "Julián", "Inés", "Ana"]

    def sentence(n=8):
        w = [rng.choice(words) for _ in range(n)]
        return " ".join(w).capitalize()

    styles = [
        lambda: f"- {sentence()}.",
        lambda: f"-{sentence()}. - Dijo {rng.choice(names)}.",
        lambda: f"- ¿{sentence(5)}? – Preguntó {rng.choice(names)}, {sentence(4).lower()}.",
        lambda: f"-{sentence()} -dijo {rng.choice(names)}-. {sentence()}.",
        lambda: f"-{sentence(4)} - respondió - {sentence(4).lower()}.",
    ]
    out = []
    total = 0
    while total < size:
        r = rng.random()
        if r < 0.25:
            para = " ".join(sentence(12) + "." for _ in range(rng.randint(3, 8)))
        elif r < 0.27:
            para = "Notas:\n\n- " + sentence(3) + "\n- " + sentence(3)
        elif r < 0.28:
            para = "```\n- código - aquí\n```"
        else:
            para = rng.choice(styles)()
        out.append(para)
        total += len(para.encode()) + 2
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n\n".join(out) + "\n")


@pytest.mark.stress
def test_big_document_no_stall(editor, tmp_path, record):
    path = str(tmp_path / "dialogue-1m.md")
    make_big_dialogue(path)
    res = run(editor, "big", path, settings={"spanish-dialogue-dashes": True},
              timeout=600, doc_label="dialogue-1m")
    record("dialogue 1 MB", res)
    print("dialogue 1 MB:", {k: v for k, v in res.custom.items() if k != "typed"})
    c = res.custom
    assert c["items"] > 3000
    # Every dialogue paragraph converted: what is left are notes lists and
    # code (about 3 % of the paragraphs).
    assert c["raya_openings"] >= c["items"] - 50
    for phase, gap in c["gaps_ms"].items():
        assert gap < 250, (phase, c["gaps_ms"])
    assert c["typed"] == "—Hola —dijo Juan—. Fin."
    assert res.max_stall_ms() < 250, res.describe()
