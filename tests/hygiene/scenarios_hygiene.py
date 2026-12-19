"""Scenarios for the hygiene tests (run inside the editor)."""


def warm(s):
    """Start every subsystem that may spawn processes or threads: typing
    (markup worker, stats worker), optionally the preview (WebKit)."""
    yield from s.type("Hola **mundo** ", cps=30, where="end")
    if s.params.get("preview"):
        yield from s.toggle_preview(True)
        yield from s.wait(s.params.get("preview_wait", 4))
    yield from s.wait(0.5)
