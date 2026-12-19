#!/usr/bin/env python3
"""Deterministic synthetic Markdown corpus for performance and stress tests.

The documents imitate real long-form writing without containing any:
Spanish-like prose (accents, ñ, ¿¡, ~1000-character paragraphs), headings,
bold/italic/code spans, links, lists, block quotes, fenced code, math and
GitHub-style pipe tables.

    python3 tests/corpus/generate.py            # write all into the cache
    python3 tests/corpus/generate.py --list
    python3 tests/corpus/generate.py --out DIR  # write into DIR

Same name + same generator version => byte-identical output (checked by
tests/corpus/test_corpus.py against CHECKSUMS).
"""

import argparse
import hashlib
import os
import random
import sys
from pathlib import Path

VERSION = 1

# name: (profile, size in bytes, seed)
DOCUMENTS = {
    "mixed-35k": ("mixed", 35 * 1024, 35),
    "prose-75k": ("prose", 75 * 1024, 75),
    "tables-140k": ("tables", 140 * 1024, 140),
    "mixed-1m": ("mixed", 1024 * 1024, 1024),
}

ONSETS = ["", "b", "c", "d", "f", "g", "l", "m", "n", "p", "r", "s", "t", "v",
          "ch", "ll", "ñ", "br", "cr", "tr", "pl", "gr", "pr", "qu", "j", "z"]
VOWELS = ["a", "e", "i", "o", "u", "a", "e", "o", "á", "é", "í", "ó", "ú",
          "ia", "ie", "ue", "io"]
CODAS = ["", "", "", "n", "s", "r", "l", "z", "d"]
COMMON = ["de", "la", "que", "el", "en", "y", "a", "los", "se", "del", "las",
          "un", "por", "con", "no", "una", "su", "para", "es", "al", "lo",
          "como", "más", "pero", "sus", "le", "ya", "o", "este", "sí", "porque",
          "esta", "entre", "cuando", "muy", "sin", "sobre", "también", "me",
          "hasta", "hay", "donde", "quien", "desde", "todo", "nos", "durante"]
LANGS = ["python", "bash", "json", "", "c"]


