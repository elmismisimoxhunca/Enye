#!/usr/bin/env python3
"""Incremental styling must always equal styling from scratch.

* Fixed cases check what is styled (bold, italic, headers, links, code
  blocks, tables, quotes, setext headers, rules, front matter, Spanish).
* Randomized edit sequences (inserts/deletes of characters, newlines and
  Markdown punctuation, multi-line pastes and deletions, undo/redo) run on
  real documents while restyling work is deliberately left half-finished
  between edits. After every batch the buffer's tags must be identical to
  the reference computed from scratch, and to a fresh buffer styled from
  scratch.

Usage: ENYE_PREFIX=... xvfb-run -a python3 test_markup_incremental.py
       [--docs DIR] [--edits N] [--seed S]
"""

import argparse
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

common.setup_paths()

from gi.repository import GLib  # noqa: E402

FAILURES = []


def check(cond, msg):
    if not cond:
        FAILURES.append(msg)
        print('FAIL:', msg, flush=True)


def styled(text, budget=None):
    view, buffer, handler = common.make_view()
    if budget is not None:
        handler.BUDGET_S = budget
    buffer.set_text(text)
    common.drain(handler)
    return view, buffer, handler


def ranges_for(text, name):
    _, buffer, handler = styled(text)
    return common.dump_tags(buffer, handler).get(name, [])


def covered(text, name, start, end):
    return any(a <= start and end <= b for a, b in ranges_for(text, name))


