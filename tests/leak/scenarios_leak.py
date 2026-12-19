"""Leak/CPU-creep diagnostics (run inside the editor process).

``diag_session`` runs the same mixed workload as
``enye_harness.scenarios.mixed_session`` and, every ``diag_every`` seconds,
records a snapshot of: RSS and malloc arena use, Python object counts by
type, Enye container sizes, GLib sources alive, text marks and tags,
per-thread CPU, and (``tracemalloc: True``) the top allocation sites.
"""

import collections
import ctypes
import gc
import os
import sys
import time
import tracemalloc

from enye_harness.scenarios import _text


class _Mallinfo2(ctypes.Structure):
    _fields_ = [(n, ctypes.c_size_t) for n in (
        "arena", "ordblks", "smblks", "hblks", "hblkhd", "usmblks",
        "fsmblks", "uordblks", "fordblks", "keepcost")]


_libc = ctypes.CDLL("libc.so.6")
_libc.mallinfo2.restype = _Mallinfo2


def mallinfo():
    m = _libc.mallinfo2()
    return {"arena_kb": m.arena // 1024, "inuse_kb": m.uordblks // 1024,
            "free_kb": m.fordblks // 1024, "mmap_kb": m.hblkhd // 1024}


def rss_kb():
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("RssAnon:"):
                anon = int(line.split()[1])
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1])
    return rss, anon


def thread_cpu():
    import threading
    pynames = {t.native_id: t.name for t in threading.enumerate()}
    out = {}
    tick = os.sysconf("SC_CLK_TCK")
    for tid in os.listdir("/proc/self/task"):
        try:
            with open(f"/proc/self/task/{tid}/comm") as f:
                name = f.read().strip()
            with open(f"/proc/self/task/{tid}/stat") as f:
                st = f.read().rsplit(")", 1)[1].split()
            cpu = (int(st[11]) + int(st[12])) / tick
        except OSError:
            continue
        key = name if tid != str(os.getpid()) else "MAIN"
        key = pynames.get(int(tid), key) if key != "MAIN" else key
        out[key] = round(out.get(key, 0) + cpu, 2)
    return out


class SourceCounter:
    """Counts GLib sources alive in the default context by probing ids."""

    def __init__(self, GLib):
        self.GLib = GLib
        self.live = set()
        self.scanned = 0

    def count(self):
        GLib = self.GLib
        ctx = GLib.MainContext.default()
        top = GLib.idle_add(lambda: False)
        GLib.source_remove(top)
        for i in range(self.scanned + 1, top):
            if ctx.find_source_by_id(i) is not None:
                self.live.add(i)
        self.scanned = top
        self.live = {i for i in self.live if ctx.find_source_by_id(i) is not None}
        names = collections.Counter()
        for i in self.live:
            src = ctx.find_source_by_id(i)
            names[(src.get_name() or "?") if src else "gone"] += 1
        return len(self.live), dict(names.most_common(12)), top


def children_mem():
    """{comm: (count, rss_mb, cpu_s)} of all descendants."""
    out = {}
    tick = os.sysconf("SC_CLK_TCK")
    todo = [os.getpid()]
    seen = set()
    while todo:
        pid = todo.pop()
        try:
            for tid in os.listdir(f"/proc/{pid}/task"):
                with open(f"/proc/{pid}/task/{tid}/children") as f:
                    todo += [int(c) for c in f.read().split()]
        except OSError:
            continue
        if pid == os.getpid() or pid in seen:
            continue
        seen.add(pid)
        try:
            with open(f"/proc/{pid}/comm") as f:
                comm = f.read().strip()
            with open(f"/proc/{pid}/stat") as f:
                st = f.read().rsplit(")", 1)[1].split()
            rss = int(st[21]) * os.sysconf("SC_PAGE_SIZE") // 1024 // 1024
            cpu = (int(st[11]) + int(st[12])) / tick
        except OSError:
            continue
        n, r, c = out.get(comm, (0, 0, 0))
        out[comm] = (n + 1, r + rss, round(c + cpu, 2))
    return out


def count_marks(buffer):
    it = buffer.get_start_iter()
    n = len(it.get_marks())
    anon = 0
    while it.forward_char():
        marks = it.get_marks()
        if marks:
            n += len(marks)
            anon += sum(1 for m in marks if m.get_name() is None)
    marks = buffer.get_end_iter().get_marks()
    return n, anon


def enye_containers():
    """len() of every list/dict/set/deque attribute of Enye objects."""
    out = {}
    for obj in gc.get_objects():
        mod = getattr(type(obj), "__module__", "") or ""
        if not mod.startswith("enye"):
            continue
        try:
            attrs = vars(obj)
        except TypeError:
            continue
        for k, v in attrs.items():
            if isinstance(v, (list, dict, set, collections.deque, tuple, str, bytes)):
                key = f"{type(obj).__name__}.{k}"
                out[key] = out.get(key, 0) + len(v)
    return out


def type_counts():
    c = collections.Counter(type(o).__name__ for o in gc.get_objects())
    return c


