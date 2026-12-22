"""A page on localhost that only the holder of its url can open. For "label" and "older"."""

import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


class PageHandler(BaseHTTPRequestHandler):
    token = None  # set by start()

    def log_message(self, *args):
        pass

    def reply(self, body, content_type="application/json", status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def request_path(self):
        """The path, or None (after answering 403) for anything but our own page."""
        url = urlsplit(self.path)
        given = parse_qs(url.query).get("token", [""])[0]
        host = self.headers.get("Host", "")
        if host == f"127.0.0.1:{self.server.server_port}" and secrets.compare_digest(
            given.encode(), self.token.encode()
        ):
            return url.path
        self.reply(b"forbidden", "text/plain", 403)

    def read_json(self, limit=1000):
        """The request's data as a dict; {} if it isn't one."""
        try:
            data = json.loads(self.rfile.read(min(int(self.headers["Content-Length"]), limit)))
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}


def start(handler, port=0):
    """Returns (server, url). The url holds a token; nothing is served without it."""
    handler.token = secrets.token_urlsafe(16)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    return server, f"http://127.0.0.1:{server.server_port}/?token={handler.token}"
