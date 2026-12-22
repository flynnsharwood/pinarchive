"""Answers the userscript, on this computer only: what is archived, and what matches a page."""

import json
import logging
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from .copies import check_url, record
from .fetch import FetchError
from .looks import Index, update_fingerprints
from .models import Board, BoardPin, File

log = logging.getLogger(__name__)
SCRIPT = Path(__file__).with_name("pinarchive.user.js")
PINIMG = re.compile(r"/([0-9a-f]{32})\.\w+$")
MAX_IMAGES = 150
REFRESH = 600  # seconds


def load_token(path):
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(secrets.token_urlsafe(24))
    return path.read_text().strip()


class Archive:
    def __init__(self, session_factory, root, hidden, mirrors=None):
        self.session_factory = session_factory
        self.root, self.hidden, self.mirrors = Path(root), Path(hidden), mirrors
        self.lock = threading.Lock()
        self.checked = 0.0
        self.refresh()

    def refresh(self):
        """Pick up what was archived since. The server may run for weeks."""
        with self.lock:
            if self.checked and time.monotonic() - self.checked < REFRESH:
                return
            with self.session_factory() as session:
                if update_fingerprints(session, self.root, self.hidden) or not self.checked:
                    self.index = Index(session, self.root, self.hidden)
            self.checked = time.monotonic()

    def archived(self, pins, images):
        """
        pins: Pinterest pin ids. images: hashes from pinimg.com urls, which are the same for
        every pin of an image. Returns {id or hash: [folders]}.
        """
        found = {}
        with self.session_factory() as session:
            for pin_id, path in session.execute(
                select(File.pin_id, File.path).where(File.pin_id.in_(pins))
            ):
                found.setdefault(pin_id, set()).add(self._place(path))
            # in ai/delete/move sections: known, but not downloaded
            for pin_id, board, section in session.execute(
                select(BoardPin.pin_id, Board.name, BoardPin.section_title)
                .join(Board, Board.id == BoardPin.board_id)
                .where(BoardPin.pin_id.in_(pins), BoardPin.removed_at.is_(None))
            ):
                if pin_id not in found:
                    found[pin_id] = {f"{board}/{section} (not downloaded)"}
            if images:
                for url, path in session.execute(
                    select(File.source_url, File.path).where(File.source_url.contains("pinimg"))
                ):
                    if (m := PINIMG.search(url)) and m[1] in images:
                        found.setdefault(m[1], set()).add(self._place(path))
        return {key: sorted(places) for key, places in found.items()}

    def _place(self, path):
        folder = path.rsplit("/", 1)[0]
        return folder if (self.root / path).is_file() else f"{folder} (hidden)"

    def match(self, page, images):
        """images: [[urls of one image, best first]]. Returns a result or None for each."""
        self.refresh()
        with ThreadPoolExecutor(6) as pool:
            return list(pool.map(lambda urls: self._match(page, urls), images))

    def _match(self, page, urls):
        for url in urls[:3]:
            try:
                checked = check_url(url, self.index)
            except FetchError as exc:
                log.debug("%s: %s", url, exc)
                continue
            if checked is None:
                return None
            match, image, final = checked
            with self.lock, self.session_factory.begin() as session:
                return record(session, self.mirrors, match, image, final, "userscript", page)
        return {"error": "could not be downloaded"}


def text_list(value, limit):
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("expected a list of strings")
    return value[:limit]


def make_server(archive, token, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, data, status=200, content_type="application/json"):
            body = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def allowed(self, given):
            host = self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
            if host and secrets.compare_digest(given.encode(), token.encode()):
                return True
            self.reply({"error": "forbidden"}, 403)
            return False

        def do_GET(self):  # Tampermonkey offers to install urls that end in .user.js
            url = urlsplit(self.path)
            if self.allowed(parse_qs(url.query).get("token", [""])[0]):
                if url.path != "/pinarchive.user.js":
                    return self.reply({"error": "not found"}, 404)
                script = SCRIPT.read_text(encoding="utf-8")
                script = script.replace("__TOKEN__", token)
                script = script.replace("__PORT__", str(self.server.server_port))
                self.reply(script.encode(), content_type="text/javascript; charset=utf-8")

        def do_POST(self):
            if not self.allowed(self.headers.get("X-Pinarchive-Token", "")):
                return
            try:
                size = int(self.headers.get("Content-Length", 0))
                if size > 2_000_000:
                    raise ValueError("too large")
                data = json.loads(self.rfile.read(size))
                if self.path == "/archived":
                    answer = archive.archived(
                        text_list(data["pins"], 1000), set(text_list(data["images"], 1000))
                    )
                elif self.path == "/match":
                    images = [text_list(urls, 3) for urls in data["images"][:MAX_IMAGES]]
                    answer = archive.match(str(data["page"])[:2000], images)
                else:
                    return self.reply({"error": "not found"}, 404)
            except (KeyError, TypeError, ValueError) as exc:
                return self.reply({"error": f"bad request: {exc}"}, 400)
            except Exception:
                log.exception("%s failed", self.path)
                return self.reply({"error": "failed, see the server's output"}, 500)
            self.reply(answer)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
