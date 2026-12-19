"""Shared helpers for Enye engine tests (in-process, needs a display:
run under xvfb-run). The tests import Enye from an installed prefix
(see tests/run-engine-tests.sh)."""

import os
import sys


def setup_paths():
    prefix = os.environ.get('ENYE_PREFIX')
    if not prefix:
        sys.exit('ENYE_PREFIX is not set (use tests/run-engine-tests.sh)')
    # Never the user's real XDG directories, even when run directly.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from isolation import isolated_env
    if not os.environ.get('XDG_DATA_HOME', '').startswith(('/tmp/', '/var/tmp/')):
        os.environ.update(isolated_env())
    sys.path.insert(0, os.path.join(prefix, 'share', 'enye', 'python'))
    os.environ['GSETTINGS_SCHEMA_DIR'] = os.path.join(prefix, 'share', 'glib-2.0', 'schemas')
    os.environ['GSETTINGS_BACKEND'] = 'memory'
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('GtkSource', '5')
    from gi.repository import Gio
    Gio.Resource._register(Gio.resource_load(
        os.path.join(prefix, 'share', 'enye', 'enye.gresource')))


def make_view():
    """A bare GtkSourceView + MarkupHandler, no application needed."""
    from gi.repository import GtkSource
    from enye.text_view_markup_handler import MarkupHandler
    buffer = GtkSource.Buffer()
    view = GtkSource.View.new_with_buffer(buffer)
    handler = MarkupHandler(view)
    return view, buffer, handler


def drain(handler, ctx=None):
    from gi.repository import GLib
    ctx = ctx or GLib.MainContext.default()
    guard = 0
    while not handler.is_idle():
        ctx.iteration(True)
        guard += 1
        if guard > 1_000_000:
            raise RuntimeError('styling never finished')
    while ctx.pending():
        ctx.iteration(False)


def tag_key_name(key):
    if isinstance(key, tuple):
        return 'margin_indent_{}_{}'.format(key[1], key[2])
    return key


def dump_tags(buffer, handler):
    """{tag name: [(start, end), ...]} for every markup tag in the buffer."""
    result = {}
    for tag in handler._markup_tags:
        it = buffer.get_start_iter()
        ranges = []
        start = 0 if it.starts_tag(tag) else None
        while it.forward_to_tag_toggle(tag):
            off = it.get_offset()
            if start is None:
                start = off
            else:
                ranges.append((start, off))
                start = None
        if start is not None:
            ranges.append((start, buffer.get_char_count()))
        if ranges:
            result[tag.props.name] = ranges
    return result


def buffer_lines(buffer):
    """The buffer's lines (text without terminator) and their start offsets.

    GTK's line structure is not always a function of the text alone: a
    lone "\r" left behind by deleting the "\n" of "\r\n" stays in the
    middle of a line. The engine styles GTK's actual lines, so the
    reference must use them too."""
    lines, starts = [], []
    for ln in range(buffer.get_line_count()):
        _, s = buffer.get_iter_at_line(ln)
        e = s.copy()
        if not e.ends_line():
            e.forward_to_line_end()
        starts.append(s.get_offset())
        lines.append(buffer.get_slice(s, e, True))
    return lines, starts


def reference_tags(text, buffer=None):
    """Expected tag ranges computed from scratch by the pure engine."""
    from enye import markup_engine as engine
    if buffer is not None:
        lines, starts = buffer_lines(buffer)
    else:
        lines = engine.split_lines(text)
        seps = [len(m.group(0)) for m in engine.LINE_SEPARATOR.finditer(text)]
        starts = []
        off = 0
        for i, line in enumerate(lines):
            starts.append(off)
            off += len(line) + (seps[i] if i < len(seps) else 0)
    total = len(text)
    per_line = engine.style_lines(lines)
    intervals = {}
    for i, spans in enumerate(per_line):
        for key, s, e in spans:
            a = starts[i] + s
            if e == engine.EOL:
                b = starts[i + 1] if i + 1 < len(starts) else total
            else:
                b = starts[i] + e
            if b > a:
                intervals.setdefault(tag_key_name(key), []).append((a, b))
    result = {}
    for name, ivs in intervals.items():
        ivs.sort()
        merged = []
        for a, b in ivs:
            if merged and a <= merged[-1][1]:
                if b > merged[-1][1]:
                    merged[-1] = (merged[-1][0], b)
            else:
                merged.append((a, b))
        result[name] = merged
    return result


def diff_tags(got, want, limit=5):
    lines = []
    for name in sorted(set(got) | set(want)):
        g, w = got.get(name, []), want.get(name, [])
        if g != w:
            sg, sw = set(g), set(w)
            lines.append(f'{name}: extra {sorted(sg - sw)[:limit]} missing {sorted(sw - sg)[:limit]}')
    return lines
