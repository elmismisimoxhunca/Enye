# PyGObject: ISSUE draft

Ready to paste into https://gitlab.gnome.org/GNOME/pygobject/-/issues/new.
Attach `pygobject_gc_offthread_finalize.py` and `pygobject-defer-unref.diff`.

---

**Title:** Python's cyclic GC, run in a worker thread that never touches GTK, finalizes GTK widgets off the main thread (crash)

### Affected versions

- PyGObject 3.50.0 (Debian 13 package `python3-gi` 3.50.0-4+b1), Python 3.13.5, GTK 4.18.6, GLib 2.84.4: reproduced.
- PyGObject `main` at 18f8d692 (2026-12-19, reports 3.59.1), built against the same Debian libraries: reproduced.

### Symptom

An application that follows the threading guide (GTK only on the main thread, workers only do pure-Python work and talk back with `GLib.idle_add()`) can still have GTK widgets disposed and finalized in a worker thread. The process then crashes at random: in our application, a text editor, about 1 run in 50 of one test aborted with SIGABRT. faulthandler showed the crashing thread was a statistics worker in the state "Garbage-collecting", while the main thread was in `GLib.MainContext.iteration()`. That worker only handles Python strings; it never references a GObject.

### Cause

CPython runs a cyclic garbage collection in whichever thread happens to allocate past the GC threshold. The collection is not limited to objects that thread created: it frees every unreachable cycle in the process.

Closed windows and widgets often end up in reference cycles: a signal handler (a lambda or a bound method) referencing its widget, a widget stored as an attribute of a Python object that the widget's handlers reference, and so on. Once GTK has dropped its own references (after `destroy()`), the wrapper's cycle holds the last reference. When a worker's allocation triggers the collection, `tp_clear` and `tp_dealloc` run in the worker. `pygobject_clear()` (gi/pygobject-object.c) calls `g_object_unref()` there, with the GIL released, so GTK runs `dispose` and `finalize` in the worker. Meanwhile the main thread keeps running GTK. GTK does not support that.

Nothing in the application code is wrong by the guide's rules, and the thread that does the damage never touched GTK. The application can't tell which thread will collect, so it can't avoid this without changing how the GC runs.

### Reproduction

`pygobject_gc_offthread_finalize.py` (attached) needs a display (it ran under `xvfb-run -a`). Each GObject it creates gets a `GObject.Object.weak_ref()` callback that records the thread it is finalized in, so the result doesn't depend on a crash. The worker thread only builds lists and tuples. It doesn't import or use anything from `gi`.

```
xvfb-run -a python3 pygobject_gc_offthread_finalize.py deterministic
xvfb-run -a python3 pygobject_gc_offthread_finalize.py natural 30
xvfb-run -a python3 pygobject_gc_offthread_finalize.py workaround 30
```

- `deterministic`: automatic GC is disabled. The main thread opens a window (a box, a label, an entry and a text view), connects a handler that references the window, and destroys it. Then a worker thread calls `gc.collect()`.
- `natural`: no explicit `gc.collect()` anywhere; `gc.set_threshold(50, 5, 5)` only makes it happen sooner. The main thread opens and destroys windows like the one above while iterating the main context. The worker only allocates.
- `workaround`: as `natural`, but automatic GC is disabled and the main loop calls `gc.collect()` from a timeout.

Expected: every GObject is finalized on the main thread, and no crash.

Actual, on 3.50.0 and on `main`:

`deterministic`: every object of the window is finalized in the worker (exit status 1), 3 of 3 runs:

```
Python 3.13.5, PyGObject 3.50.0, GTK 4.18.6, GLib 2.84.4; mode deterministic
  GtkWindow finalized in thread 'worker' (main thread: no; owns default main context: False)
  GtkLabel finalized in thread 'worker' (main thread: no; owns default main context: False)
  GtkEntry finalized in thread 'worker' (main thread: no; owns default main context: False)
worker: gc.collect() -> 19
result: 0 GObjects finalized on the main thread, 6 in another thread
```

`natural`: the process crashed in 6 of 6 runs: 3 of 3 on 3.50.0 (after 6 to 12 seconds) and 3 of 3 on `main` (after 1 to 12 seconds). That was 4 segmentation faults and 2 GTK aborts. One crash has the same shape as the one in our application, with the worker thread in the middle of a collection:

