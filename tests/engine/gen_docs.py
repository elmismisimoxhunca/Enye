#!/usr/bin/env python3
"""Generate deterministic synthetic Markdown test documents.

Shapes mimic real long-form writing: Spanish prose with ~1000-character
paragraphs, dialogue, headings, emphasis, links, block quotes, lists,
pipe tables, code blocks and front matter.

    gen_docs.py OUTDIR        -> prose35k.md tables140k.md mixed1m.md
"""

import os
import random
import sys

WORDS = ('el la los las un una de del en por para con sin sobre entre hacia '
         'mientras cuando donde como porque aunque sino también nunca siempre '
         'ciudad montaña río noche mañana silencio memoria camino ventana '
         'niña abuelo cuaderno lámpara café invierno verano tormenta '
         'caminó dijo pensó miró esperó escribió recordó buscó encontró '
         'pequeño antiguo oscuro brillante lejano extraño tranquilo ñandú '
         'corazón canción mañana añoranza pingüino acción región Ángela Íñigo').split()


def sentence(rng):
    n = rng.randint(6, 22)
    words = [rng.choice(WORDS) for _ in range(n)]
    s = ' '.join(words)
    r = rng.random()
    if r < 0.08:
        i = rng.randint(0, n - 2)
        words[i] = '*' + words[i] + '*'
        s = ' '.join(words)
    elif r < 0.12:
        i = rng.randint(0, n - 2)
        words[i] = '**' + words[i] + ' ' + words[i + 1] + '**'
        del words[i + 1]
        s = ' '.join(words)
    elif r < 0.15:
        s = '¿' + s + '?'
    elif r < 0.18:
        s = '¡' + s + '!'
    elif r < 0.21:
        s = '«' + s + '»'
    s = s[0].upper() + s[1:]
    if not s.endswith(('?', '!', '»')):
        s += '.'
    return s


def paragraph(rng, target=1000):
    out = []
    size = 0
    while size < target:
        s = sentence(rng)
        out.append(s)
        size += len(s) + 1
    if rng.random() < 0.2:
        return '—' + ' '.join(out)
    return ' '.join(out)


def table(rng, rows):
    cols = rng.randint(3, 6)
    head = '| ' + ' | '.join(rng.choice(WORDS).capitalize() for _ in range(cols)) + ' |'
    sep = '|' + '|'.join('---' for _ in range(cols)) + '|'
    body = []
    for _ in range(rows):
        cells = []
        for _ in range(cols):
            c = ' '.join(rng.choice(WORDS) for _ in range(rng.randint(1, 8)))
            if rng.random() < 0.1:
                c = '**' + c + '**'
            if rng.random() < 0.05:
                c = '[' + c + '](https://example.org/' + rng.choice(WORDS) + ')'
            cells.append(c)
        body.append('| ' + ' | '.join(cells) + ' |')
    return '\n'.join([head, sep] + body)


def prose_doc(rng, size):
    parts = ['---\ntitle: Novela de prueba\nauthor: Enye\n---', '# Capítulo 1']
    chapter = 1
    total = 0
    while total < size:
        r = rng.random()
        if r < 0.03:
            chapter += 1
            p = f'# Capítulo {chapter}'
        elif r < 0.06:
            p = '## ' + sentence(rng).rstrip('.')
        elif r < 0.08:
            p = '> ' + paragraph(rng, 300)
        elif r < 0.09:
            p = '* * *'
        else:
            p = paragraph(rng, rng.randint(400, 1400))
        parts.append(p)
        total += len(p) + 2
    return '\n\n'.join(parts) + '\n'


def tables_doc(rng, size):
    parts = ['# Base de datos de problemas']
    total = 0
    n = 0
    while total < size:
        n += 1
        r = rng.random()
        if r < 0.45:
            p = table(rng, rng.randint(3, 25))
        elif r < 0.55:
            p = f'## Sección {n}'
        elif r < 0.62:
            p = '\n'.join('- ' + sentence(rng) for _ in range(rng.randint(2, 8)))
        elif r < 0.66:
            p = '```python\n' + '\n'.join(f'x{i} = {i} * 2' for i in range(rng.randint(2, 10))) + '\n```'
        else:
            p = paragraph(rng, rng.randint(200, 900))
        parts.append(p)
        total += len(p) + 2
    return '\n\n'.join(parts) + '\n'


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    rng = random.Random(2026)
    docs = {
        'prose35k.md': prose_doc(rng, 35_000),
        'tables140k.md': tables_doc(rng, 140_000),
    }
    mixed = []
    total = 0
    while total < 1_000_000:
        part = prose_doc(rng, 60_000) if len(mixed) % 2 == 0 else tables_doc(rng, 60_000)
        mixed.append(part)
        total += len(part.encode())
    docs['mixed1m.md'] = '\n'.join(mixed)
    for name, text in docs.items():
        with open(os.path.join(out, name), 'w', encoding='utf-8') as f:
            f.write(text)
        print(name, len(text.encode()), 'bytes')


if __name__ == '__main__':
    main()
