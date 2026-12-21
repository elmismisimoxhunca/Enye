#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Python's cyclic GC finalizes GTK objects in a thread that never touched GTK.

A worker thread that only allocates plain Python objects (no GTK, no
GObject) can run a cyclic garbage collection: CPython collects in whichever
thread crosses the allocation threshold. If unreachable reference cycles
contain PyGObject wrappers of closed GTK widgets, PyGObject drops the last
GObject reference in that worker (pygobject_clear() -> g_object_unref(), with
the GIL released), so GTK disposes and finalizes the widgets off the main
thread while the main thread keeps running GTK.

Every finalization is observed with GObject.Object.weak_ref(): the callback
records threading.get_ident() and GLib.MainContext.default().is_owner(), so
the result does not depend on GTK actually crashing.

Modes:
  deterministic  one closed window in a cycle; the worker calls gc.collect().
  natural        gc.set_threshold(50); the worker only allocates tuples and
                 lists; the main thread opens and closes windows (each in a
                 cycle through a signal handler) while iterating the main
                 loop. No explicit gc.collect() anywhere.
  workaround     as natural, but automatic GC is disabled and the main loop
                 calls gc.collect() from a timeout.

--opt-in  (with deterministic or natural) enables the opt-in added by the
          illustrative patch (pygobject-defer-unref.diff):
          gi._gi.set_unref_in_main_context(True).

Usage: xvfb-run -a python3 THIS_FILE MODE [SECONDS] [--opt-in]   (SECONDS: 5)
Exit status: 0 if every GObject was finalized on the main thread, 1 if any
was finalized in another thread (or GTK aborts the process: 134).
"""

import gc
import sys
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

MAIN_IDENT = threading.get_ident()
lock = threading.Lock()
finalized = {"main": 0, "other": 0}
first_other = []


def watch(obj, name):
    """Record the thread in which obj is finalized."""
    def on_finalize():
        ident = threading.get_ident()
        owner = GLib.MainContext.default().is_owner()
        with lock:
            if ident == MAIN_IDENT:
                finalized["main"] += 1
            else:
                finalized["other"] += 1
                if len(first_other) < 3:
                    first_other.append((name, threading.current_thread().name, owner))
                    print(f"  {name} finalized in thread {threading.current_thread().name!r}"
                          f" (main thread: no; owns default main context: {owner})",
                          flush=True)
    obj.weak_ref(on_finalize)


def make_closed_window(context, n):
    """A window that is closed and destroyed, but still reachable only
    through a reference cycle (as in an application that connects a bound
    method or a lambda referencing the window)."""
    window = Gtk.Window(title=f"window {n}")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    label = Gtk.Label(label="some text")
    entry = Gtk.Entry(text="more text")
    view = Gtk.TextView()
    view.get_buffer().set_text("hello\n" * 20)
    for child in (label, entry, view):
        box.append(child)
    window.set_child(box)
    # The cycle: wrapper -> handler closure -> wrapper.
    window.connect("close-request", lambda *_: window.get_title() is None)
    window.widgets = (box, label, entry, view)
    for obj, name in ((window, "GtkWindow"), (box, "GtkBox"), (label, "GtkLabel"),
                      (entry, "GtkEntry"), (view, "GtkTextView"),
                      (view.get_buffer(), "GtkTextBuffer")):
        watch(obj, name)
    window.present()
    for _ in range(5):
        context.iteration(False)
    window.destroy()  # GTK drops its own references; only the cycle is left


def worker_allocate(stop, counter):
    """Plain Python only: no GTK, no GObject, no gi."""
    junk = []
    while not stop.is_set():
        junk.append([(i, str(i)) for i in range(20)])
        if len(junk) > 200:
            junk.clear()
        counter[0] += 1


def deterministic(context):
    gc.disable()  # so that only the worker collects
    make_closed_window(context, 0)
    for _ in range(10):
        context.iteration(False)
    worker = threading.Thread(target=lambda: print(f"worker: gc.collect() -> {gc.collect()}",
                                                   flush=True), name="worker")
    worker.start()
    worker.join()
    for _ in range(10):  # run whatever was deferred to the main context
        context.iteration(False)


def loop(context, seconds, workaround):
    stop = threading.Event()
    counter = [0]
    if workaround:
        gc.disable()

        def collect_on_main_loop():
            gc.collect()
            return GLib.SOURCE_CONTINUE

        GLib.timeout_add(50, collect_on_main_loop, priority=GLib.PRIORITY_LOW)
    else:
        gc.set_threshold(50, 5, 5)
    worker = threading.Thread(target=worker_allocate, args=(stop, counter), name="worker")
    worker.start()
    deadline = time.monotonic() + seconds
    n = 0
    try:
        while time.monotonic() < deadline:
            make_closed_window(context, n)
            n += 1
            while context.pending():
                context.iteration(False)
    finally:
        stop.set()
        worker.join()
    for _ in range(20):
        context.iteration(False)
    gc.collect()
    print(f"main: {n} windows opened and closed; worker: {counter[0]} allocation rounds",
          flush=True)


def main():
    args = [a for a in sys.argv[1:] if a != "--opt-in"]
    opt_in = "--opt-in" in sys.argv
    mode = args[0] if args else "natural"
    seconds = float(args[1]) if len(args) > 1 else 5.0
    print(f"Python {sys.version.split()[0]}, PyGObject {gi.__version__}, "
          f"GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}, "
          f"GLib {GLib.MAJOR_VERSION}.{GLib.MINOR_VERSION}.{GLib.MICRO_VERSION}; mode {mode}"
          f"{' --opt-in' if opt_in else ''}",
          flush=True)
    Gtk.init()
    context = GLib.MainContext.default()
    context.acquire()  # the main thread owns the default main context
    if opt_in:
        from gi import _gi
        if not hasattr(_gi, "set_unref_in_main_context"):
            sys.exit("this PyGObject does not have the illustrative patch")
        _gi.set_unref_in_main_context(True)  # called on the main thread
    if mode == "deterministic":
        deterministic(context)
    elif mode in ("natural", "workaround"):
        loop(context, seconds, mode == "workaround")
    else:
        sys.exit(f"unknown mode {mode}")
    print(f"result: {finalized['main']} GObjects finalized on the main thread, "
          f"{finalized['other']} in another thread", flush=True)
    sys.exit(1 if finalized["other"] else 0)


if __name__ == "__main__":
    main()