class Diag:
    def __init__(self, s):
        self.s = s
        self.sources = SourceCounter(s.GLib)
        self.snaps = []
        self.t0 = time.perf_counter()
        self.first_types = None
        self.first_cont = None
        self.frames = collections.Counter()
        fc = s.window.get_frame_clock()
        if fc is not None:
            for sig in ("after-paint", "layout", "update"):
                fc.connect(sig, lambda *_a, sig=sig: self.frames.__setitem__(sig, self.frames[sig] + 1))
        if s.params.get("profile_main"):
            import cProfile
            self.prof = cProfile.Profile()
            self.prof.enable()
        else:
            self.prof = None
        self.tm = s.params.get("tracemalloc", False)
        if self.tm:
            tracemalloc.start(s.params.get("tm_frames", 8))
            self.tm_first = None

    def snap(self, label=""):
        s = self.s
        t = round(time.perf_counter() - self.t0, 1)
        gc.collect()
        rss, anon = rss_kb()
        types = type_counts()
        cont = enye_containers()
        nsrc, srcnames, top = self.sources.count()
        # TextIter.get_marks() leaks 48 bytes per empty result in PyGObject
        # 3.50 (see the report): count marks only when asked to.
        marks, anon_marks = (count_marks(s.buffer) if s.params.get("count_marks")
                             else (-1, -1))
        snap = {
            "t": t, "label": label, "rss_kb": rss, "anon_kb": anon,
            "malloc": mallinfo(), "py_objects": sum(types.values()),
            "gc_garbage": len(gc.garbage),
            "sources": nsrc, "source_names": srcnames, "max_source_id": top,
            "marks": marks, "anon_marks": anon_marks,
            "tags": s.buffer.get_tag_table().get_size(),
            "chars": s.buffer.get_char_count(), "lines": s.buffer.get_line_count(),
            "threads": thread_cpu(),
            "can_undo": s.buffer.get_can_undo(),
            "frames": dict(self.frames),
            "children": children_mem(),
        }
        if s.params.get("extra"):
            try:
                snap["extra"] = eval(s.params["extra"], {"s": s})
            except Exception as e:  # noqa: BLE001
                snap["extra"] = repr(e)
        if self.prof is not None:
            import pstats, io
            self.prof.disable()
            st = pstats.Stats(self.prof)
            rows = sorted(st.stats.items(), key=lambda kv: -kv[1][2])[:12]
            snap["profile"] = [(f"{k[0].split('/')[-1]}:{k[1]}:{k[2]}", v[1], round(v[2], 3), round(v[3], 3))
                               for k, v in rows]
            self.prof = __import__("cProfile").Profile()
            self.prof.enable()
        self.frames.clear()
        if self.first_types is None:
            self.first_types, self.first_cont = types, cont
        else:
            d = {k: types[k] - self.first_types.get(k, 0) for k in types}
            snap["type_growth"] = dict(sorted(((k, v) for k, v in d.items() if v),
                                              key=lambda kv: -abs(kv[1]))[:25])
            dc = {k: (self.first_cont.get(k, 0), v) for k, v in cont.items()
                  if v != self.first_cont.get(k, 0)}
            snap["container_growth"] = dict(sorted(dc.items(),
                                                   key=lambda kv: -abs(kv[1][1] - kv[1][0]))[:40])
        if self.tm:
            cur = tracemalloc.take_snapshot().filter_traces(
                [tracemalloc.Filter(False, tracemalloc.__file__)])
            snap["tm_total_kb"] = sum(st.size for st in cur.statistics("filename")) // 1024
            if self.tm_first is None:
                self.tm_first = cur
            else:
                stats = cur.compare_to(self.tm_first, "traceback")[:15]
                snap["tm_top"] = [{"kb": round(st.size_diff / 1024, 1), "n": st.count_diff,
                                   "where": [f"{fr.filename.split('/')[-1]}:{fr.lineno}"
                                             for fr in st.traceback][-6:]}
                                  for st in stats]
        snap["diag_s"] = round(time.perf_counter() - self.t0 - t, 2)
        self.snaps.append(snap)
        s.emit(event="diag", **{k: snap[k] for k in ("t", "rss_kb", "py_objects", "sources",
                                                     "marks", "tags")})
        return snap


def _workload_step(s, rng, preview):
    what = rng.random()
    if what < 0.45:
        yield from s.type(_text(rng.randint(40, 200)), cps=rng.choice([10, 20, 40]),
                          where=rng.choice([None, None, "middle", "end", rng.random()]),
                          label="session_type")
    elif what < 0.60:
        yield from s.backspace(rng.randint(5, 40), cps=33, label="session_backspace")
    elif what < 0.70:
        yield from s.jumps(rng.randint(5, 30), rate=20, label="session_jump")
    elif what < 0.80:
        yield from s.scrolls(rng.randint(20, 100), rate=30, label="session_scroll")
    elif what < 0.85:
        yield from s.paste(_text(rng.randint(1000, 20000)), label="session_paste")
        yield from s.wait(1)
        yield from s.undo(label="session_undo")
    elif what < 0.90 and preview:
        yield from s.toggle_preview(label="session_preview")
        yield from s.wait(2)
    else:
        yield from s.wait(rng.uniform(1, 5))


