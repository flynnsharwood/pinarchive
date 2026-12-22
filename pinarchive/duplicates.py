"""Finds pins saved more than once in one place on Pinterest, and removes the extra ones there."""

import html
import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select

from .models import BoardPin, File, utcnow
from .storage import find_file
from .sync import check_id

PIN = "https://www.pinterest.com/pin/{}/"


@dataclass
class Group:
    board: str
    section: str
    file: Path  # the image, on disk
    keep: dict
    extra: list = field(default_factory=list)


def list_pins(clients):
    """Every pin as a small dict. clients: {username: PinterestClient}. Errors are raised."""
    pins, done = [], set()
    for username, client in clients.items():
        for board in client.list_boards(username):
            if board["id"] in done:
                continue
            done.add(board["id"])
            for pin, section in client.list_pins_by_section(board["id"], board["url"]):
                if not pin.get("id") or pin.get("type", "pin") != "pin":
                    continue
                check_id(pin["id"])
                pins.append(
                    {
                        "id": str(pin["id"]),
                        "board": board["url"],
                        "section_id": section["id"] if section else "",
                        "section": (section.get("title") or "") if section else "",
                        "pinner": (pin.get("pinner") or {}).get("username"),
                        "title": pin.get("title") or pin.get("grid_title") or "",
                        "description": (pin.get("description") or "").strip(),
                        "link": pin.get("link") or "",
                        "created": pin.get("created_at"),
                    }
                )
    return pins


def find_duplicates(session, root, hidden, pins):
    """
    Groups of pins with identical files in the same board and section. Keeps the pin with the
    most information, then the oldest. Pins that are not completely archived are left out.
    """
    incomplete = set(session.scalars(select(BoardPin.pin_id).where(~BoardPin.complete)))
    files = defaultdict(dict)
    for pin_id, digest, path in session.execute(select(File.pin_id, File.sha256, File.path)):
        if file := find_file(root, hidden, path):
            files[pin_id][digest] = file

    same = defaultdict(dict)
    for pin in pins:
        if pin["id"] in files and pin["id"] not in incomplete:
            key = pin["board"], pin["section_id"], frozenset(files[pin["id"]])
            same[key][pin["id"]] = pin

    def value(pin):
        known = sum(bool(pin[k]) for k in ("link", "title", "description"))
        return -known, len(pin["id"]), pin["id"]

    groups = []
    for group in same.values():
        if len(group) > 1:
            keep, *extra = sorted(group.values(), key=value)
            file = next(iter(files[keep["id"]].values()))
            groups.append(Group(keep["board"], keep["section"], file, keep, extra))
    return sorted(groups, key=lambda g: (g.board, g.section, g.keep["id"]))


def remove(groups, clients, log_path, limit=None):
    """
    Delete the extra pins on Pinterest. Yields (pin, "removed" or "needs login as X").
    Every pin's details are written to log_path first. Raises on any unexpected answer.
    """
    count = 0
    for group in groups:
        for pin in group.extra:
            # a pin can be removed by who saved it, or by the owner of the board
            owner = group.board.strip("/").split("/")[0]
            able = [clients[u] for u in (pin["pinner"], owner) if u in clients]
            if not able:
                yield pin, f"needs login as {pin['pinner']}"
                continue
            if limit is not None and count >= limit:
                return
            client = able[0]
            if not client.pin_exists(group.keep["id"]):
                raise RuntimeError(f"the pin to keep is gone: {PIN.format(group.keep['id'])}")
            entry = {"at": utcnow().isoformat(), "kept": group.keep["id"], "file": str(group.file)}
            with open(log_path, "a", encoding="utf-8") as log:
                log.write(json.dumps({**entry, **pin}, ensure_ascii=False) + "\n")
            client.delete_pin(pin["id"])
            if client.pin_exists(pin["id"]):
                raise RuntimeError(f"still there after deleting: {PIN.format(pin['id'])}")
            count += 1
            yield pin, "removed"


def write_page(groups, status, path):
    """status: {pin id: text}."""

    def link(pin, text):
        return (
            f'<a href="{html.escape(PIN.format(pin["id"]))}" target="_blank">{html.escape(text)}</a>'
        )

    rows, place = [], None
    for group in groups:
        here = group.board.strip("/") + (f" / {group.section}" if group.section else "")
        if here != place:
            place = here
            count = sum(
                len(g.extra) for g in groups if (g.board, g.section) == (group.board, group.section)
            )
            rows.append(f"<h2>{html.escape(here)} <small>{count} extra</small></h2>")
        extra = "".join(
            f"<li>{link(p, p['id'])} saved by {html.escape(str(p['pinner']))}"
            f" <b>{html.escape(status.get(p['id'], ''))}</b></li>"
            for p in group.extra
        )
        rows.append(
            f'<article><img loading="lazy" alt="" src="{html.escape(group.file.as_uri())}"><div>'
            f"<p>Keep {link(group.keep, group.keep['id'])}</p>Extra<ul>{extra}</ul></div></article>"
        )
    total = sum(len(g.extra) for g in groups)
    Path(path).write_text(
        f"""<!DOCTYPE html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>Duplicate pins</title><style>
body{{margin:0 auto;max-width:1000px;padding:24px 16px;background:#282828;color:#ebdbb2;
font:15px/1.5 system-ui,sans-serif}} a{{color:#fabd2f}} small{{color:#bdae93;font-weight:400}}
article{{display:flex;gap:16px;padding:12px 0;border-top:1px solid #504945}}
img{{width:110px;height:140px;object-fit:contain;flex:none}} p,ul{{margin:0 0 6px}}
li{{overflow-wrap:anywhere}}</style><h1>Duplicate pins</h1>
<p>{total} extra pins in {len(groups)} groups. Identical files in the same board and section.</p>
{"".join(rows)}</html>""",
        encoding="utf-8",
    )
