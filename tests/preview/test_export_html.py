# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License version 3, as published
# by the Free Software Foundation.
"""HTML export never references or embeds polyfill.io (see
child_processes.add_html_template), with and without --embed-resources,
and pandoc is run with no network at all (unshare -rn): a self-contained
export must not need it."""

import os
import shutil
import subprocess
import sys

import pytest

EXPORT = r"""
import sys
from enye import child_processes
args = sys.argv[3:]
text = open(sys.argv[1], encoding="utf-8").read()
errors = []
def work():
    try:
        child_processes.pandoc(text, to="html5", args=args, outputfile=sys.argv[2], timeout=120)
    except Exception as e:     # reported below
        errors.append(repr(e))
import threading
t = threading.Thread(target=work); t.start(); t.join()   # pandoc runs off the main thread
if errors:
    sys.exit(errors[0])
"""

DOC = "# Física\n\nLa energía: $E = mc^2$\n\n$$\\int_0^1 x\\,dx$$\n"


def _unshare_ok():
    return (shutil.which("unshare") is not None
            and subprocess.run(["unshare", "-rn", "true"]).returncode == 0)


@pytest.mark.parametrize("args", [
    ["--standalone", "--math-method=mathjax"],
    ["--standalone", "--embed-resources", "--math-method=mathjax"],
    ["--standalone", "--toc", "--number-sections", "--math-method=mathjax"],
], ids=["standalone", "self-contained", "toc"])
def test_html_export_has_no_polyfill(target, tmp_path, args):
    if not _unshare_ok():
        pytest.skip("unshare -rn (no network) is not available")
    src = tmp_path / "doc.md"
    src.write_text(DOC, encoding="utf-8")
    out = tmp_path / "doc.html"
    env = dict(os.environ, PYTHONPATH=target.python_path,
               GSETTINGS_BACKEND="memory")
    res = subprocess.run(["unshare", "-rn", sys.executable, "-c", EXPORT, str(src), str(out), *args],
                         env=env, cwd=tmp_path, capture_output=True, text=True, timeout=180)
    assert res.returncode == 0, res.stderr
    html = out.read_text(encoding="utf-8")
    assert "polyfill" not in html
    assert "MathJax" in html or "mathjax" in html     # math still handled


def test_html_template_is_added_only_for_standalone_html(target, monkeypatch):
    sys.path.insert(0, target.python_path)
    try:
        from enye import child_processes
    finally:
        sys.path.remove(target.python_path)
    t = child_processes.html_template()
    assert t and t.endswith("enye.html5")
    assert child_processes.add_html_template("html5", ["--standalone"])[-1] == "--template=" + t
    assert child_processes.add_html_template("html", ["--embed-resources"])[-1] == "--template=" + t
    assert child_processes.add_html_template("html5", []) == []
    assert child_processes.add_html_template("pdf", ["--standalone"]) == ["--standalone"]
    own = ["--standalone", "--template=mine.html"]
    assert child_processes.add_html_template("html5", own) == own