def diag_session(s):
    """params: minutes, preview, diag_every (s), tracemalloc, spellcheck,
    only (restrict the workload to one action kind: type, backspace,
    jumps, scroll, paste, preview, idle)."""
    p = s.params
    minutes = p.get("minutes", 5)
    preview = p.get("preview", False)
    every = p.get("diag_every", 30)
    only = p.get("only")
    if "spellcheck" in p:
        from enye.settings import Settings
        Settings.new().set_boolean("spellcheck", bool(p["spellcheck"]))
    if p.get("quiet_harness"):
        pr = s._agent.probes
        pr.stall_ms = 1e9
        pr.hang_s = 1e9
        if pr._source:
            s.GLib.source_remove(pr._source)
            pr._source = None
    if p.get("exec"):
        exec(p["exec"], {"s": s})
    if p.get("unmap"):
        s.window.set_visible(False)
    if "undo_levels" in p:
        s.buffer.set_max_undo_levels(p["undo_levels"])
    s.record("max_undo_levels", s.buffer.get_max_undo_levels())
    d = Diag(s)
    d.snap("start")
    rng = s.rng
    t_end = time.perf_counter() + minutes * 60
    next_diag = time.perf_counter() + every
    while time.perf_counter() < t_end:
        if only is None:
            yield from _workload_step(s, rng, preview)
        elif only == "type":
            yield from s.type(_text(rng.randint(40, 200)), cps=20,
                              where=rng.choice([None, "middle", rng.random()]),
                              label="session_type")
        elif only == "backspace":
            yield from s.type(_text(30), cps=40, label="session_type")
            yield from s.backspace(30, cps=33, label="session_backspace")
        elif only == "jumps":
            yield from s.jumps(30, rate=20, label="session_jump")
        elif only == "scroll":
            yield from s.scrolls(60, rate=30, label="session_scroll")
        elif only == "paste":
            yield from s.paste(_text(rng.randint(1000, 20000)), label="session_paste")
            yield from s.wait(1)
            yield from s.undo(label="session_undo")
        elif only == "preview":
            yield from s.toggle_preview(label="session_preview")
            yield from s.wait(2)
        elif only == "preview_typing":
            if not s.window.props.preview:
                yield from s.toggle_preview(True)
            yield from s.type(_text(80), cps=20, label="session_type")
            yield from s.wait(1.5)
        elif only == "idle":
            yield from s.wait(5)
        if time.perf_counter() >= next_diag:
            d.snap(only or "mixed")
            next_diag = time.perf_counter() + every
    if s.window.props.preview:
        yield from s.toggle_preview(False)
        yield from s.wait(2)
    d.snap("end")
    s.record("snaps", d.snaps)


def para_cost(s):
    """Per-keystroke main-thread cost as a function of the length of the
    paragraph being typed into (params: lengths, spellcheck, preview)."""
    p = s.params
    if "spellcheck" in p:
        from enye.settings import Settings
        Settings.new().set_boolean("spellcheck", bool(p["spellcheck"]))
    if p.get("preview"):
        yield from s.toggle_preview(True)
        yield from s.wait(4)
    out = {}
    for n in p.get("lengths", [300, 1000, 3000, 10000, 20000]):
        s.place("end")
        yield from s.type("\n\n", cps=20, label="nl")
        s.buffer.insert(s.buffer.get_end_iter(), _text(n))
        yield from s.settle(500, timeout=30)
        off = s.char_count - n // 2
        label = f"para{n}"
        prof = None
        if p.get("profile"):
            import cProfile
            prof = cProfile.Profile()
            prof.enable()
        yield from s.type(_text(80), cps=20, where=off, label=label)
        if prof is not None:
            import pstats
            prof.disable()
            st = pstats.Stats(prof)
            rows = sorted(st.stats.items(), key=lambda kv: -kv[1][3])
            rows = [(f"{k[0].split('/')[-1]}:{k[1]}:{k[2]}", v[1], round(v[2], 3), round(v[3], 3))
                    for k, v in rows if "enye/" in k[0] or "gi/" in k[0] or k[0] == "~"][:25]
            s.record(f"profile{n}", rows)
        yield from s.settle(500, timeout=30)
    s.record("lengths", p.get("lengths"))


def _window_count(s):
    from enye.main_window import MainWindow
    alive = [o for o in gc.get_objects() if isinstance(o, MainWindow)]
    return len(alive), len(s.app.get_windows())


