"""Test documents for the keystroke profiler: tests/spell/gen_docs.py
documents (Spanish prose, ~600-1200 character paragraphs) with a 30-row
pipe table inserted in the middle.

    python3 tests/perf/make_docs.py OUTDIR
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "spell"))
import gen_docs  # noqa: E402


def table(rows=30):
    out = ["| Nombre | Valor | Nota |", "|---|---|---|"]
    for i in range(rows):
        out.append("| tcell %d | %d | una nota corta %d |" % (i, i * 7, i))
    return "\n".join(out) + "\n\n"


def main(outdir):
    src = gen_docs.write(os.path.join(outdir, "src"), ["es-35k", "es-140k", "es-1m"])
    for name, path in src.items():
        with open(path, encoding="utf-8") as f:
            text = f.read()
        mid = text.find("\n\n", len(text) // 2) + 2
        text = text[:mid] + table() + text[mid:]
        dst = os.path.join(outdir, name + ".md")
        with open(dst, "w", encoding="utf-8") as f:
            f.write(text)
        print(name, len(text.encode()), dst)


if __name__ == "__main__":
    main(sys.argv[1])
