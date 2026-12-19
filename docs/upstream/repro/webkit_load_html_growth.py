"""WebKitGTK 2.54 (webkitgtk-6.0): the web process grows ~1 MB per
load_html of a ~100 KB page and gives nothing back until the system is
under memory pressure. With MemoryPressureSettings(memory_limit=300 MB)
on the context it stays bounded.

Run (isolated):  xvfb-run -a python3 webkit_load_html_growth.py [limit_mb] [seconds] [page.html]
Prints the web process RSS every 20 loads.
"""
import os
import sys
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import GLib, Gtk, WebKit  # noqa: E402

limit = int(sys.argv[1]) if len(sys.argv) > 1 else 0
seconds = int(sys.argv[2]) if len(sys.argv) > 2 else 300
para = "<p>" + "Lorem ipsum dolor sit amet, consectetur adipiscing elit. " * 12 + "</p>\n"
PAGE = None
if len(sys.argv) > 3:      # a page to load instead (e.g. pandoc --standalone --mathjax output)
    with open(sys.argv[3]) as f:
        PAGE = f.read()


def children_rss():
    out = {}
    todo = [os.getpid()]
    while todo:
        pid = todo.pop()
        try:
            for tid in os.listdir(f"/proc/{pid}/task"):
                with open(f"/proc/{pid}/task/{tid}/children") as f:
                    todo += [int(c) for c in f.read().split()]
            with open(f"/proc/{pid}/comm") as f:
                comm = f.read().strip()
            with open(f"/proc/{pid}/status") as f:
                rss = next(int(x.split()[1]) for x in f if x.startswith("VmRSS"))
        except (OSError, StopIteration):
            continue
        if comm.startswith("WebKitWebProc"):
            out[pid] = rss // 1024
    return out


app = Gtk.Application(application_id=f"org.example.WebKitGrowth{os.getpid()}")
state = {"n": 0}


def activate(app):
    win = Gtk.ApplicationWindow(application=app, default_width=600, default_height=800)
    kw = {}
    if limit:
        s = WebKit.MemoryPressureSettings.new()
        s.set_memory_limit(limit)
        s.set_poll_interval(5)
        kw["web_context"] = WebKit.WebContext(memory_pressure_settings=s)
    view = WebKit.WebView(**kw)
    if os.environ.get("WITH_SCRIPT"):     # Enye's scroll observer + message handlers
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "scroll.js")) as f:
            src = f.read()
        ucm = view.get_user_content_manager()
        ucm.add_script(WebKit.UserScript.new(src, WebKit.UserContentInjectedFrames.TOP_FRAME,
                                             WebKit.UserScriptInjectionTime.START, None, None))
        for name in ("scrollChanged", "rendered"):
            ucm.connect(f"script-message-received::{name}", lambda *a: None)
            ucm.register_script_message_handler(name, None)
    win.set_child(view)
    win.present()

    def load():
        state["n"] += 1
        if PAGE:
            html = PAGE.replace("</body>", f"<p>edit {state['n']}</p></body>")
        else:
            html = "<html><body>" + para * 150 + f"<p>edit {state['n']}</p></body></html>"
        view.load_html(html, "file://localhost/")
        if os.environ.get("WITH_SCRIPT"):
            view.evaluate_javascript(f"observer.setScrollScale({state['n'] % 10 / 10})", -1,
                                     None, None, None, None)
        if state["n"] % int(os.environ.get("EVERY", "20")) == 0:
            print(f"{state['n']} loads: web process RSS MB {children_rss()}", flush=True)
        return True

    GLib.timeout_add(int(os.environ.get("INTERVAL_MS", "500")), load)
    GLib.timeout_add_seconds(seconds, app.quit)


app.connect("activate", activate)
app.run([])