def open_close(s):
    """Open params['n'] documents one after another, each in a new window
    that is then closed (mode 'windows'), or all in the same window
    (mode 'same'). Diagnostics every params['every'] documents."""
    import shutil
    from gi.repository import Gio
    p = s.params
    n = p.get("n", 50)
    mode = p.get("mode", "windows")
    every = p.get("every", 10)
    if "spellcheck" in p:
        from enye.settings import Settings
        Settings.new().set_boolean("spellcheck", bool(p["spellcheck"]))
    d = Diag(s)
    d.snap("start")
    counts = []
    src = s.doc_path
    first_window = s.window
    for i in range(n):
        path = os.path.join(s.workdir, f"doc{i:03d}.md")
        shutil.copy(src, path)
        gfile = Gio.File.new_for_path(path)
        if mode == "same":
            first_window.load_file(gfile)
            yield from s.until(lambda: first_window.current.gfile is gfile
                               and first_window.textview.get_buffer().get_char_count() > 0
                               and not first_window.did_change, timeout=30)
            yield from s.settle(300, timeout=20)
            if p.get("type"):
                b = first_window.textview.get_buffer()
                b.insert(b.get_end_iter(), "Hola ñandú. ")
                yield 0.5
                first_window.did_change = False
        else:
            before = set(s.app.get_windows())
            s.app.open([gfile], "")
            yield from s.until(lambda: len(set(s.app.get_windows()) - before) > 0, timeout=30)
            win = next(iter(set(s.app.get_windows()) - before))
            yield from s.until(lambda: win.textview.get_buffer().get_char_count() > 0, timeout=30)
            yield from s.settle(300, timeout=20)
            if p.get("type"):
                b = win.textview.get_buffer()
                b.insert(b.get_end_iter(), "Hola ñandú. ")
                yield 0.5
            if p.get("preview"):
                win.set_property("preview", True)
                yield 3
                win.set_property("preview", False)
                yield 0.5
            win.did_change = False
            win.close()
            yield from s.until(lambda: win not in s.app.get_windows(), timeout=30)
            if p.get("post_close"):
                exec(p["post_close"], {"s": s, "win": win, "gc": gc})
            del win
            yield 0.3
        if (i + 1) % every == 0:
            yield from s.settle(500, timeout=20)
            snap = d.snap(f"doc{i + 1}")
            snap["windows"] = _window_count(s)
    s.record("snaps", d.snaps)


def toggle_many(s):
    """Toggle the preview params['n'] times (on, wait for it, off)."""
    p = s.params
    n = p.get("n", 100)
    every = p.get("every", 20)
    d = Diag(s)
    d.snap("start")
    ph = s.window.preview_handler
    for i in range(n):
        yield from s.toggle_preview(True, label="toggle_on")
        yield from s.until(lambda: ph.shown or i > 10**9, timeout=30)
        yield p.get("on_s", 1.0)
        yield from s.toggle_preview(False, label="toggle_off")
        yield p.get("off_s", 0.5)
        if (i + 1) % every == 0:
            yield from s.settle(500, timeout=20)
            snap = d.snap(f"toggle{i + 1}")
            snap["web_views"] = sum(1 for o in gc.get_objects()
                                    if type(o).__name__ in ("PreviewWebView", "WebView"))
    s.record("snaps", d.snaps)


def _describe(o):
    t = type(o).__name__
    if isinstance(o, dict):
        keys = list(o.keys())[:6]
        return f"dict{keys}"
    if isinstance(o, (list, tuple, set)):
        return f"{t}(len={len(o)})"
    if t == "cell":
        return "cell"
    if t in ("function", "method"):
        return f"{t} {getattr(o, '__qualname__', '')}"
    return f"{t}@{getattr(type(o), '__module__', '')}"


def referrer_chains(target, max_depth=7, max_chains=12):
    """Paths of referrers from module-level/long-lived roots to target."""
    import types
    ignore = {id(target)}
    chains = []
    frontier = [(target, [])]
    seen = {id(target)}
    for _depth in range(max_depth):
        nxt = []
        for obj, path in frontier:
            for r in gc.get_referrers(obj):
                if isinstance(r, types.FrameType) or id(r) in seen:
                    continue
                if r is frontier or r is nxt or r is chains:
                    continue
                seen.add(id(r))
                p = path + [_describe(r)]
                if isinstance(r, types.ModuleType) or (isinstance(r, dict) and "__name__" in r and "__builtins__" in r):
                    chains.append(p)
                    continue
                nxt.append((r, p))
        frontier = nxt
        if len(chains) >= max_chains or not frontier:
            break
    return chains, [p for _o, p in frontier[:40]]


