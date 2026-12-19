# -*- Mode: Python; coding: utf-8; indent-tabs-mode: nil; tab-width: 4 -*-
"""
Based on latex2png.py from Stuart Rackham

AUTHOR
    Written by Stuart Rackham, <srackham@gmail.com>
    The code was inspired by Kjell Magne Fauske"s code:
    http://fauskes.net/nb/htmleqII/

    See also:
    http://www.amk.ca/python/code/mt-math
    http://code.google.com/p/latexmath2png/

COPYING
    Copyright (C) 2010 Stuart Rackham. Free use of this software is
    granted under the terms of the MIT License.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
IN THE SOFTWARE.
"""

import os
import shutil
import tempfile

from enye import child_processes

# latex and dvipng are killed if they take longer than this.
TIMEOUT_S = 20


class LatexToPNG:
    TEX_HEADER = r"""\documentclass{article}
    \usepackage{amsmath}
    \usepackage{amsthm}
    \usepackage{amssymb}
    \usepackage{bm}
    \newcommand{\mx}[1]{\mathbf{\bm{#1}}} % Matrix command
    \newcommand{\vc}[1]{\mathbf{\bm{#1}}} % Vector command
    \newcommand{\T}{\text{T}}			 % Transpose
    \pagestyle{empty}
    \begin{document}"""

    TEX_FOOTER = r"""\end{document}"""

    NOT_FOUND = 2   # errno.ENOENT, what callers check for "LaTeX not found"

    def latex2png(self, tex, outfile, dpi, cancel=None):
        """Convert LaTeX ``tex`` to the PNG file ``outfile``.

        Must run in a worker thread. Runs latex and dvipng in a private
        temporary directory, never waits on stdin (upstream inherited
        Enye's stdin, so a LaTeX prompt could hang the worker forever) and
        kills them on ``cancel`` or after TIMEOUT_S."""
        outfile = os.path.abspath(outfile)
        workdir = tempfile.mkdtemp(prefix="enye-latex-")
        try:
            texfile = os.path.join(workdir, "formula.tex")
            dvifile = os.path.join(workdir, "formula.dvi")
            tex = "{}\n{}\n{}\n".format(self.TEX_HEADER, tex.strip(), self.TEX_FOOTER)
            with open(texfile, "w", encoding="utf-8") as f:
                f.write(tex)

            args = ["latex", "-halt-on-error", "-interaction=nonstopmode",
                    "-no-shell-escape", "-output-directory=" + workdir, texfile]
            _, output, _ = child_processes.run(args, timeout=TIMEOUT_S,
                                               cancel=cancel, cwd=workdir)
            if not os.path.isfile(dvifile):
                # Errors in Latex output start with "! "
                error = ""
                for line in output.decode("utf-8", "replace").splitlines(True):
                    if line.startswith("!"):
                        error += line[2:]  # removing "! "
                raise child_processes.ChildError(error.rstrip("\n"))

            # Convert DVI file to PNG.
            args = ["dvipng",
                    "-D", str(dpi),
                    "-T", "tight",
                    "-x", "1000",
                    "-z", "9",
                    "-bg", "Transparent",
                    "-o", outfile,
                    dvifile]
            returncode, output, _ = child_processes.run(args, timeout=TIMEOUT_S,
                                                        cancel=cancel, cwd=workdir)
            if returncode != 0 or not os.path.isfile(outfile):
                raise child_processes.ChildError(
                    output.decode("utf-8", "replace").strip() or "dvipng failed")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def generatepng(self, formula, cancel=None):
        """Returns (True, NamedTemporaryFile) or (False, error), where error
        is NOT_FOUND when latex or dvipng is missing, else a message.
        Raises child_processes.Cancelled when cancelled."""
        temp_result = tempfile.NamedTemporaryFile(suffix=".png")
        try:
            self.latex2png("$" + formula + "$", temp_result.name, 300, cancel)
            return True, temp_result
        except FileNotFoundError:
            temp_result.close()
            return False, self.NOT_FOUND
        except child_processes.ChildError as e:
            temp_result.close()
            return False, str(e)
        except BaseException:
            temp_result.close()
            raise
