# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License version 3, as published
# by the Free Software Foundation.
"""Preview scenarios (run inside the editor process)."""


def preview_offline(s):
    """Show the preview of the document and record every HTML page Enye
    handed to the web view, plus whether it rendered."""
    w = s.window
    ph = w.preview_handler
    pages = []
    orig_show = ph._PreviewHandler__show

    def spy(html=None, step=None, *args):
        if html is not None:
            pages.append(html)
        return orig_show(html, step, *args) if step is not None else orig_show(html)
    ph._PreviewHandler__show = spy
    yield from s.toggle_preview(True, label="preview_on")
    if s.params.get("security") == "restricted":
        w.load_restricted_preview()
    elif s.params.get("security") == "unrestricted":
        w.load_preview()
    yield from s.until(lambda: ph.preview_visible, timeout=60)
    yield s.params.get("after_s", 3.0)
    s.record("rendered", ph.preview_visible)
    s.record("pages", pages)
    yield from s.toggle_preview(False, label="preview_off")
