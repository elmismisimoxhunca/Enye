"""Deterministic synthetic Markdown documents for the spell-checking tests.

Real words are sampled from the installed Hunspell dictionaries (stems from
/usr/share/hunspell/{es,en_US}.dic), so a correct document has (almost) no
misspellings; a few typos are inserted on purpose. The "bad" profile is the
worst case: every word is misspelled.

    python3 tests/spell/gen_docs.py OUTDIR        # write all documents
"""

import os
import random
import sys

HUNSPELL = "/usr/share/hunspell"

SIZES = {"35k": 35 * 1024, "140k": 140 * 1024, "1m": 1024 * 1024}

# Words that must be accepted in each language (accents, ñ, ü, ¿?).
EXTRA = {
    "es": ["ñandú", "pingüino", "canción", "corazón", "niño", "año", "qué",
           "está", "después", "también", "árbol", "cigüeña", "acción"],
    "en": ["the", "and", "of", "to", "in", "is", "that", "it", "was", "for",
           "don't", "it's", "naïve"],
}
COMMON = {
    "es": ["de", "la", "que", "el", "en", "y", "a", "los", "se", "del", "las",
           "un", "por", "con", "no", "una", "su", "para", "es", "al", "lo",
           "como", "más", "pero", "sus", "le", "ya", "o", "este", "porque",
           "esta", "entre", "cuando", "muy", "sin", "sobre", "también", "me"],
    "en": ["the", "of", "and", "a", "to", "in", "is", "you", "that", "it",
           "he", "was", "for", "on", "are", "as", "with", "his", "they", "at",
           "be", "this", "have", "from", "or", "one", "had", "by", "but"],
}


def _stems(lang):
    path = os.path.join(HUNSPELL, "es.dic" if lang == "es" else "en_US.dic")
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        next(f)
        for line in f:
            word = line.split("/", 1)[0].strip()
            if 3 <= len(word) <= 12 and word.isalpha() and word.islower():
                out.append(word)
    return out


def _garbage(rnd):
    consonants = "bcdfghjklmnpqrstvwxz"
    vowels = "aeiouy"
    n = rnd.randint(3, 9)
    w = "".join(rnd.choice(consonants if i % 2 == 0 else vowels) for i in range(n))
    return w + rnd.choice("qxzkj") + rnd.choice("qxzkj")


def generate(lang, size, seed=7, bad=False):
    rnd = random.Random(seed)
    vocab = sorted(set(_stems(lang)))
    vocab = rnd.sample(vocab, min(6000, len(vocab))) + EXTRA[lang]
    common = COMMON[lang]

    def word():
        if bad:
            return _garbage(rnd)
        r = rnd.random()
        if r < 0.003:
            return rnd.choice(vocab) + "xq"          # deliberate typo
        return rnd.choice(common) if r < 0.4 else rnd.choice(vocab)

    def sentence():
        words = [word() for _ in range(rnd.randint(8, 22))]
        words[0] = words[0][:1].upper() + words[0][1:]
        if rnd.random() < 0.15:
            words[rnd.randrange(len(words))] = "*%s*" % word()
        if rnd.random() < 0.1:
            words[rnd.randrange(len(words))] = "**%s**" % word()
        if rnd.random() < 0.05:
            words.append("([%s](https://example.org/%d))" % (word(), rnd.randrange(999)))
        if rnd.random() < 0.05:
            words.append("`code_%d`" % rnd.randrange(99))
        text = " ".join(words)
        if lang == "es" and rnd.random() < 0.15:
            return "¿%s?" % text
        return text + rnd.choice([".", ".", ".", ",", ";", "!"]) .replace(",", ".")

    def paragraph():
        out = []
        n = 0
        while n < rnd.randint(600, 1200):
            s = sentence()
            out.append(s)
            n += len(s) + 1
        return " ".join(out)

    parts = ["# %s\n\n" % ("Documento" if lang == "es" else "Document")]
    total = len(parts[0].encode())
    chapter = 0
    while total < size:
        block = []
        if rnd.random() < 0.08:
            chapter += 1
            block.append("## %s %d\n\n" % ("Capítulo" if lang == "es" else "Chapter", chapter))
        block.append(paragraph() + "\n\n")
        if rnd.random() < 0.03:
            block.append("```\nprint('no spell check here') # zzqxk\n```\n\n")
        chunk = "".join(block)
        parts.append(chunk)
        total += len(chunk.encode())
    return "".join(parts)


def all_docs():
    """name -> (lang, size, bad)"""
    docs = {}
    for lang in ("es", "en"):
        for label, size in SIZES.items():
            docs["%s-%s" % (lang, label)] = (lang, size, False)
    docs["bad-1m"] = ("es", SIZES["1m"], True)
    docs["bad-140k"] = ("es", SIZES["140k"], True)
    return docs


def write(outdir, names=None):
    os.makedirs(outdir, exist_ok=True)
    paths = {}
    for name, (lang, size, bad) in all_docs().items():
        if names and name not in names:
            continue
        path = os.path.join(outdir, name + ".md")
        if not os.path.exists(path):
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                f.write(generate(lang, size, seed=len(name) * 31 + size, bad=bad))
            os.replace(path + ".tmp", path)
        paths[name] = path
    return paths


if __name__ == "__main__":
    for name, path in write(sys.argv[1]).items():
        print(name, os.path.getsize(path), path)