def fixed_cases():
    t = '**hola** mundo'
    check(covered(t, 'bold', 0, 8), 'bold **hola**')
    check(not covered(t, 'bold', 9, 14), 'bold must not cover mundo')
    t = 'Un _ñandú_ y *ágil* «sí» ¿qué? ¡ya!'
    check(covered(t, 'italic', 3, 10), 'italic _ñandú_')
    check(covered(t, 'italic', 13, 19), 'italic *ágil*')
    check(ranges_for('palabra_con_guiones_bajos', 'italic') == [],
          'no italic inside snake_case words')
    t = '***fuerte y cursiva***'
    check(covered(t, 'bold_italic', 0, len(t)), 'bold italic')
    check(covered('~~tachado~~', 'strikethrough', 0, 11), 'strikethrough')
    check(covered('usa `codigo` aqui', 'code_text', 4, 12), 'inline code')
    check(covered('$x^2$', 'code_text', 0, 5), 'inline math')
    t = '# Título\n\ntexto'
    check(covered(t, 'bold', 0, 8), 'ATX header bold')
    check(covered(t, 'margin_indent_-2_0', 0, 8), 'ATX header margin')
    check(covered('### Tres', 'margin_indent_-4_0', 0, 8), 'h3 margin')
    t = 'Título\n======\n\ntexto'
    check(covered(t, 'bold', 0, 6) and covered(t, 'bold', 7, 13), 'setext header')
    t = 'Subtítulo\n---\n'
    check(covered(t, 'bold', 0, 9), 'setext h2')
    t = 'a\n\n---\n\nb'
    check(covered(t, 'center', 3, 6), 'horizontal rule centred')
    t = '> una cita\n> sigue'
    check(covered(t, 'margin_indent_2_-2', 0, 10), 'block quote line 1')
    check(covered(t, 'margin_indent_2_-2', 11, 18), 'block quote line 2')
    t = 'ver [enlace](http://e.org) ya'
    check(covered(t, 'link_color_text', 4, 5) and covered(t, 'link_color_text', 11, 26),
          'link punctuation/url colored')
    check(not covered(t, 'link_color_text', 5, 11), 'link text not colored')
    t = '![img](a.png)'
    check(covered(t, 'gray_text', 0, 2), 'image gray')
    check(covered('<http://e.org>', 'gray_text', 1, 13), 'autolink gray')
    t = 'texto\n```python\nx = 1\n\n**no**\n```\nfin **sí**'
    lines = t.split('\n')
    code_end = len('\n'.join(lines[:6])) + 1
    check(covered(t, 'code_block', 6, code_end), 'fenced code block incl. empty line')
    check(not covered(t, 'bold', 23, 29), 'no bold inside code block')
    check(covered(t, 'bold', code_end + 4, code_end + 10), 'bold after code block')
    t = '~~~\ncode\n~~~'
    check(covered(t, 'code_block', 0, len(t)), 'tilde fence')
    t = '---\ntitle: *x*\n---\n\n# H'
    check(ranges_for(t, 'italic') == [], 'front matter not styled')
    check(covered(t, 'bold', 20, 23), 'header after front matter')
    t = 'x\n\n+-----+-----+\n| a   | b   |\n+-----+-----+\n'
    check(covered(t, 'wrap_none', 3, 16) and covered(t, 'wrap_none', 31, 44), 'grid table')
    t = '$$\nE = mc^2\n$$'
    check(covered(t, 'code_text', 0, len(t) - 0) or
          (covered(t, 'code_text', 0, 2) and covered(t, 'code_text', 3, 11)), 'display math')
    t = '| a | b |\n|---|---|\n| 1 | **2** |'
    check(covered(t, 'bold', 26, 31), 'bold inside pipe table')
    t = '- uno\n- dos\n1. tres'
    check(common.dump_tags(*styled(t)[1:]) == {}, 'lists are not styled (as in Apostrophe)')
    # CRLF and lone CR documents
    t = '# A\r\n**b**\rc'
    _, buffer, handler = styled(t)
    check(common.dump_tags(buffer, handler) == common.reference_tags(t), 'CRLF/CR line ends')
    # Edits whose effect is on the line *above* (styling looks one line ahead)
    def edited(text, *steps):
        _, buffer, handler = styled(text)
        for kind, a, b in steps:
            if kind == 'ins':
                buffer.insert(buffer.get_iter_at_offset(a), b)
            else:
                buffer.delete(buffer.get_iter_at_offset(a), buffer.get_iter_at_offset(b))
            common.drain(handler)
        now = buffer.get_text(*buffer.get_bounds(), True)
        return common.dump_tags(buffer, handler) == common.reference_tags(now, buffer), now
    ok, now = edited('Título\nx\n\nfin', ('del', 7, 8), ('ins', 7, '---'))
    check(ok and now == 'Título\n---\n\nfin', 'typing an underline makes the line above a header')
    ok, _ = edited('Título\n\nfin', ('ins', 7, '==='))
    check(ok, 'inserting an underline line below a paragraph')
    ok, _ = edited('Título\n---\n\nfin', ('ins', 7, 'x'))
    check(ok, 'breaking an underline turns the header back into text')
    ok, _ = edited('a\n\n---\n\nb', ('ins', 7, 'texto'))
    check(ok, 'text right after a rule turns it into a setext underline/no rule')
    ok, _ = edited('a\n\n---\nb', ('ins', 7, '\n'))
    check(ok, 'a blank line after --- makes it a rule')
    # A paused task must not resume with a stale state after a newer task
    # restyled across its line (fuzz seed 77020: '~~' / '- ' / '- ').
    view, buffer, handler = common.make_view()
    handler.BUDGET_S = 0.0           # pause after every unit
    buffer.set_text('~~\nxxxx\nyyyy')
    common.drain(handler)
    buffer.insert(buffer.get_iter_at_offset(4), 'zz')   # edit line 1: task from line 0
    ctx = GLib.MainContext.default()
    ctx.iteration(False)                                 # one unit, pauses at line 1
    start = buffer.get_iter_at_line(2)[1]
    end = start.copy(); end.forward_to_line_end()
    buffer.delete(start, end); buffer.insert(start, '- ')
    start = buffer.get_iter_at_line(1)[1]
    end = start.copy(); end.forward_to_line_end()
    buffer.delete(start, end); buffer.insert(start, '- ')
    ctx.iteration(False)
    common.drain(handler)
    now = buffer.get_text(*buffer.get_bounds(), True)
    check(now == '~~\n- \n- ' and
          common.dump_tags(buffer, handler) == common.reference_tags(now, buffer),
          'paused task resumes from the newest styling (setext - / - case)')
    print(f'fixed cases: {"OK" if not FAILURES else f"{len(FAILURES)} failures"}', flush=True)


SNIPPETS = ['**', '__', '_', '*', '`', '```', '~~~', '~~', '#', '# ', '## ', '> ',
            '|', '| a |', '---', '===', '-', '- ', '1. ', '$$', '$', '\n', '\n', '\n',
            '\n\n', 'a', 'ñ', 'á', '¿', '¡', '«', '»', ' ', 'hola mundo ', 'Él dijo: ',
            '[enlace](http://x.org)', '![img](a.png)', '<http://a.b>', '\r\n', '+-----+',
            '***', '\t', 'x' * 30]