def why_alive(s):
    """Open a document in a new window, close it, and report what keeps
    the closed window alive."""
    import shutil
    import weakref
    from gi.repository import Gio
    from enye.main_window import MainWindow
    if s.params.get("refwatch"):
        import ctypes as _c
        lib = _c.CDLL(None)
        lib.refwatch_start(s.params.get("refwatch_type", "MainWindow").encode(),
                           s.params["refwatch"].encode(), 1)
    path = os.path.join(s.workdir, "doc-x.md")
    shutil.copy(s.doc_path, path)
    gfile = Gio.File.new_for_path(path)
    created = {}
    GLib = s.GLib
    originals = {}
    for fname in ("timeout_add", "timeout_add_seconds", "idle_add"):
        orig_f = getattr(GLib, fname)
        originals[fname] = orig_f

        def make(orig_f, fname):
            def f(*a, **k):
                sid = orig_f(*a, **k)
                cb = next((x for x in a if callable(x)), None)
                created[sid] = (fname, getattr(cb, "__qualname__", repr(cb))[:60])
                return sid
            return f
        setattr(GLib, fname, make(orig_f, fname))
    before = set(s.app.get_windows())
    s.app.open([gfile], "")
    yield from s.until(lambda: len(set(s.app.get_windows()) - before) > 0, timeout=30)
    win = next(iter(set(s.app.get_windows()) - before))
    yield from s.until(lambda: win.textview.get_buffer().get_char_count() > 0, timeout=30)
    yield from s.settle(300, timeout=20)
    if s.params.get("preview"):
        win.set_property("preview", True)
        yield 3
        win.set_property("preview", False)
        yield 1
    win.did_change = False
    ref = weakref.ref(win)
    descendants = []
    if s.params.get("scorch_tree"):
        def walk(wd):
            descendants.append(wd)
            ctl = wd.observe_controllers()
            for i in range(ctl.get_n_items()):
                descendants.append(ctl.get_item(i))
            c = wd.get_first_child()
            while c is not None:
                walk(c)
                c = c.get_next_sibling()
        walk(win)
        descendants.append(win.textview.get_buffer())
    events = []
    win.connect("destroy", lambda *_: events.append("destroy"))
    rec = win.recovery
    orig_shutdown = rec.shutdown
    def shutdown(*a, **k):
        events.append("recovery.shutdown (do_dispose)")
        return orig_shutdown(*a, **k)
    rec.shutdown = shutdown
    win.connect("unrealize", lambda *_: events.append("unrealize"))
    win.close()
    events.append(("after close child", repr(win.get_child())[:40], win.get_realized()))
    s.record("close_events", events)
    del win
    if descendants:
        from gi.repository import GObject as _GO
        for o in descendants:
            _GO.signal_handlers_destroy(o)
        wd = ref()
        if wd is not None:
            for name in wd.list_actions():
                wd.remove_action(name)
            del wd
        s.record("tree_scorched", len(descendants))
        descendants.clear()
    if s.params.get("post_close"):
        wd = ref()
        exec(s.params["post_close"], {"s": s, "w": wd, "gc": gc})
        del wd
    yield 2
    gc.collect()
    yield 1
    gc.collect()
    w = ref()
    s.record("alive", w is not None)
    if w is None:
        return
    s.record("refcount", sys.getrefcount(w))
    for fname, orig_f in originals.items():
        setattr(GLib, fname, orig_f)
    ctx = GLib.MainContext.default()
    s.record("live_py_sources", [v for k, v in created.items() if ctx.find_source_by_id(k) is not None])
    if s.params.get("quick"):
        s.record("win_gref", w.__grefcount__)
        s.record("tv_gref", w.textview.__grefcount__ if "textview" in vars(w) else None)
        s.record("direct", [_describe(r) for r in gc.get_referrers(w) if type(r).__name__ != "frame"])
        return
    roots, frontier = referrer_chains(w)
    s.record("roots", roots)
    s.record("frontier", frontier)
    direct = [_describe(r) for r in gc.get_referrers(w) if type(r).__name__ != "frame"]
    s.record("direct", direct)
    meth_refs = {}
    for r in gc.get_referrers(w):
        if type(r).__name__ == "method":
            meth_refs[r.__func__.__name__] = (sys.getrefcount(r) - 2,
                                             [_describe(x) for x in gc.get_referrers(r)
                                              if type(x).__name__ != "frame"][:4])
    s.record("method_refs", meth_refs)
    tup = []
    for r in gc.get_referrers(w):
        if type(r) is tuple:
            tup.append(([_describe(x) for x in r],
                        [(_describe(x), [_describe(y) for y in gc.get_referrers(x) if type(y).__name__ != "frame"][:3])
                         for x in gc.get_referrers(r) if type(x).__name__ != "frame"][:4]))
    for r in gc.get_referrers(w):
        if type(r).__name__ == "method" and r.__func__.__name__ == "new_document":
            for t in gc.get_referrers(r):
                if type(t) is tuple:
                    tup.append(("NEWDOC", [_describe(x) for x in t],
                                [(_describe(x), [_describe(y) for y in gc.get_referrers(x) if type(y).__name__ != "frame"][:3])
                                 for x in gc.get_referrers(t) if type(x).__name__ != "frame"][:4]))
    s.record("tuples", tup)
    # Which Enye objects of this window are alive, and their referrers
    info = {}
    for name in ("textview", "preview_handler", "editor", "recovery", "panels", "headerbar"):
        obj = getattr(w, name, None)
        if obj is not None:
            info[name] = [_describe(r) for r in gc.get_referrers(obj) if type(r).__name__ != "frame"][:15]
    s.record("members", info)
    s.record("grefs", {k: (type(v).__name__, v.__grefcount__) for k, v in vars(w).items()
                       if hasattr(v, "__grefcount__")})
    s.record("win_gref", w.__grefcount__)
    tl = s.Gtk.Window.get_toplevels()
    s.record("in_toplevels", any(tl.get_item(i) is w for i in range(tl.get_n_items())))
    s.record("n_toplevels", tl.get_n_items())
    s.record("child", repr(w.get_child()))
    s.record("realized", w.get_realized())
    # Everything reachable from the window (Python references only).
    import types as _t
    sub = {}
    stack = [w]
    while stack:
        o = stack.pop()
        if id(o) in sub or isinstance(o, (_t.ModuleType, type, _t.FrameType, _t.FunctionType,
                                           _t.CodeType, _t.BuiltinFunctionType, str, int, float)):
            continue
        if isinstance(o, dict) and ("__loader__" in o or "__builtins__" in o):
            continue
        sub[id(o)] = o
        stack.extend(gc.get_referents(o))
    s.record("subtree_size", len(sub))
    ext = {}
    for o in list(sub.values()):
        if isinstance(o, (str, int, float, bytes, tuple)) and not isinstance(o, tuple):
            continue
        outside = [r for r in gc.get_referrers(o)
                   if id(r) not in sub and not isinstance(r, _t.FrameType)
                   and r is not sub and r is not stack]
        outside = [r for r in outside if not (isinstance(r, list) and r is ext)]
        if outside:
            key = _describe(o)
            ext.setdefault(key, set()).update(_describe(r) for r in outside[:5])
    s.record("external_referrers", {k: sorted(v)[:6] for k, v in list(ext.items())[:60]})
    gobjs = {}
    for o in sub.values():
        try:
            g = getattr(o, "__grefcount__", None)
        except TypeError:
            continue
        if isinstance(g, int) and g > 1:
            par = None
            try:
                par = o.get_parent() if hasattr(o, "get_parent") else None
            except Exception:  # noqa: BLE001
                par = "?"
            gobjs[f"{type(o).__name__}@{id(o):x}"] = (g, type(par).__name__ if par is not None else None,
                                                      id(par) in sub if par is not None else None)
    s.record("gobjects_refd", gobjs)
    if s.params.get("scorch"):
        from gi.repository import GObject as _GO
        n = 0
        for o in list(sub.values()):
            if isinstance(o, _GO.Object):
                try:
                    _GO.signal_handlers_destroy(o)
                    n += 1
                except Exception:  # noqa: BLE001
                    pass
        s.record("scorched", n)
        del o
        sub.clear()
        del w
        gc.collect()
        yield 1
        gc.collect()
        s.record("alive_after_scorch", ref() is not None)
        w = ref()
        if w is not None:
            s.record("grefs_after_scorch", w.__grefcount__)
            s.record("direct_after_scorch", [_describe(r) for r in gc.get_referrers(w) if type(r).__name__ != "frame"])
    if s.params.get("clear_dict"):
        w.__dict__.clear()
        del w
        gc.collect()
        yield 1
        gc.collect()
        s.record("alive_after_clear", ref() is not None)


