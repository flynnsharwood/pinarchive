"""A page on localhost for labelling images as AI or not, to compare AI detectors with."""

import json
import re
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from .models import Label, utcnow
from .storage import sha256

TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
LABELS = ("ai", "real", "unsure")


def pick(root, hidden, count):
    """
    Half from folders with "ai" in their name, where most AI images should be, and half
    from everything else. Ordering by hash is random but the same on every start.
    Returns [(sha256, path)].
    """
    suspected, rest = {}, {}
    for base in (Path(root), Path(hidden)):
        for file in base.rglob("pinterest_*"):
            if file.suffix.lower() not in TYPES or not file.is_file():
                continue
            folders = "/".join(file.relative_to(base).parts[:-1]).lower()
            is_ai = "ai" in re.split(r"[^a-z0-9]+", folders)
            (suspected if is_ai else rest)[sha256(file)] = file
    for digest in suspected:
        rest.pop(digest, None)
    first = sorted(suspected.items())[: count // 2]
    return sorted(first + sorted(rest.items())[: count - len(first)])


def make_server(images, session_factory, port=0):
    """Returns (server, url). The url holds a token; nothing is served without it."""
    token = secrets.token_urlsafe(16)
    files = dict(images)

    class Handler(BaseHTTPRequestHandler):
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
                given.encode(), token.encode()
            ):
                return url.path
            self.reply(b"forbidden", "text/plain", 403)

        def do_GET(self):
            path = self.request_path()
            if path is None:
                return
            if path == "/":
                self.reply(PAGE.encode(), "text/html; charset=utf-8")
            elif path == "/images":
                with session_factory() as session:
                    done = dict(session.execute(select(Label.sha256, Label.label)).all())
                self.reply(json.dumps([[d, done.get(d)] for d in files]).encode())
            elif (file := files.get(path.removeprefix("/image/"))) and file.is_file():
                self.reply(file.read_bytes(), TYPES[file.suffix.lower()])
            else:
                self.reply(b"not found", "text/plain", 404)

        def do_POST(self):
            path = self.request_path()
            if path is None:
                return
            try:
                data = json.loads(self.rfile.read(min(int(self.headers["Content-Length"]), 1000)))
                digest, label = data["image"], data["label"]
            except (KeyError, TypeError, ValueError):
                digest = label = None
            if path != "/label" or digest not in files or label not in LABELS:
                return self.reply(b"bad request", "text/plain", 400)
            with session_factory.begin() as session:
                session.merge(Label(sha256=digest, label=label, labelled_at=utcnow()))
            self.reply(b"{}")

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server, f"http://127.0.0.1:{server.server_port}/?token={token}"


PAGE = """<!DOCTYPE html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>Label images</title>
<style>
  * { box-sizing: border-box }
  body { margin: 0; height: 100dvh; display: grid; grid-template-rows: auto 1fr auto;
         background: #282828; color: #ebdbb2; font: 16px system-ui, sans-serif }
  header, footer { display: flex; gap: 12px; align-items: center; justify-content: center;
                   padding: 12px; flex-wrap: wrap }
  main { min-height: 0; display: grid; place-items: center; padding: 0 12px }
  img { max-width: 100%; max-height: 100%; min-height: 0; object-fit: contain }
  progress { width: min(320px, 40vw); accent-color: #fabd2f }
  button { font: inherit; color: inherit; background: #3c3836; border: 1px solid #665c54;
           border-radius: 6px; padding: 10px 18px; cursor: pointer }
  button:hover { background: #504945 }
  button:disabled { opacity: .4; cursor: default }
  button.chosen { border-color: #fabd2f; box-shadow: 0 0 0 1px #fabd2f }
  kbd { font: 13px ui-monospace, monospace; color: #bdae93; margin-left: 8px }
  #error { color: #fb4934 }
</style>
<header>
  <progress id="bar" value="0" max="1"></progress><span id="count"></span>
  <span id="error" role="alert"></span>
</header>
<main><img id="image" alt="Image to label"><p id="done" hidden>All labelled. You can close
this page and stop the server with Ctrl+C.</p></main>
<footer>
  <button id="back">Back<kbd>&larr;</kbd></button>
  <button data-label="ai">AI<kbd>1</kbd></button>
  <button data-label="real">Not AI<kbd>2</kbd></button>
  <button data-label="unsure">Unsure<kbd>3</kbd></button>
</footer>
<script>
const $ = id => document.getElementById(id);
const url = path => path + location.search;
const buttons = [...document.querySelectorAll("[data-label]")];
let images = [], at = 0, busy = false;

function show() {
  const done = images.filter(i => i[1]).length, end = at >= images.length;
  $("bar").max = images.length || 1; $("bar").value = done;
  $("count").textContent = `${done} of ${images.length}`;
  $("image").hidden = end; $("done").hidden = !end; $("back").disabled = at === 0;
  for (const b of buttons) {
    b.disabled = end;
    b.classList.toggle("chosen", !end && b.dataset.label === images[at][1]);
  }
  if (end) return;
  $("image").src = url("/image/" + images[at][0]);
  if (images[at + 1]) new Image().src = url("/image/" + images[at + 1][0]);
}
async function label(value) {
  if (busy || at >= images.length) return;
  busy = true;
  try {
    const r = await fetch(url("/label"), {method: "POST",
      body: JSON.stringify({image: images[at][0], label: value})});
    if (!r.ok) throw new Error(r.status);
    images[at][1] = value; at++; $("error").textContent = "";
    show();
  } catch (e) { $("error").textContent = "Not saved. Is the server still running?"; }
  busy = false;
}
function back() { if (!busy && at > 0) { at--; show(); } }
for (const b of buttons) b.onclick = () => { b.blur(); label(b.dataset.label); };
$("back").onclick = back;
onkeydown = e => {
  if (e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === "ArrowLeft") back();
  else if ("123".includes(e.key)) label(buttons[e.key - 1].dataset.label);
};
fetch(url("/images")).then(r => r.json()).then(list => {
  images = list; at = list.findIndex(i => !i[1]); if (at < 0) at = list.length;
  show();
}).catch(() => { $("error").textContent = "Could not load the images."; });
</script>
</html>
"""
