# Copyright (C) 2026, Sebastián Rodrigo <srodrigo@3clics.lat>
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License version 3, as published
# by the Free Software Foundation.
"""The preview never loads anything from the network.

pandoc's default HTML template (Debian 13, pandoc 3.1.11) puts
<script src="https://polyfill.io/..."> in every page with math: a domain
taken over in 2024 to serve malicious JavaScript. Enye uses its own
template without it, and the preview's web view sends every network
request to a closed local proxy. Here a local HTTP server stands in for
"the network": the document references it in an image, a raw script and a
stylesheet, and the server must see no request at all."""

import http.server
import re
import socketserver
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCEN = f"{HERE / 'scenarios_preview.py'}"


class _Server:
    def __init__(self):
        hits = self.hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"/* */")

            def log_message(self, *args):
                pass

        self.httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.mark.gui
@pytest.mark.parametrize("security", ["restricted", "unrestricted"])
def test_preview_makes_no_network_requests(editor, tmp_path, record, security):
    server = _Server()
    try:
        url = f"http://127.0.0.1:{server.port}"
        doc = tmp_path / "math.md"
        doc.write_text(
            "# Física\n\nLa energía: $E = mc^2$, y\n\n$$\\int_0^1 x\\,dx = \\frac{1}{2}$$\n\n"
            f"![remote]({url}/image.png)\n\n"
            f'<script src="{url}/script.js"></script>\n\n'
            f'<link rel="stylesheet" href="{url}/style.css">\n\n'
            f'<img src="{url}/raw.png">\n', encoding="utf-8")
        res = editor.run(SCEN + ":preview_offline", doc, timeout=240,
                         params={"security": security})
        record(f"preview offline ({security})", res)
        assert res.ok, res.describe()
        assert res.data["custom"].get("rendered"), "the preview did not render"
        pages = res.data["custom"].get("pages") or []
        assert pages, "no page was handed to the web view"
        for page in pages:
            assert "polyfill" not in page
            # Remote scripts or stylesheets other than the document's own
            # (raw HTML is kept in the unrestricted preview; it is blocked
            # below, at the network level).
            remote = [m.group(1) for m in re.finditer(
                r"""<(?:script|link)[^>]*\s(?:src|href)\s*=\s*["']?(https?://[^"' >]+)""",
                page, re.I) if not m.group(1).startswith(url)]
            assert not remote, f"remote script/stylesheet in the preview: {remote}"
        assert server.hits == [], f"the preview reached the network: {server.hits}"
    finally:
        server.close()