def plain_window(s):
    """Is a plain Adw.ApplicationWindow freed after destroy + run_dispose?"""
    import weakref
    from gi.repository import Adw, Gtk
    out = {}
    for kind in s.params.get("kinds", ["gtk", "adw", "adw_sub", "adw_textview"]):
        if kind == "gtk":
            w = Gtk.ApplicationWindow(application=s.app)
        elif kind == "adw":
            w = Adw.ApplicationWindow(application=s.app)
        elif kind == "adw_sub":
            class Sub(Adw.ApplicationWindow):
                pass
            w = Sub(application=s.app)
            w.foo = 1
            w.connect("notify::title", lambda *a: w.foo)
        else:
            w = Adw.ApplicationWindow(application=s.app)
            tv = Gtk.TextView()
            w.set_content(tv)
            w.tv = tv
        w.present()
        yield 1
        ref = weakref.ref(w)
        w.destroy()
        w.run_dispose()
        g_after = w.__grefcount__
        del w
        tv = None
        yield 0.5
        gc.collect()
        yield 0.5
        gc.collect()
        out[kind] = (g_after, ref() is not None, ref().__grefcount__ if ref() else None)
    s.record("plain", out)


def gref_trace(s):
    """Record which calls change a new MainWindow's GObject refcount, from
    construction to close."""
    import shutil
    import weakref
    from gi.repository import Gio
    from enye.main_window import MainWindow
    log = []
    holder = {}
    orig = MainWindow.__init__

    def prof(frame, event, arg):
        w = holder.get("w")
        if w is None:
            return
        try:
            g = w.__grefcount__
        except Exception:  # noqa: BLE001
            return
        last = holder.get("g")
        if last is not None and g != last:
            what = getattr(arg, "__qualname__", None) or getattr(arg, "__name__", None) or frame.f_code.co_name
            log.append((event, str(what)[:60], frame.f_code.co_filename.split("/")[-1],
                        frame.f_lineno, last, g))
        holder["g"] = g

    def tracer(frame, event, arg):
        if frame.f_code is orig.__code__:
            def local(fr, ev, ar):
                if ev == "line":
                    w = holder.get("w")
                    try:
                        g = w.__grefcount__
                    except Exception:  # noqa: BLE001
                        return local
                    if holder.get("lg") is not None and g != holder["lg"]:
                        log.append(("line", "", "main_window.py", holder["lno"], holder["lg"], g))
                    holder["lg"] = g
                    holder["lno"] = fr.f_lineno
                return local
            return local
        return None

    def wrapped(self, *a, **k):
        holder["w"] = self
        sys.settrace(tracer)
        try:
            orig(self, *a, **k)
        finally:
            sys.settrace(None)

    MainWindow.__init__ = wrapped
    path = os.path.join(s.workdir, "doc-x.md")
    shutil.copy(s.doc_path, path)
    before = set(s.app.get_windows())
    s.app.open([Gio.File.new_for_path(path)], "")
    yield from s.until(lambda: len(set(s.app.get_windows()) - before) > 0, timeout=30)
    MainWindow.__init__ = orig
    win = holder["w"]
    log.append(("constructed", "", "", 0, 0, win.__grefcount__))
    yield from s.until(lambda: win.textview.get_buffer().get_char_count() > 0, timeout=30)
    yield from s.settle(300, timeout=20)
    log.append(("loaded", "", "", 0, 0, win.__grefcount__))
    win.did_change = False
    win.close()
    log.append(("closed", "", "", 0, 0, win.__grefcount__))
    sys.setprofile(None)
    holder.clear()
    s.record("log", log)


