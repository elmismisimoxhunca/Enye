"""Scenarios for the hygiene tests (run inside the editor)."""


def warm(s):
    """Start every subsystem that may spawn processes or threads: typing
    (markup worker, stats worker), optionally the preview (WebKit)."""
    yield from s.type("Hola **mundo** ", cps=30, where="end")
    if s.params.get("preview"):
        yield from s.toggle_preview(True)
        yield from s.wait(s.params.get("preview_wait", 4))
    yield from s.wait(0.5)


def report_dirs(s):
    """Record where the editor process thinks HOME/XDG dirs are, and which
    GSettings backend it uses."""
    from gi.repository import Gio, GLib
    yield 0.1
    s.record("dirs", {
        "home": GLib.get_home_dir(),
        "data": GLib.get_user_data_dir(),
        "state": GLib.get_user_state_dir(),
        "config": GLib.get_user_config_dir(),
        "cache": GLib.get_user_cache_dir(),
        "gsettings_backend": type(Gio.SettingsBackend.get_default()).__gtype__.name
        if hasattr(Gio.SettingsBackend, "get_default") else "?",
    })
