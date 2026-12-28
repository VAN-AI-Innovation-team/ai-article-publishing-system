"""Serve a folder of sample sites on 127.0.0.1 for offline demos and tests.

``<folder>/<host>/<path>`` answers ``http://<host>/<path>``. Host folders must
use the reserved ``.test`` domain, so a fixture can never stand for a real site.
"""

from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator
from urllib.parse import unquote, urlsplit
import threading

_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".xml": "application/rss+xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


@contextmanager
def serve_fixtures(folder: str | Path) -> Iterator[dict[str, tuple[str, int]]]:
    """Yield the host map expected by ``SafeHttpClient(fixture_hosts=...)``."""

    root = Path(folder).resolve()
    hosts = sorted(path.name for path in root.iterdir() if path.is_dir())
    if not hosts or any(not host.endswith(".test") for host in hosts):
        raise ValueError("Every fixture host folder must end in .test")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # noqa: ANN002
            pass

        def do_GET(self) -> None:  # noqa: N802
            host = (self.headers.get("Host") or "").split(":", 1)[0]
            path = unquote(urlsplit(self.path).path).lstrip("/")
            if not path or path.endswith("/"):
                path += "index.html"
            target = (root / host / path).resolve() if host in hosts else root
            if not target.is_relative_to(root / host) or not target.is_file():
                self.send_error(404)
                return
            body = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", _TYPES.get(target.suffix, "application/octet-stream"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        yield {host: ("127.0.0.1", server.server_address[1]) for host in hosts}
    finally:
        server.shutdown()
        server.server_close()