AUDIT_CLASSES = ("MainWindow", "Editor", "EnyeTextView", "EnyeTextBuffer", "SpellChecker",
                 "MarkupHandler", "PreviewHandler", "StatsHandler", "RecoveryManager",
                 "EnyePanels", "BaseHeaderbar", "SearchAndReplace", "InlinePreview",
                 "PreviewWebView", "BottomBar", "EnyeOpenPopover")


def _describe_referrer(r):
    import types
    if isinstance(r, types.MethodType):
        return "method " + r.__func__.__qualname__
    if type(r).__name__ == "cell":
        names = []
        for t in gc.get_referrers(r):
            if isinstance(t, tuple):
                for fn in gc.get_referrers(t):
                    if hasattr(fn, "__code__"):
                        names.append(fn.__code__.co_qualname)
        return "cell of " + ",".join(names or ["?"])
    if isinstance(r, dict):
        owners = [type(o).__name__ for o in gc.get_referrers(r) if getattr(o, "__dict__", None) is r]
        keys = [k for k, v in r.items() if v is not None][:0]
        return "dict of " + ",".join(owners or ["?"]) + keys.__repr__()[:0]
    if hasattr(r, "__qualname__"):
        return type(r).__name__ + " " + r.__qualname__
    return type(r).__name__


def close_audit(s):
    """Open params['n'] documents in new windows and close them (preview
    shown first with params['preview']); then report which Enye objects
    survive and what refers to them."""
    import shutil
    import weakref
    from gi.repository import Gio
    p = s.params
    refs = []
    rss = []
    baseline = {id(o) for o in gc.get_objects() if _is_enye(o)}
    for i in range(p.get("n", 3)):
        path = os.path.join(s.workdir, f"audit{i:03d}.md")
        shutil.copy(s.doc_path, path)
        before = set(s.app.get_windows())
        s.app.open([Gio.File.new_for_path(path)], "")
        yield from s.until(lambda: len(set(s.app.get_windows()) - before) > 0, timeout=30)
        win = next(iter(set(s.app.get_windows()) - before))
        yield from s.until(lambda: win.textview.get_buffer().get_char_count() > 0, timeout=30)
        yield from s.settle(300, timeout=20)
        if p.get("type"):
            buf = win.textview.get_buffer()
            buf.insert(buf.get_end_iter(), "Hola ñandú, una frase con errorr. ")
            del buf
            yield 0.5
        if p.get("preview"):
            win.set_property("preview", True)
            ph = win.preview_handler
            yield from s.until(lambda: ph.preview_visible, timeout=30)
            del ph
            yield 1
            win.set_property("preview", False)
            yield 0.5
        win.did_change = False
        refs.append(weakref.ref(win))
        win.close()
        yield from s.until(lambda: win not in s.app.get_windows(), timeout=30)
        del win
        for _ in range(4):
            yield 0.3
            gc.collect()
        rss.append(rss_kb()[0])
    for _ in range(6):
        yield 0.5
        gc.collect()
    s.record("windows_alive", sum(r() is not None for r in refs))
    s.record("rss_kb", rss)
    s.record("alive", _count_alive(baseline))
    if p.get("referrers") or p.get("roots"):
        s.record("referrers", _audit_report(baseline, p.get("roots"), s))
    for _ in range(6):
        yield 0.5
        gc.collect()
    alive2 = _count_alive(baseline)
    s.record("alive_later", alive2)
    gc.set_debug(gc.DEBUG_SAVEALL)
    gc.collect()
    found = {}
    for o in gc.garbage:
        n = type(o).__name__
        if n in AUDIT_CLASSES:
            found[n] = found.get(n, 0) + 1
    s.record("gc_garbage", [len(gc.garbage), found])
    gc.set_debug(0)
    gc.garbage.clear()


