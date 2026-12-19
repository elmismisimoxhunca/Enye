"""Texts for the statistics tests.

Everything is generated from a fixed seed, so runs are reproducible.  Set
ENYE_STATS_DOCS to a directory of extra .md files to include them too (for
example copies of real documents; they are only read).
"""

import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))

SPANISH = (
    "El viento del norte barría la meseta cuando llegaron al pueblo. "
    "¿Quién había dejado la puerta abierta? Nadie respondió; sólo el eco. "
    "La niña, con el cuaderno bajo el brazo, apuntó la fecha: 3 de marzo. "
    "¡Qué frío! dijo Ángela, y cerró los postigos con un golpe seco… "
    "Después vinieron los años de la sequía, y con ellos el silencio.")
ENGLISH = (
    "The committee met on Tuesday to review the draft. Nobody objected; "
    "the vote was unanimous! Was it the right call? Time will tell. "
    "Dr. Smith's e-mail (sent at 9:30 a.m.) summarised the key points, "
    "e.g. costs, risks and next steps -- see the appendix for details.")
CJK = "日本語の文章です。これは試験です！中文句子。한국어 문장입니다."
EMOJI = "Party time 🎉🎉 with friends 👩‍👩‍👧 and cake 🍰. Done ✅!"

FRAGMENTS = [
    "# Título principal\n", "## Section *two*\n", "### Sub __bold__ head\n",
    "Setext title\n============\n", "Another one\n---\n",
    "- item uno\n- item **dos**\n  - nested _three_\n", "* star item\n",
    "+ plus item\n", "1. first\n2. second\n10) tenth\n", "a. letter item\n",
    "- [ ] todo\n- [x] done\n", "> quoted text\n> > nested quote\n",
    "```python\ndef f(x):\n    return x * 2  # code\n```\n",
    "~~~\nraw ~~~ text\n~~~\n", "    indented code block\n",
    "| a | b |\n|---|---|\n| 1 | 2 |\n| x | **y** |\n",
    "-----------\nTable caption\n-----------\n",
    "Inline `code` and ``double `tick` code``.\n",
    "A [link](https://example.com \"Title\") and ![image](img.png).\n",
    "Auto <https://enye.app/docs> link.\n",
    "Math $x^2 + y^2$ and $$\\int_0^1 f$$ and a lone $ sign.\n",
    "Price: $5 and $10, $ 3, `$HOME`.\n",
    "Footnote here[^1] and there[^note].\n",
    "[^1]: The footnote text\n    continued here.\n",
    "***\n", "___\n", "- - -\n", "* * *\n",
    "~~struck~~ and ***both*** and __*mixed*__ text\n",
    "escaped \\*not italic\\* and snake_case_word\n",
    "trailing spaces   \n", "\ttab start\n", "   \n",
    "etc. lowercase start\n", "x) odd start\n", "=== not a header\n",
]


def prose(rnd, n_paragraphs):
    out = []
    for _ in range(n_paragraphs):
        source = rnd.choice((SPANISH, ENGLISH, SPANISH, CJK, EMOJI))
        words = source.split(" ")
        start = rnd.randrange(len(words))
        out.append(" ".join(words[start:] + words[:start]))
    return out


def markdown_document(seed, size):
    """A Markdown document of about ``size`` characters."""
    rnd = random.Random(seed)
    parts = []
    total = 0
    while total < size:
        if rnd.random() < 0.45:
            piece = rnd.choice(FRAGMENTS)
        else:
            piece = "\n".join(prose(rnd, rnd.randint(1, 3))) + "\n"
        piece += "\n" * rnd.choice((0, 1, 1, 1, 2))
        parts.append(piece)
        total += len(piece)
    return "".join(parts)[:size]


def prose_document(seed, size):
    """Mostly prose, like a novel or an essay."""
    rnd = random.Random(seed)
    parts = []
    total = 0
    while total < size:
        if rnd.random() < 0.05:
            piece = "## Capítulo %d\n\n" % rnd.randint(1, 99)
        else:
            piece = " ".join(prose(rnd, rnd.randint(2, 6))) + "\n\n"
        parts.append(piece)
        total += len(piece)
    return "".join(parts)[:size]


def table_document(seed, size):
    """Large tables and lists without blank lines (worst case for chunking)."""
    rnd = random.Random(seed)
    parts = ["| id | description | status |\n|---|---|---|\n"]
    total = 0
    i = 0
    while total < size:
        i += 1
        words = " ".join(prose(rnd, 1))[:rnd.randint(20, 160)]
        if rnd.random() < 0.1:
            piece = "- %s `$EXEC %d` *%s*\n" % (words, i, "ok")
        else:
            piece = "| S%03d | %s | CANDIDATE |\n" % (i, words)
        parts.append(piece)
        total += len(piece)
    return "".join(parts)[:size]


def small_cases():
    cases = ["", " ", "\n", "\n\n\n", "   \n\t\n  ", "a", "a.", "Hola.",
             "word\n\nword", "日本語", "🎉", "$", "$$", "$a$", "``` ", "***",
             "- ", "1. ", "# ", "> ", "[^1]: x", "x[^1]", "---\n", "\n---\n\n",
             SPANISH, ENGLISH, CJK, EMOJI, ";;;", "a b",
             "\r\nWindows\r\n\r\nline ends\r\n"]
    cases += list(FRAGMENTS)
    cases.append("".join(FRAGMENTS))
    cases.append("\n\n".join(FRAGMENTS))
    return cases


def extra_documents():
    directory = os.environ.get("ENYE_STATS_DOCS")
    docs = {}
    if directory and os.path.isdir(directory):
        for name in sorted(os.listdir(directory)):
            if name.endswith(".md"):
                with open(os.path.join(directory, name), encoding="utf-8",
                          errors="replace") as f:
                    docs[name] = f.read()
    return docs


def tutorial():
    path = os.path.join(REPO, "data", "media", "enye_markdown.md")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read()
    return ""


def corpus():
    """name -> text, for the equivalence tests."""
    docs = {"small-%02d" % i: text for i, text in enumerate(small_cases())}
    docs["tutorial"] = tutorial()
    for seed in range(6):
        docs["markdown-%d" % seed] = markdown_document(seed, 20000)
    docs["prose-35k"] = prose_document(1, 35000)
    docs["tables-30k"] = table_document(2, 30000)
    docs.update(extra_documents())
    return docs


def sized_documents():
    """The documents used for timings: about 35 KB, 140 KB and 1 MB."""
    return {
        "35k": prose_document(10, 35000),
        "140k": markdown_document(11, 140000),
        "1m": (markdown_document(12, 500000) + "\n\n"
               + prose_document(13, 500000))[:1000000],
    }