```
Fatal Python error: Segmentation fault

Current thread 0x00007fb96bfff6c0 (most recent call first):
  Garbage-collecting
  File "./pygobject_gc_offthread_finalize.py", line 99 in worker_allocate
  File "/usr/lib/python3.13/threading.py", line 994 in run
  ...
Thread 0x00007fba1d4ef780 (most recent call first):
  File ".../gi/overrides/Gtk.py", line 575 in __init__
  File "./pygobject_gc_offthread_finalize.py", line 73 in make_closed_window
```

A sample abort (`main`, after 1 second):

```
.../gi/overrides/GLib.py:661: Warning: Source ID 85 was not found when attempting to remove it
  return super().iteration(may_block)

(process:1643215): Gtk-CRITICAL **: 03:00:22.366: gtk_text_layout_set_screen_width: assertion 'GTK_IS_TEXT_LAYOUT (layout)' failed

(process:1643215): Gtk-CRITICAL **: 03:00:22.366: gtk_text_layout_get_size: assertion 'GTK_IS_TEXT_LAYOUT (layout)' failed
**
Gtk:ERROR:../../../gtk/gtktextview.c:10626:quantize_value: assertion failed: (GTK_IS_ADJUSTMENT (adjustment))
Bail out! Gtk:ERROR:../../../gtk/gtktextview.c:10626:quantize_value: assertion failed: (GTK_IS_ADJUSTMENT (adjustment))
Fatal Python error: Aborted
```

Where it crashes varies, as you'd expect from a race. Two runs on `main` crashed in the worker during its collection (above). Two runs on 3.50.0 crashed in the main thread inside `MainContext.iteration()`, right after `Warning: Source ID N was not found when attempting to remove it`. That suggests the finalizers running in the worker removed sources while the main thread was dispatching them. One run on 3.50.0 aborted with heap corruption (`malloc(): unsorted double linked list corrupted`). In an earlier series on 3.50.0 with a preliminary version of the script (same `natural` mode), 6 of 9 runs crashed. In the 3 that ran for the full 30 seconds, every object was finalized in the worker (about 1,500 per run).

`workaround`: 3 of 3 runs passed, every object finalized on the main thread.

### Related

- #184 ("Thread safety clarifications?") and GTK #123 ("Referencing widgets in non-main threads") asked whether a worker may even hold a reference to a widget. This report is about a worker that holds none: the GC moves the last unref there.
- Old GNOME bugs about the GC and wrappers: 651795 ("GC-related crash in pygobject_dealloc"), 709223 ("problem with toggleref thread-safety") and 731501 ("Python GC destroys PyGObject with external references"). None of them covers this mechanism.
- The threading guide (docs/guide/threading.rst) says only the main thread may call GTK, but doesn't mention that the garbage collector can run GTK code in another thread.

### Suggested fix

When a wrapper drops what is likely the last reference to a GObject in a thread that doesn't own the default main context, PyGObject could hand that `g_object_unref()` to the default main context instead: attach an idle source there whose callback does the unref. Then the object is disposed and finalized in the main thread, the next time it iterates. `pygobject_clear()` is the one place that would need it; `tp_dealloc` goes through it too. `g_main_context_invoke()` is not a good fit, because it runs the callback right away in the calling thread when no thread owns the context at that moment.

Doing this for every object and every application has costs, so it probably needs to be limited:

