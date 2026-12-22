"""A page on localhost that shows missing older pins one at a time, to add them to the archive."""

import json
import os
import shutil
import threading
from pathlib import Path

from .local import PageHandler, start
from .models import utcnow
from .older import MISSING, details, pin_of
from .storage import folder_kind
from .violations import WITHHELD

CONTENT = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".gif": "image/gif", ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
}  # fmt: skip


class ChoiceError(Exception):
    """The message is shown on the page."""


class Chooser:
    """
    found: {sha256: Old} from compare(). Adding copies a picture; the older download is never
    changed. An added picture that is then skipped is moved to `undone`, not deleted.
    log_path keeps every choice, so that the next start continues where this one stopped.
    """

    def __init__(self, found, older, root, log_path, undone, reasons=None):
        self.older, self.root = Path(older), Path(root)
        self.log_path, self.undone = Path(log_path), Path(undone)
        self.lock = threading.Lock()
        self.added = {}  # sha256 -> path, in this session
        self.choices = {}
        if self.log_path.exists():
            for line in self.log_path.read_text(encoding="utf-8").splitlines():
                entry = json.loads(line)
                self.choices[entry["image"]] = entry["choice"]
        self.files, self.items = {}, []
        for digest, old in found.items():
            if old.status != MISSING:
                continue
            files = [p for p in old.files if folder_kind(*self.folder_of(p).parts[1:]) is None]
            pins = [pin for pin in map(pin_of, old.files) if pin]
            reason = next((reasons[p] for p in pins if p in reasons), "") if reasons else ""
            if not files or reason.lower() in WITHHELD:
                continue
            file = min(files, key=lambda p: (len(p.name), str(p)))  # not "... - Copy.jpg"
            self.files[digest] = file
            info = next(filter(None, map(details, old.files)), {})
            title = info.get("title") or info.get("grid_title")
            self.items.append(
                {
                    "image": digest,
                    "video": CONTENT[file.suffix.lower()].startswith("video"),
                    "folder": str(self.folder_of(file)),
                    "name": file.name,
                    "title": title.strip() if isinstance(title, str) else "",
                    "pin": pins[0] if pins else "",
                    "reason": reason,
                }
            )
        self.items.sort(key=lambda item: (item["folder"], item["name"]))

    def folder_of(self, file):
        return file.parent.relative_to(self.older)

    def folders(self):
        """Folders of the archive that pictures can be added to."""
        every = (p.relative_to(self.root) for p in self.root.rglob("*") if p.is_dir())
        return sorted(
            str(p) for p in every if len(p.parts) > 1 and folder_kind(*p.parts[1:]) is None
        )

    def state(self):
        # a picture added in an earlier session and now missing again can be chosen again
        chosen = {
            d: c for d, c in self.choices.items() if c == "skip" or (c == "add" and d in self.added)
        }
        items = [{**item, "choice": chosen.get(item["image"])} for item in self.items]
        for item in items:
            if path := self.added.get(item["image"]):
                item["folder"] = str(path.parent.relative_to(self.root))
        return {"items": items, "folders": self.folders()}

    def target(self, digest, folder):
        parts = Path(folder).parts
        if (
            len(parts) < 2
            or Path(folder).is_absolute()
            or any(part.startswith(".") for part in parts)
            or not (self.root / folder).resolve().is_relative_to(self.root.resolve())
        ):
            raise ChoiceError("Write the folder as account/board or account/board/section.")
        if folder_kind(*parts[1:]):
            raise ChoiceError("tidy would hide it again: the folder's name has ai, delete or move.")
        return self.root / folder / self.files[digest].name

    def choose(self, digest, choice, folder=""):
        with self.lock:
            current = self.added.get(digest)
            entry = {"at": utcnow().isoformat(), "image": digest, "choice": choice}
            if choice == "add":
                target = self.target(digest, folder)
                if current != target:
                    if target.exists():
                        raise ChoiceError("That folder already has another file with this name.")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if current:
                        os.rename(current, target)
                    else:
                        part = target.with_name(target.name + ".part")
                        shutil.copy2(self.files[digest], part)
                        os.rename(part, target)
                    self.added[digest] = target
                entry |= {"from": str(self.files[digest]), "to": str(target)}
            elif current:
                aside = self.undone / current.relative_to(self.root)
                aside.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(current, aside)
                del self.added[digest]
                entry |= {"from": str(current), "to": str(aside)}
            self.choices[digest] = choice
            with open(self.log_path, "a", encoding="utf-8") as log:
                log.write(json.dumps(entry, ensure_ascii=False) + "\n")


def make_server(chooser, port=0):
    class Handler(PageHandler):
        def do_GET(self):
            path = self.request_path()
            if path is None:
                return
            if path == "/":
                self.reply(PAGE.encode(), "text/html; charset=utf-8")
            elif path == "/items":
                self.reply(json.dumps(chooser.state()).encode())
            elif (file := chooser.files.get(path.removeprefix("/image/"))) and file.is_file():
                self.reply(file.read_bytes(), CONTENT[file.suffix.lower()])
            else:
                self.reply(b"not found", "text/plain", 404)

        def do_POST(self):
            path = self.request_path()
            if path is None:
                return
            data = self.read_json(limit=5000)
            digest, choice, folder = (data.get(k) for k in ("image", "choice", "folder"))
            if (
                path != "/choose"
                or not isinstance(digest, str)
                or digest not in chooser.files
                or choice not in ("add", "skip")
                or not isinstance(folder, str)
            ):
                return self.reply(b"bad request", "text/plain", 400)
            try:
                chooser.choose(digest, choice, folder.strip())
            except ChoiceError as exc:
                return self.reply(str(exc).encode(), "text/plain; charset=utf-8", 409)
            except OSError as exc:
                return self.reply(f"Not saved: {exc}".encode(), "text/plain; charset=utf-8", 500)
            self.reply(b"{}")

    return start(Handler, port)


