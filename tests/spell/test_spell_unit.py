"""Tokenizer, dictionary results and the worker, without the GUI."""

import os
import threading
import time

import pytest

import gi
gi.require_version("Spelling", "1")
from gi.repository import GLib, Spelling  # noqa: E402

from enye import spellcheck  # noqa: E402
from enye.spellcheck import cached_misspellings, find_misspellings, tokenize  # noqa: E402


def words(text):
    return [w for _s, _e, w in tokenize(text)]


@pytest.fixture(scope="module")
def provider():
    return Spelling.Provider.get_default()


def dictionary(provider, code):
    if not provider.supports_language(code):
        pytest.skip("no %s dictionary installed" % code)
    return provider.load_dictionary(code)


def checker(d):
    return lambda w: d.contains_word(w, -1)


def test_isolated_config_dir():
    # Any private directory will do (this module's own, or the sandbox of
    # scripts/run-tests): never the user's real ~/.config.
    config = os.path.realpath(GLib.get_user_config_dir())
    assert config.startswith(os.path.realpath(os.environ["XDG_CONFIG_HOME"]))
    assert config != os.path.realpath(os.path.expanduser("~/.config"))


def test_tokenize_spanish():
    assert words("¿Qué pasa? El ñandú y el pingüino.") == \
        ["Qué", "pasa", "El", "ñandú", "y", "el", "pingüino"]
    assert words("¡Ay! cigüeña, árbol; acción…") == ["Ay", "cigüeña", "árbol", "acción"]


def test_tokenize_offsets_are_characters():
    text = "ñandú errorr"
    (s, e, w), = [t for t in tokenize(text) if t[2] == "errorr"]
    assert text[s:e] == "errorr" and s == 6


def test_tokenize_english_contractions():
    assert words("I don't know, it’s fine.") == ["I", "don't", "know", "it’s", "fine"]
    assert words("'quoted' words") == ["quoted", "words"]


def test_tokenize_markdown():
    assert words("**negrita** _cursiva_ *más*") == ["negrita", "cursiva", "más"]
    assert words("# Título") == ["Título"]
    assert words("[texto](https://example.org/xyzzy) fin") == ["texto", "fin"]
    assert words("un `codigoqq` aquí") == ["un", "aquí"]
    assert words("ver https://zzqq.example.org/abc y www.qqzz.com") == ["ver", "y"]
    assert words("correo a@bqzz.org fin") == ["correo", "fin"]
    assert words("<span class='zzq'>hola</span>") == ["hola"]
    assert words("MP3 h2o 2024 snake_case") == ["snake", "case"]
    assert words("nota[^1] y $x^2 + qq$ fin") == ["nota", "y", "fin"]
    assert words("[id]: http://x.org/qq") == []


def test_spanish_results(provider):
    d = dictionary(provider, "es")
    ok = checker(d)
    assert find_misspellings("El ñandú y el pingüino. ¿Qué pasa? La cigüeña voló.", ok) == ()
    text = "Un errorr y un pinguino"
    found = [text[s:e] for s, e in find_misspellings(text, ok)]
    assert found == ["errorr", "pinguino"]


def test_english_results(provider):
    d = dictionary(provider, "en_US")
    ok = checker(d)
    assert find_misspellings("I don't know what it's like. The quick brown fox.", ok) == ()
    text = "A mispeled word and ñandú"
    assert [text[s:e] for s, e in find_misspellings(text, ok)] == ["mispeled", "ñandú"]


def test_suggestions(provider):
    d = dictionary(provider, "es")
    assert "pingüino" in d.list_corrections("pinguino", -1)
    assert "canción" in d.list_corrections("cancion", -1)


def test_every_word_misspelled(provider):
    d = dictionary(provider, "es")
    text = " ".join("qzx%dq" % i for i in range(5)).replace("0", "a").replace("1", "b") \
        .replace("2", "c").replace("3", "d").replace("4", "e")
    assert len(find_misspellings(text, checker(d))) == 5


def test_cached_misspellings():
    cache = {"hola": True, "zzq": False}
    assert cached_misspellings("hola zzq", cache) == ((5, 8),)
    assert cached_misspellings("hola nuevo", cache) is None


def test_squiggle_texture():
    from gi.repository import Gdk
    color = Gdk.RGBA()
    color.parse("#e01b24")
    for scale in (1, 2):
        tex = spellcheck.squiggle_texture(color, scale)
        assert (tex.get_width(), tex.get_height()) == (spellcheck.SQUIGGLE_W * scale,
                                                       spellcheck.SQUIGGLE_H * scale)