- **Objects live longer.** A deferred object survives until the main loop runs next. That is usually milliseconds, but weak-ref notifications and `dispose` side effects happen later than before, and in the main thread instead of the collecting thread (which is the point).
- **Applications without a main loop** (scripts, Gio in worker threads, tests that never iterate the default context) would leak those objects for good. So this should be opt-in (an application calls something like `GObject.set_unref_in_main_context(True)` from its GUI thread), or on by default only once GTK is initialized. Another option is to limit it to types that require main-thread destruction, such as `GtkWidget`, `GdkSurface` and `GtkTextBuffer`. But PyGObject can't know that list in general.
- **Thread-default contexts.** A worker that runs its own `GMainContext` and creates objects there may want them finalized in its own thread, not the main one. With an opt-in API the application decides.
- **GIL and shutdown.** The deferred unref runs without the GIL, like the current one. If finalization calls back into Python, it takes the GIL as it does today. Unrefs that are still pending when the interpreter exits are never run, which leaks those objects at exit. If one does run while the interpreter is shutting down, it goes through `pygobject_data_free()` like in #773. So the shutdown path needs a look.
- **The `do_dispose` path.** `pygobject_finalize()` (tp_finalize) calls `g_object_run_dispose()` for Python subclasses that override `do_dispose`, in whatever thread the collection runs. That needs the same treatment. The sketch below doesn't cover it.
- `ref_count == 1` is only a hint, since other threads can change it at any time. Deferring a reference that turns out not to be the last only delays it, so the check is safe either way.

Independently of a code change, the threading guide could say this explicitly: Python's cyclic GC can run in any thread, so a widget that ends up in a reference cycle can be finalized in a worker even if the worker never saw it. Applications that use threads with GTK can avoid it by disabling automatic collection (`gc.disable()`) and calling `gc.collect()` from the main loop, for example from a low-priority `GLib.timeout_add()`. Reference counting still frees everything that is not in a cycle, in any thread. That is what we do now, and with it the reproducer above passes. Breaking cycles explicitly (disconnecting handlers on destroy, weak references) also helps, but in a real application it's hard to make sure every cycle is broken.

### Illustrative patch

This is a minimal sketch against `main` (18f8d692) that shows where the change would go. It is a plain diff, not a submission. The opt-in is a private `gi._gi.set_unref_in_main_context()` only to keep it small; the public API is up to you. It defers only when the opt-in is on, the current thread is not the one that enabled it, the current thread doesn't own the default main context, and the reference is likely the last one.