def _external_roots(start, limit=20000, exclude=()):
    """Objects above ``start`` (by gc referrers) that are referenced from
    outside what gc can see: C references, the roots of a leak."""
    import sys as _sys
    import types
    seen = {}
    todo = list(start)
    skipped = {}

    def skip(r, why):
        if isinstance(r, types.FrameType):
            d = "frame " + r.f_code.co_qualname
        elif isinstance(r, types.GeneratorType):
            d = "generator " + r.gi_code.co_qualname
        elif isinstance(r, types.FunctionType):
            d = "function " + r.__qualname__
        elif isinstance(r, dict):
            d = "dict " + str(r.get("__name__") or r.get("__module__") or list(r)[:3])
        else:
            d = type(r).__name__
        skipped[why + " " + d] = skipped.get(why + " " + d, 0) + 1
    while todo and len(seen) < limit:
        o = todo.pop()
        if id(o) in seen:
            continue
        seen[id(o)] = o
        for r in gc.get_referrers(o):
            if r is todo or r is seen or r is start or r is skipped:
                continue
            if isinstance(r, (types.FrameType, types.GeneratorType)):
                skip(r, "frame")
                continue
            if any(r is x for x in exclude):
                continue
            if isinstance(r, list) and len(r) > 5000:
                skip(r, "biglist")
                continue
            if isinstance(r, (types.ModuleType, type)):
                skip(r, "type")
                continue
            if isinstance(r, types.FunctionType) and r.__closure__ is None:
                skip(r, "function")
                continue
            if isinstance(r, dict) and ("__module__" in r or "__name__" in r):
                skip(r, "namespace")
                continue    # class and module namespaces
            todo.append(r)
    del todo
    roots = [["scanned", len(seen), None]]
    values = list(seen.values())
    # References between the objects found, with multiplicity (a dict
    # holding the same object under two keys refers to it twice).
    internal = {}
    for x in values:
        for y in gc.get_referents(x):
            if id(y) in seen:
                internal[id(y)] = internal.get(id(y), 0) + 1
        if isinstance(x, dict):
            pass
    for o in values:
        if isinstance(o, (types.ModuleType, type)):
            continue
        n_gc = internal.get(id(o), 0)
        if isinstance(o, types.FunctionType) and o.__closure__ is None:
            continue
        # seen, values, o and getrefcount's argument
        extra = _sys.getrefcount(o) - n_gc - 4
        if any(o is x for x in start):
            extra -= 1
        if type(o).__name__ == "method" and extra <= 0:
            holders = [type(r).__name__ + (":" + ",".join(map(str, list(r)[:6])) if isinstance(r, dict) else "")
                       for r in gc.get_referrers(o)
                       if r is not seen and r is not values and r is not start
                       and not isinstance(r, types.FrameType)]
            roots.append(["method-noextra " + o.__func__.__qualname__, extra, holders])
        if extra > 0:
            try:
                d = _describe_referrer(o)
            except Exception:  # noqa: BLE001
                d = type(o).__name__
            g = None
            try:
                g = o.__grefcount__
            except Exception:  # noqa: BLE001
                pass
            roots.append([d, extra, g])
    seen.clear()
    roots.append(["skipped", skipped, None])
    return roots


def _path_to_live(start, s, limit=200000, exclude=()):
    """Shortest referrer chain from a live object (the application, a
    live window, a module, a running thread's frame) down to start[0]."""
    import types
    import collections as _c
    live_windows = list(s.app.get_windows())
    target = start[0]
    parent = {id(target): None}
    objs = {id(target): target}
    q = _c.deque([target])
    found = None
    while q and len(parent) < limit:
        o = q.popleft()
        for r in gc.get_referrers(o):
            if r is objs or r is parent or r is q or r is start or r is live_windows or any(r is x for x in start):
                continue
            if isinstance(r, (types.FrameType, types.GeneratorType)):
                if (getattr(r, "f_code", None) or r.gi_code).co_name in ("_path_to_live", "close_audit"):
                    continue
            if any(r is x for x in exclude):
                continue
            if id(r) in parent:
                continue
            parent[id(r)] = id(o)
            objs[id(r)] = r
            if (isinstance(r, (types.ModuleType, types.FrameType)) or any(r is w for w in live_windows)
                    or type(r).__name__ in ("Agent", "Session", "EnyeApplication", "Application")):
                found = r
                break
            q.append(r)
        if found is not None:
            break
    chain = []
    k = id(found) if found is not None else None
    while k is not None:
        o = objs[k]
        try:
            d = _describe_referrer(o)
        except Exception:  # noqa: BLE001
            d = type(o).__name__
        if isinstance(o, types.FrameType):
            d = "frame " + o.f_code.co_qualname + ":" + str(o.f_lineno)
        if isinstance(o, dict):
            d += " keys " + ",".join(str(x) for x in list(o)[:8])
        chain.append(d)
        k = parent[k]
    objs.clear()
    parent.clear()
    return chain


def _is_enye(o):
    mod = sys.modules.get(type(o).__module__)
    f = getattr(mod, "__file__", "") or ""
    return "/enye/" in f and "/tests/" not in f


def _count_alive(baseline):
    alive = {}
    for o in gc.get_objects():
        if id(o) not in baseline and _is_enye(o):
            n = type(o).__name__
            alive[n] = alive.get(n, 0) + 1
    return alive


def _audit_report(baseline, roots_of, s):
    first = {}
    for o in gc.get_objects():
        if id(o) not in baseline and _is_enye(o):
            first.setdefault(type(o).__name__, o)
    report = {}
    for n, o in first.items():
        refs_desc = {}
        for r in gc.get_referrers(o):
            if r is first or type(r).__name__ == "frame":
                continue
            d = _describe_referrer(r)
            refs_desc[d] = refs_desc.get(d, 0) + 1
        try:
            g = o.__grefcount__
        except (TypeError, AttributeError):
            g = None
        report[n] = {"gref": g, "referrers": refs_desc}
    if roots_of:
        targets = [o for n, o in first.items() if n == roots_of]
        report["_roots"] = _external_roots(targets, exclude=[first, report, targets])
        del targets
    first.clear()
    return report