class Fuzzer:
    def __init__(self, text, seed, budget):
        self.rng = random.Random(seed)
        self.view, self.buffer, self.handler = common.make_view()
        self.handler.BUDGET_S = budget
        self.buffer.set_text(text)
        common.drain(self.handler)
        self.ctx = GLib.MainContext.default()

    def offset(self):
        return self.rng.randint(0, self.buffer.get_char_count())

    def edit(self):
        rng, buffer = self.rng, self.buffer
        op = rng.random()
        buffer.begin_user_action()
        try:
            if op < 0.45:
                text = rng.choice(SNIPPETS)
                buffer.insert(buffer.get_iter_at_offset(self.offset()), text)
                return 'insert'
            if op < 0.55:
                full = buffer.get_text(*buffer.get_bounds(), True)
                a = rng.randint(0, max(0, len(full) - 1))
                chunk = full[a:a + rng.randint(1, 3000)]
                buffer.insert(buffer.get_iter_at_offset(self.offset()), chunk)
                return 'paste'
            if op < 0.8:
                n = buffer.get_char_count()
                if n == 0:
                    return 'noop'
                a = rng.randint(0, n - 1)
                length = rng.randint(1, 3) if rng.random() < 0.6 else rng.randint(1, 3000)
                buffer.delete(buffer.get_iter_at_offset(a),
                              buffer.get_iter_at_offset(min(n, a + length)))
                return 'delete'
            if op < 0.84:
                # Edit at a line start / replace a whole line: creates and
                # breaks setext underlines, rules and blank lines, whose
                # effect is on the line above.
                line = rng.randrange(buffer.get_line_count())
                _, start = buffer.get_iter_at_line(line)
                if rng.random() < 0.5:
                    buffer.insert(start, rng.choice(['---', '===', '-', '=', '\n', '---\n', 'x', '***']))
                else:
                    end = start.copy()
                    if not end.ends_line():
                        end.forward_to_line_end()
                    buffer.delete(start, end)
                    buffer.insert(start, rng.choice(['', '---', '===', '- ', 'texto', '***']))
                return 'line'
            if op < 0.87:
                # newline in the middle of a line, then type after it
                it = buffer.get_iter_at_offset(self.offset())
                buffer.insert(it, '\n' + rng.choice(SNIPPETS))
                return 'split'
        finally:
            buffer.end_user_action()
        if op < 0.93:
            if buffer.get_can_undo():
                buffer.undo()
            return 'undo'
        if buffer.get_can_redo():
            buffer.redo()
        return 'redo'

    def partial_work(self):
        for _ in range(self.rng.randint(0, 3)):
            self.ctx.iteration(False)

    def verify(self, label):
        common.drain(self.handler)
        text = self.buffer.get_text(*self.buffer.get_bounds(), True)
        got = common.dump_tags(self.buffer, self.handler)
        want = common.reference_tags(text, self.buffer)
        ok = got == want
        if not ok:
            check(False, f'{label}: incremental != reference: ' + '; '.join(common.diff_tags(got, want)))
        check(len(self.handler.states) == self.buffer.get_line_count(),
              f'{label}: line cache length {len(self.handler.states)} != {self.buffer.get_line_count()}')
        return ok, text, got


def fuzz_doc(path, edits, seed, budget):
    text = open(path, encoding='utf-8').read()
    name = os.path.basename(path)
    fz = Fuzzer(text, seed, budget)
    done = 0
    batches = 0
    mismatches = 0
    t0 = time.perf_counter()
    ops = {}
    while done < edits:
        batch = fz.rng.randint(1, 4)
        for _ in range(batch):
            op = fz.edit()
            ops[op] = ops.get(op, 0) + 1
            done += 1
            fz.partial_work()
        batches += 1
        ok, _, _ = fz.verify(f'{name} seed {seed} after {done} edits')
        if not ok:
            mismatches += 1
            if mismatches > 3:
                break
    ok, final_text, got = fz.verify(f'{name} final')
    _, buffer, handler = styled(final_text)
    fresh = common.dump_tags(buffer, handler)
    if '\r' in final_text or '\u2029' in final_text:
        # A fresh buffer may split lines differently (see buffer_lines).
        pass
    else:
        check(fresh == got, f'{name}: incremental != fresh GTK buffer: ' + '; '.join(common.diff_tags(got, fresh)))
    print(f'{name} seed={seed} budget={budget}: {done} edits in {batches} batches '
          f'{dict(sorted(ops.items()))}, mismatches={mismatches}, resyncs={fz.handler.stats["resyncs"]}, '
          f'{time.perf_counter() - t0:.1f}s', flush=True)
    return mismatches


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--docs', default=os.path.join(os.path.dirname(__file__), '..', 'data'))
    ap.add_argument('--edits', type=int, default=300)
    ap.add_argument('--seed', type=int, default=1)
    args = ap.parse_args()
    fixed_cases()
    docs = sorted(os.path.join(args.docs, f) for f in os.listdir(args.docs) if f.endswith('.md'))
    for i, path in enumerate(docs):
        for j, budget in enumerate((0.0, 0.004)):
            fuzz_doc(path, args.edits, args.seed * 1000 + i * 10 + j, budget)
    if FAILURES:
        print(f'\n{len(FAILURES)} FAILURES', flush=True)
        sys.exit(1)
    print('\nALL OK', flush=True)


if __name__ == '__main__':
    main()