class _Client:
    """Stands in for SpellChecker on the worker's interface."""

    def __init__(self, dictionary):
        self.dictionary = dictionary
        self.words = {}
        self.results = []
        self.threads = set()

    def worker_state(self, gen):
        self.threads.add(threading.current_thread().name)
        return self.dictionary, self.words

    def on_results(self, gen, results):
        self.threads.add("results:" + threading.current_thread().name)
        self.results.extend(results)
        return False


def test_worker_checks_off_the_main_thread(provider):
    d = dictionary(provider, "es")
    worker = spellcheck._Worker.get()
    client = _Client(d)
    texts = ["Hola mundo número %d con un errorr" % i for i in range(300)]
    worker.submit_check(client, 1, texts)
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + 20
    while len(client.results) < len(texts) and time.monotonic() < deadline:
        ctx.iteration(False)
        time.sleep(0.001)
    assert len(client.results) == len(texts)
    assert client.threads == {"enye-spell", "results:MainThread"}
    for text, ranges in client.results:
        assert [text[s:e] for s, e in ranges] == ["errorr"]
    assert client.words["errorr"] is False and client.words["Hola"] is True


def test_worker_main_thread_latency(provider):
    """While the worker checks a 1 MB worth of paragraphs, a main-thread
    timer keeps firing on time (the worker yields the GIL)."""
    d = dictionary(provider, "es")
    worker = spellcheck._Worker.get()
    client = _Client(d)
    import random
    rnd = random.Random(3)
    texts = [" ".join("".join(rnd.choice("bcdfgxzq") + rnd.choice("aeiou") for _ in range(4))
                      for _ in range(150)) for _ in range(1000)]
    worker.submit_check(client, 1, texts)
    ctx = GLib.MainContext.default()
    gaps = []
    last = time.monotonic()
    deadline = last + 120
    while len(client.results) < len(texts) and time.monotonic() < deadline:
        t0 = time.monotonic()
        time.sleep(0.002)
        ctx.iteration(False)
        now = time.monotonic()
        gaps.append(now - t0 - 0.002)
    gaps.sort()
    assert len(client.results) == len(texts)
    p95 = gaps[int(len(gaps) * 0.95)] * 1000
    worst = gaps[-1] * 1000
    print("main-thread extra latency while checking: p95 %.2f ms, max %.2f ms" % (p95, worst))
    assert p95 < 8 and worst < 50


def _full(text, cache):
    ranges, complete = [], True
    for s, e, w in tokenize(text):
        ok = cache.get(w)
        if ok is None:
            complete = False
        elif not ok:
            ranges.append((s, e))
    return tuple(ranges), complete


def test_update_misspellings_matches_full_check():
    """The incremental check of an edited paragraph equals a full check, for
    random edits (typing, deleting, pasting, code spans and links)."""
    import random
    rnd = random.Random(5)
    vocab = ["hola", "mundo", "errorr", "qzx", "canción", "ñandú", "don't",
             "`code qq`", "[link](http://x.org/qq)", "a@b.org", "¿Qué?", "zz",
             ",", ".", "  ", "\t", "`", "[", "](", ")", "$x$", "x2"]
    cache = {"hola": True, "mundo": True, "canción": True, "ñandú": True,
             "don't": True, "Qué": True, "link": True, "code": True,
             "errorr": False, "qzx": False, "zz": False, "x": False}
    for _round in range(3000):
        old = " ".join(rnd.choice(vocab) for _ in range(rnd.randint(0, 30)))
        old_ranges, complete = _full(old, cache)
        if not complete:
            continue
        text = old
        pos = rnd.randint(0, len(text))
        op = rnd.random()
        if op < 0.5:
            text = text[:pos] + rnd.choice(["a", " ", "q", "`", "[", "x", "hola ", "zz"]) + text[pos:]
        elif op < 0.8:
            text = text[:pos] + text[pos + rnd.randint(1, 6):]
        else:
            text = text[:pos] + " ".join(rnd.choice(vocab) for _ in range(5)) + text[pos:]
        got = spellcheck.update_misspellings(old, old_ranges, text, cache)
        want = _full(text, cache)
        if want[1]:
            assert got == want, (old, text)
        else:
            # Unknown words: known-wrong ones are still reported.
            assert not got[1]
            assert set(got[0]) <= set(want[0]) | set(
                (s, e) for s, e, _w in tokenize(text))


def test_common_affixes():
    assert spellcheck.common_affixes("abcdef", "abXdef") == (2, 3)
    assert spellcheck.common_affixes("aaa", "aaaa") == (3, 0)
    assert spellcheck.common_affixes("", "abc") == (0, 0)
