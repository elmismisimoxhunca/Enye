# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License version 3, as published
# by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful, but
# WITHOUT ANY WARRANTY; without even the implied warranties of
# MERCHANTABILITY, SATISFACTORY QUALITY, or FITNESS FOR A PARTICULAR
# PURPOSE.  See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Child process and worker thread hygiene.

Every external program Enye runs (pandoc, latex, dvipng) goes through this
module so that:

* it never runs on the main thread (``run()`` refuses to, see
  ``assert_not_main_thread``), so the UI can not freeze while it works;
* it can be cancelled from any thread (``CancelToken``), killing the process;
* it has a timeout, so a wedged child can not keep a worker busy forever;
* it can not outlive Enye: the child gets ``PR_SET_PDEATHSIG = SIGKILL``
  (through ``setpriv --pdeathsig`` when available, otherwise through
  ``prctl`` in the child), so even a SIGKILL of Enye kills it, and on a normal
  quit ``kill_all()`` kills whatever is still running.

Note on PR_SET_PDEATHSIG: the signal is sent when the *thread* that forked the
child exits, not the process. ``run()`` always waits for the child in the
thread that started it, so that thread can not exit first.

Worker threads started with ``start_worker()`` are daemon threads: Python never
waits for them at exit, so a slow conversion or network lookup can not keep a
closed Enye alive.
"""

import ctypes
import errno
import ctypes.util
import logging
import os
import shutil
import signal
import subprocess
import threading
import time

LOGGER = logging.getLogger('enye')

PR_SET_PDEATHSIG = 1

_children_lock = threading.Lock()
_children = set()

_setpriv = None
_setpriv_checked = False
_libc = None


class Cancelled(Exception):
    """The operation was cancelled through its CancelToken."""


class ChildError(RuntimeError):
    """The child exited with an error (or timed out). ``str()`` is user-facing."""

    def __init__(self, message, returncode=None, stderr=""):
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


class CancelToken:
    """Thread-safe cancellation flag that also kills the attached process."""

    def __init__(self):
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._process = None

    @property
    def cancelled(self):
        return self._event.is_set()

    def cancel(self):
        self._event.set()
        with self._lock:
            process = self._process
        if process is not None:
            _kill(process)

    def _attach(self, process):
        with self._lock:
            self._process = process
        if self._event.is_set():
            _kill(process)

    def _detach(self):
        with self._lock:
            self._process = None


def assert_not_main_thread(what):
    if threading.current_thread() is threading.main_thread():
        # Not an assert: it must also hold with python -O.
        raise RuntimeError(f"{what} must not run on the main thread")


def _find_setpriv():
    global _setpriv, _setpriv_checked
    if not _setpriv_checked:
        _setpriv_checked = True
        path = shutil.which("setpriv")
        if path:
            try:
                probe = subprocess.run([path, "--pdeathsig", "KILL", "true"],
                                       stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL,
                                       timeout=5)
                if probe.returncode == 0:
                    _setpriv = path
            except (OSError, subprocess.SubprocessError):
                pass
    return _setpriv


def _set_pdeathsig():
    # Runs in the child between fork and exec. Keep it minimal.
    _libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)


def _popen(args, **kwargs):
    global _libc
    setpriv = _find_setpriv()
    if setpriv:
        args = [setpriv, "--pdeathsig", "KILL", "--"] + list(args)
    else:
        if _libc is None:
            _libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6",
                                use_errno=True)
        kwargs["preexec_fn"] = _set_pdeathsig
    process = subprocess.Popen(args, **kwargs)
    with _children_lock:
        _children.add(process)
    return process


def _kill(process):
    try:
        if process.poll() is None:
            process.kill()
    except OSError:
        pass


def _forget(process):
    with _children_lock:
        _children.discard(process)


def live_children():
    """PIDs of children started through this module that are still running."""
    with _children_lock:
        return [p.pid for p in _children if p.poll() is None]


def kill_all():
    """Kill every child still running. Safe to call from any thread, twice."""
    with _children_lock:
        children = list(_children)
    for process in children:
        _kill(process)
    for process in children:
        try:
            process.wait(timeout=2)
        except (subprocess.TimeoutExpired, OSError):
            pass
        _forget(process)


def run(args, input=None, timeout=None, cancel=None, cwd=None, env=None):
    """Run ``args`` to completion in the calling (worker) thread.

    Returns ``(returncode, stdout_bytes, stderr_bytes)``. Raises ``Cancelled``
    when ``cancel`` is triggered, ``ChildError`` on timeout, ``OSError`` when
    the program can not be started.
    """
    assert_not_main_thread("child_processes.run()")
    if cancel is not None and cancel.cancelled:
        raise Cancelled()
    # Resolve the program here: behind setpriv a missing program would be an
    # exit status instead of FileNotFoundError.
    program = shutil.which(args[0])
    if program is None:
        raise FileNotFoundError(errno.ENOENT, "No such program", args[0])
    args = [program] + list(args[1:])
    process = _popen(args,
                     stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                     stdout=subprocess.PIPE,
                     stderr=subprocess.PIPE,
                     cwd=cwd, env=env)
    if cancel is not None:
        cancel._attach(process)
    deadline = None if timeout is None else time.monotonic() + timeout
    try:
        pending_input = input
        while True:
            try:
                # communicate() can be retried after TimeoutExpired without
                # losing output; the short slice lets us notice cancellation.
                stdout, stderr = process.communicate(pending_input, timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                pending_input = None
                if cancel is not None and cancel.cancelled:
                    _kill(process)
                    process.communicate()
                    raise Cancelled()
                if deadline is not None and time.monotonic() > deadline:
                    _kill(process)
                    process.communicate()
                    raise ChildError(
                        "%s did not finish in %d seconds" % (os.path.basename(args[0]),
                                                             timeout))
        if cancel is not None and cancel.cancelled:
            raise Cancelled()
        return process.returncode, stdout, stderr
    finally:
        if cancel is not None:
            cancel._detach()
        _kill(process)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        _forget(process)


_pandoc_options = None
_pandoc_options_lock = threading.Lock()

# Options introduced by newer pandoc versions, with their older spelling.
# Upstream Apostrophe 3.5 passes --math-method, which pandoc 3.1.11 (Debian 13)
# rejects with "Unknown option --math-method.": every preview conversion
# failed (upstream #694, and the endless preview spinner of #693).
_LEGACY_MATH = {"mathjax": "--mathjax", "katex": "--katex", "mathml": "--mathml",
                "webtex": "--webtex", "gladtex": "--gladtex", "plain": None}


def pandoc_supports(option):
    """True if the installed pandoc knows ``option`` (e.g. "--math-method").
    Probes ``pandoc --help`` once; call from a worker thread."""
    global _pandoc_options
    with _pandoc_options_lock:
        if _pandoc_options is None:
            try:
                _rc, out, _err = run(["pandoc", "--help"], timeout=30)
                _pandoc_options = set(
                    word.split("=")[0].split("[")[0]
                    for word in out.decode("utf-8", "replace").split()
                    if word.startswith("--"))
            except (OSError, ChildError):
                _pandoc_options = set()
        return option in _pandoc_options


def adapt_pandoc_args(args):
    """Rewrite options the installed pandoc does not know into their older
    equivalents. Call from a worker thread."""
    adapted = []
    for arg in args:
        if arg.startswith("--math-method=") and not pandoc_supports("--math-method"):
            method = arg.split("=", 1)[1]
            legacy = _LEGACY_MATH.get(method.split(":")[0])
            if legacy:
                url = method.split(":", 1)[1] if ":" in method else ""
                adapted.append(legacy + ("=" + url if url else ""))
            continue
        adapted.append(arg)
    return adapted


# HTML output never uses pandoc's own default template: Debian 13's pandoc
# 3.1.11 adds <script src="https://polyfill.io/..."> before MathJax, a domain
# taken over in 2024 to serve malicious JavaScript (and, with
# --embed-resources, pandoc would download that script into the exported
# file). data/pandoc_templates/enye.html5 is the same template without it.
_HTML_FORMATS = {"html", "html5", "html4"}
_STANDALONE = {"--standalone", "-s", "--embed-resources", "--self-contained"}


def html_template():
    """data/pandoc_templates/enye.html5, installed or (running from the
    source tree, as some tests do) next to this package."""
    try:
        from enye import config
        candidates = [os.path.join(config.PKGDATA_DIR, "pandoc_templates", "enye.html5")]
    except ImportError:
        candidates = []
    candidates.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   "data", "pandoc_templates", "enye.html5"))
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def add_html_template(to, args):
    """``args`` plus Enye's HTML template, for standalone HTML output that
    does not name a template of its own."""
    base = to.split("+")[0].split("-")[0]
    args = list(args)
    if (base in _HTML_FORMATS and any(a in _STANDALONE for a in args)
            and not any(a == "--template" or a.startswith("--template=") for a in args)):
        template = html_template()
        if template is None:
            raise ChildError("Enye's HTML template is missing (enye.html5)")
        args.append("--template=" + template)
    return args


def pandoc(text, to, fr="markdown", args=(), outputfile=None, timeout=None,
           cancel=None, cwd=None):
    """Convert ``text`` with pandoc in the calling worker thread.

    Unlike pypandoc.convert_text this spawns one process instead of three
    (pypandoc runs ``pandoc --list-input-formats`` and
    ``--list-output-formats`` before every conversion), supports cancellation
    and a timeout, and never leaves pandoc running after Enye dies.
    Returns stdout as str (empty when ``outputfile`` is given).
    """
    cmd = ["pandoc", "--from=" + fr, "--to=" + to]
    if outputfile:
        cmd.append("--output=" + str(outputfile))
    cmd.extend(adapt_pandoc_args(add_html_template(to, args)))
    try:
        returncode, stdout, stderr = run(cmd, input=text.encode("utf-8"),
                                         timeout=timeout, cancel=cancel, cwd=cwd)
    except FileNotFoundError as e:
        raise ChildError("pandoc is not installed") from e
    stderr = stderr.decode("utf-8", "replace")
    if returncode != 0:
        raise ChildError(
            'Pandoc died with exitcode "%s" during conversion: %s' % (returncode, stderr),
            returncode, stderr)
    if stderr.strip():
        LOGGER.debug("pandoc: %s", stderr.strip())
    return stdout.decode("utf-8", "replace")


def start_worker(target, *args, name="enye-worker"):
    """Start ``target(*args)`` in a daemon thread and log any exception."""

    def wrapper():
        try:
            target(*args)
        except Exception:  # pylint: disable=broad-except
            LOGGER.exception("Uncaught exception in worker thread %s", name)

    thread = threading.Thread(target=wrapper, name=name, daemon=True)
    thread.start()
    return thread