```diff
diff --git a/gi/gimodule.c b/gi/gimodule.c
index b44e3d9..57e2d49 100644
--- a/gi/gimodule.c
+++ b/gi/gimodule.c
@@ -1069,6 +1069,16 @@ _wrap_pygobject_new_full (PyObject *self, PyObject *args)
     return pygobject_new_full (obj, PyObject_IsTrue (steal), NULL);
 }
 
+static PyObject *
+pyg_set_unref_in_main_context (PyObject *self, PyObject *arg)
+{
+    int enabled = PyObject_IsTrue (arg);
+
+    if (enabled < 0) return NULL;
+    pygobject_set_unref_in_main_context (enabled);
+    Py_RETURN_NONE;
+}
+
 static PyMethodDef _gi_functions[] = {
     { "pygobject_new_full", (PyCFunction)_wrap_pygobject_new_full,
       METH_VARARGS },
@@ -1091,6 +1101,8 @@ static PyMethodDef _gi_functions[] = {
     { "io_channel_read", (PyCFunction)pyg_channel_read, METH_VARARGS },
     { "main_context_query", (PyCFunction)pyg_main_context_query,
       METH_VARARGS },
+    { "set_unref_in_main_context", (PyCFunction)pyg_set_unref_in_main_context,
+      METH_O },
     { "require_foreign", (PyCFunction)pygi_require_foreign,
       METH_VARARGS | METH_KEYWORDS },
     { "register_foreign", (PyCFunction)pygi_register_foreign, METH_NOARGS },
diff --git a/gi/pygobject-object.c b/gi/pygobject-object.c
index 4290071..3da7697 100644
--- a/gi/pygobject-object.c
+++ b/gi/pygobject-object.c
@@ -702,6 +702,58 @@ pygobject_watch_closure (PyObject *self, GClosure *closure)
 
 PYG_DEFINE_TYPE ("gi._gi.GObject", PyGObject_Type, PyGObject);
 
+/* Python's cyclic garbage collector runs in whichever thread allocates past
+ * its threshold, so tp_clear()/tp_dealloc() of a wrapper can run in a worker
+ * thread that never used the object. If the wrapper held the last reference,
+ * the object would be disposed and finalized in that thread, which GTK (and
+ * other main-thread-only libraries) do not support.
+ *
+ * When enabled, such a last reference is handed to the default main context
+ * instead. Opt-in: an application without a running main loop would keep
+ * these objects alive until it iterates the default context. */
+static GThread *unref_main_thread = NULL; /* NULL: disabled */
+
+void
+pygobject_set_unref_in_main_context (gboolean enabled)
+{
+    g_atomic_pointer_set (&unref_main_thread, enabled ? g_thread_self () : NULL);
+}
+
+static gboolean
+pygobject_deferred_unref_cb (gpointer obj)
+{
+    g_object_unref (obj);
+    return G_SOURCE_REMOVE;
+}
+
+/* Called without the GIL. */
+static void
+pygobject_unref (GObject *obj)
+{
+    GThread *main_thread = g_atomic_pointer_get (&unref_main_thread);
+    GMainContext *context = g_main_context_default ();
+    GSource *source;
+
+    /* ref_count is only a hint: another thread may drop its reference at
+     * any time. Deferring a reference that turns out not to be the last
+     * one only delays it; it never frees anything early. */
+    if (main_thread == NULL || main_thread == g_thread_self ()
+        || g_atomic_int_get (&obj->ref_count) > 1
+        || g_main_context_is_owner (context)) {
+        g_object_unref (obj);
+        return;
+    }
+
+    /* Not g_main_context_invoke(): it runs the callback right here when no
+     * thread currently owns the context. */
+    source = g_idle_source_new ();
+    g_source_set_priority (source, G_PRIORITY_DEFAULT);
+    g_source_set_callback (source, pygobject_deferred_unref_cb, obj, NULL);
+    g_source_set_static_name (source, "[pygobject] deferred unref");
+    g_source_attach (source, context);
+    g_source_unref (source);
+}
+
 static void
 pygobject_dealloc (PyGObject *self)
 {
@@ -826,7 +878,7 @@ pygobject_clear (PyGObject *self)
 
         g_object_set_qdata_full (self->obj, pygobject_wrapper_key, NULL, NULL);
         Py_BEGIN_ALLOW_THREADS;
-        g_clear_pointer (&self->obj, g_object_unref);
+        g_clear_pointer (&self->obj, pygobject_unref);
         Py_END_ALLOW_THREADS;
     }
     Py_CLEAR (self->inst_dict);
diff --git a/gi/pygobject-object.h b/gi/pygobject-object.h
index cb8c49e..92f1d3b 100644
--- a/gi/pygobject-object.h
+++ b/gi/pygobject-object.h
@@ -33,6 +33,7 @@ PyObject *pygobject_new (GObject *obj);
 PyObject *pygobject_new_full (GObject *obj, gboolean steal, gpointer g_class);
 PyTypeObject *pygobject_lookup_class (GType gtype);
 void pygobject_watch_closure (PyObject *self, GClosure *closure);
+void pygobject_set_unref_in_main_context (gboolean enabled);
 int pyg_object_register_types (PyObject *d);
 PyObject *pyg_object_new (PyGObject *self, PyObject *args, PyObject *kwargs);
 
```

### What I tested

All runs were under `xvfb-run` with temporary XDG directories, on Debian 13 (Python 3.13.5, GTK 4.18.6, GLib 2.84.4). `main` was built with meson against the Debian libraries (`-Dpycairo=disabled -Dtests=false`) and run from its install directory through `PYTHONPATH`.

| PyGObject | `deterministic` | `natural`, 30 s | `workaround`, 30 s |
|---|---|---|---|
| 3.50.0 (Debian) | 6 of 6 objects off the main thread, 3/3 runs | crash 3/3 | passes 3/3 |
| `main` 18f8d692 | 6 of 6 objects off the main thread, 3/3 runs | crash 3/3 | not run |
| `main` + patch, opt-in enabled (`--opt-in`) | passes 3/3 (6 of 6 objects on the main thread) | passes 3/3 (about 830 objects each, all on the main thread) | not run |
| `main` + patch, opt-in not enabled | not run | no crash in 30 s, but all 1914 objects finalized off the main thread (1 run) | not run |

The last row shows that the patch changes nothing unless the opt-in is enabled. I did not run PyGObject's own test suite with the patch.

The analysis, reproducer and illustrative patch were prepared with an AI assistant (Claude) and tested as described. I'm not a PyGObject developer: the patch only shows where the problem is and one way to address it. Please implement the fix as you see fit.