class Gen:
    def __init__(self, seed):
        self.r = random.Random(seed)
        self.vocab = [self._word() for _ in range(3000)]

    def _word(self):
        r = self.r
        n = r.choice([1, 2, 2, 3, 3, 4])
        return "".join(r.choice(ONSETS) + r.choice(VOWELS) + r.choice(CODAS)
                       for _ in range(n)) or "a"

    def word(self):
        r = self.r
        return r.choice(COMMON) if r.random() < 0.45 else r.choice(self.vocab)

    def url(self):
        r = self.r
        host = r.choice(["ejemplo.org", "archivo.example.net", "docs.example.com",
                         "wiki.example.org"])
        path = "/".join(r.choice(self.vocab) for _ in range(r.randint(1, 3)))
        return f"https://{host}/{path}"

    def inline(self, words):
        """Apply occasional inline markup to a list of words."""
        r = self.r
        out = []
        i = 0
        while i < len(words):
            x = r.random()
            span = words[i:i + r.randint(1, 4)]
            if x < 0.020:
                out.append(f"**{' '.join(span)}**")
            elif x < 0.035:
                out.append(f"*{' '.join(span)}*")
            elif x < 0.042:
                out.append(f"`{span[0]}()`")
            elif x < 0.050:
                out.append(f"[{' '.join(span)}]({self.url()})")
            elif x < 0.052:
                out.append(f"${span[0]}^2 + x_{{{len(span)}}}$")
            elif x < 0.054:
                out.append(f"~~{' '.join(span)}~~")
            else:
                out.append(words[i])
                i += 1
                continue
            i += len(span)
        return out

    def sentence(self):
        r = self.r
        words = [self.word() for _ in range(r.randint(6, 24))]
        words = self.inline(words)
        for _ in range(r.randint(0, 2)):
            k = r.randint(1, len(words) - 1) if len(words) > 1 else 0
            words[k - 1] += ","
        s = " ".join(words)
        s = s[0].upper() + s[1:]
        if r.random() < 0.08:
            return "¿" + s + "?"
        if r.random() < 0.04:
            return "¡" + s + "!"
        return s + r.choice([".", ".", ".", ";", ":"]) if r.random() < 0.1 else s + "."

    def paragraph(self, target=1000):
        out, n = [], 0
        while n < target:
            s = self.sentence()
            out.append(s)
            n += len(s) + 1
        return " ".join(out)

    def heading(self, level):
        words = [self.word() for _ in range(self.r.randint(2, 6))]
        t = " ".join(words)
        return "#" * level + " " + t[0].upper() + t[1:]

    def bullet_list(self):
        r = self.r
        lines = []
        ordered = r.random() < 0.3
        for i in range(r.randint(3, 9)):
            mark = f"{i + 1}." if ordered else r.choice(["-", "*"])
            lines.append(f"{mark} {self.paragraph(r.randint(30, 160))}")
            if r.random() < 0.25:
                for _ in range(r.randint(1, 3)):
                    lines.append(f"    - {self.paragraph(r.randint(20, 80))}")
        return "\n".join(lines)

    def table(self, rows=None, cols=None):
        r = self.r
        cols = cols or r.randint(3, 7)
        rows = rows or r.randint(4, 30)
        header = [self.word().capitalize() for _ in range(cols)]
        lines = ["| " + " | ".join(header) + " |",
                 "|" + "|".join(r.choice(["---", ":---", ":---:", "---:"])
                                for _ in range(cols)) + "|"]
        for _ in range(rows):
            cells = []
            for _ in range(cols):
                x = r.random()
                if x < 0.15:
                    cells.append(f"[{self.word()}]({self.url()})")
                elif x < 0.30:
                    cells.append(str(r.randint(0, 99999)))
                elif x < 0.38:
                    cells.append(f"**{self.word()}**")
                elif x < 0.45:
                    cells.append(f"{r.randint(2024, 2035)}-{r.randint(1, 12):02d}")
                else:
                    cells.append(" ".join(self.word() for _ in range(r.randint(1, 8))))
            lines.append("| " + " | ".join(cells) + " |")
        return "\n".join(lines)

    def code_block(self):
        r = self.r
        lang = r.choice(LANGS)
        body = []
        for _ in range(r.randint(3, 15)):
            indent = "    " * r.randint(0, 2)
            body.append(f"{indent}{self.word()}_{self.word()} = {self.word()}({r.randint(0, 99)})")
        return f"```{lang}\n" + "\n".join(body) + "\n```"

    def quote(self):
        return "\n".join("> " + self.paragraph(self.r.randint(80, 300))
                         for _ in range(self.r.randint(1, 3)))

    def block(self, profile):
        r = self.r
        x = r.random()
        if profile == "prose":
            if x < 0.80:
                return self.paragraph(r.randint(600, 1500))
            if x < 0.88:
                return self.heading(r.choice([2, 2, 3]))
            if x < 0.94:
                return self.bullet_list()
            if x < 0.97:
                return self.quote()
            return "---"
        if profile == "tables":
            if x < 0.40:
                return self.table()
            if x < 0.60:
                return self.paragraph(r.randint(100, 500))
            if x < 0.80:
                return self.heading(r.choice([2, 3, 3, 4]))
            return self.bullet_list()
        # mixed
        if x < 0.45:
            return self.paragraph(r.randint(300, 1400))
        if x < 0.55:
            return self.heading(r.choice([1, 2, 2, 3, 4]))
        if x < 0.70:
            return self.table()
        if x < 0.82:
            return self.bullet_list()
        if x < 0.89:
            return self.code_block()
        if x < 0.95:
            return self.quote()
        if x < 0.97:
            return "$$\n" + " + ".join(f"{self.word()}_{i}" for i in range(5)) + "\n$$"
        return "---"


def generate(profile, size, seed):
    g = Gen(seed)
    blocks = [g.heading(1), g.paragraph(400)]
    n = sum(len(b.encode()) + 2 for b in blocks)
    while n < size:
        b = g.block(profile)
        blocks.append(b)
        n += len(b.encode()) + 2
    return "\n\n".join(blocks) + "\n"


def cache_dir():
    d = Path(os.environ.get("ENYE_TEST_CACHE", Path.home() / ".cache" / "enye-tests"))
    return d / "corpus" / f"v{VERSION}"


def path_for(name, out=None):
    """Generate *name* if needed and return its path (cached)."""
    profile, size, seed = DOCUMENTS[name]
    d = Path(out) if out else cache_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{name}.md"
    if not p.exists():
        tmp = p.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(generate(profile, size, seed), encoding="utf-8")
        os.replace(tmp, p)
    return p


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def describe(text):
    lines = text.split("\n")
    return {
        "bytes": len(text.encode()),
        "chars": len(text),
        "lines": len(lines),
        "longest_line": max(len(line) for line in lines),
        "table_rows": sum(line.startswith("|") for line in lines),
        "headings": sum(line.startswith("#") for line in lines),
        "links": text.count("]("),
        "code_fences": text.count("```") // 2,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", help="output directory (default: cache)")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args(argv)
    for name in DOCUMENTS:
        p = path_for(name, args.out)
        info = describe(p.read_text(encoding="utf-8"))
        print(f"{name:<12} {p}  {info}" if args.list else str(p))
    return 0


if __name__ == "__main__":
    sys.exit(main())