PAGE = """<!DOCTYPE html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>Add older pins</title>
<style>
  * { box-sizing: border-box }
  body { margin: 0; height: 100dvh; display: grid; grid-template-rows: auto 1fr auto auto;
         background: #282828; color: #ebdbb2; font: 16px system-ui, sans-serif }
  header, footer, #about { display: flex; gap: 8px 14px; align-items: center;
         justify-content: center; padding: 10px 12px; flex-wrap: wrap }
  main { min-height: 0; display: grid; place-items: center; padding: 0 12px }
  main > * { max-width: 100%; max-height: 100%; min-height: 0; object-fit: contain }
  [hidden] { display: none !important }
  progress { width: min(320px, 40vw); accent-color: #fabd2f }
  button, input { font: inherit; color: inherit; background: #3c3836; border: 1px solid #665c54;
           border-radius: 6px; padding: 10px 18px }
  button { cursor: pointer }
  button:hover { background: #504945 }
  button:disabled { opacity: .4; cursor: default }
  button.chosen { border-color: #fabd2f; box-shadow: 0 0 0 1px #fabd2f }
  input { width: min(420px, 90vw); padding: 10px 12px }
  kbd { font: 13px ui-monospace, monospace; color: #bdae93; margin-left: 8px }
  a { color: #fabd2f } small { color: #bdae93 } #error, #reason { color: #fb4934 }
  #title { max-width: 60ch; overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
</style>
<header>
  <progress id="bar" value="0" max="1"></progress><span id="count"></span>
  <span id="error" role="alert"></span>
</header>
<main><img id="image" alt="Older pin"><video id="video" controls loop muted hidden></video>
<p id="done" hidden>That was the last one. You can close this page and stop the server with
Ctrl+C.</p></main>
<div id="about"><span id="title"></span><span id="reason"></span>
<a id="pin" target="_blank" rel="noreferrer">Pin</a></div>
<footer>
  <button id="back">Back<kbd>&larr;</kbd></button>
  <button data-choice="skip">Skip<kbd>1</kbd></button>
  <button data-choice="add">Add to<kbd>2</kbd></button>
  <input id="folder" list="folders" aria-label="Folder in the archive" spellcheck="false">
  <datalist id="folders"></datalist><small id="new">new folder</small>
</footer>
<script>
const $ = id => document.getElementById(id);
const url = path => path + location.search;
const buttons = [...document.querySelectorAll("[data-choice]")];
const instead = {}; // older folder -> the folder chosen for it last
let items = [], folders = new Set(), at = 0, busy = false;

function markNew() { $("new").hidden = at >= items.length || folders.has($("folder").value.trim()); }
function listFolders() {
  $("folders").replaceChildren(...[...folders].sort().map(f => new Option(f, f)));
}
function show() {
  const end = at >= items.length, item = items[at];
  const count = c => items.filter(i => i.choice === c).length;
  $("bar").max = items.length || 1; $("bar").value = count("add") + count("skip");
  $("count").textContent = `${count("add") + count("skip")} of ${items.length}, ${count("add")} added`;
  $("video").pause(); $("error").textContent = "";
  $("image").hidden = end || item.video; $("video").hidden = end || !item.video;
  $("done").hidden = !end; $("about").hidden = end; $("back").disabled = at === 0;
  $("folder").disabled = end;
  for (const b of buttons) {
    b.disabled = end;
    b.classList.toggle("chosen", !end && b.dataset.choice === item.choice);
  }
  if (!end) {
    $(item.video ? "video" : "image").src = url("/image/" + item.image);
    $("title").textContent = item.title || item.name;
    $("reason").textContent = item.reason && "Pinterest flagged it: " + item.reason;
    $("pin").hidden = !item.pin;
    $("pin").href = "https://www.pinterest.com/pin/" + item.pin + "/";
    $("folder").value = item.to || instead[item.folder] || item.folder;
    const next = items[at + 1];
    if (next && !next.video) new Image().src = url("/image/" + next.image);
  }
  markNew();
}
async function choose(choice) {
  if (busy || at >= items.length) return;
  busy = true;
  const item = items[at], folder = $("folder").value.trim();
  try {
    const r = await fetch(url("/choose"), {method: "POST",
      body: JSON.stringify({image: item.image, choice, folder})});
    if (!r.ok) $("error").textContent = await r.text();
    else {
      item.choice = choice; item.to = choice === "add" ? folder : "";
      if (choice === "add") { instead[item.folder] = folder; folders.add(folder); listFolders(); }
      at++; show();
    }
  } catch (e) { $("error").textContent = "Not saved. Is the server still running?"; }
  busy = false;
}
function back() { if (!busy && at > 0) { at--; show(); } }
for (const b of buttons) b.onclick = () => { b.blur(); choose(b.dataset.choice); };
$("back").onclick = back;
$("folder").oninput = markNew;
onkeydown = e => {
  if (e.target === $("folder")) { if (e.key === "Enter" || e.key === "Escape") e.target.blur(); return; }
  if (e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === "ArrowLeft") { e.preventDefault(); back(); }
  else if (e.key === "1") choose("skip");
  else if (e.key === "2") choose("add");
};
fetch(url("/items")).then(r => r.json()).then(data => {
  items = data.items; folders = new Set(data.folders); listFolders();
  at = items.findIndex(i => !i.choice); if (at < 0) at = items.length;
  show();
}).catch(() => { $("error").textContent = "Could not load the pictures."; });
</script>
</html>
"""
