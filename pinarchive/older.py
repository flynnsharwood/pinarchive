"""Compares an older download with the archive: which of its pictures are missing? Moves nothing."""

import html
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from sqlalchemy import select

from .deleted import PREFIX, pin_id_of
from .looks import HASH_DISTANCE, TYPES, open_image, phash, same_picture
from .models import Fingerprint, Violation
from .pages import PIN, data_attributes, options, web_link, write
from .storage import sha256
from .violations import WITHHELD

log = logging.getLogger(__name__)
VIDEOS = {".mp4", ".webm", ".mov"}
MEDIA = TYPES | VIDEOS | {".gif"}
MISSING, AGAIN, HIDDEN = "Missing", "Saved as another pin", "In the hidden folder"


@dataclass
class Old:
    """One picture; files are its copies in the older download."""

    files: list = field(default_factory=list)
    status: str = MISSING
    match: Path | None = None


def media_files(folder):
    return [
        p for p in sorted(Path(folder).rglob("*")) if p.is_file() and p.suffix.lower() in MEDIA
    ]


def pin_of(file):
    """The pin id, or None if the name has none."""
    if not file.name.startswith(PREFIX):
        return None
    return re.sub(r" - Copy.*$", "", pin_id_of(file))


def fingerprint(file):
    if file.suffix.lower() not in TYPES:
        return None
    try:
        return phash(open_image(file))
    except OSError as exc:
        log.warning("%s: %s", file, exc)
        return None


def compare(session, older, root, hidden):
    """{sha256: Old} of every picture in older whose pin is not in root."""
    here, away = media_files(root), media_files(hidden)
    pins_here = {pin_of(p) for p in here} - {None}
    pins_away = {pin_of(p): p for p in away}
    todo = [p for p in media_files(older) if pin_of(p) not in pins_here]

    with ThreadPoolExecutor() as pool:
        archive = here + away  # files in root first, so that they win
        digests = dict(zip(archive, pool.map(sha256, archive)))
        by_digest = {}
        for file, digest in digests.items():
            by_digest.setdefault(digest, file)

        found = {}
        for file, digest in zip(todo, pool.map(sha256, todo)):
            found.setdefault(digest, Old()).files.append(file)

        known = {
            digest: int(value, 16)
            for digest, value in session.execute(select(Fingerprint.sha256, Fingerprint.phash))
        }
        new = [digest for digest in by_digest if digest not in known]
        hashed = pool.map(fingerprint, [by_digest[digest] for digest in new])
        known.update((d, h) for d, h in zip(new, hashed) if h is not None)
        looks = [(by_digest[d], h) for d, h in known.items() if d in by_digest]
        hashes = np.array([h for _, h in looks], dtype=np.uint64)

        def match(item):
            digest, old = item
            if digest in by_digest:
                return by_digest[digest]
            file = old.files[0]
            if file.suffix.lower() not in TYPES or not looks:
                return None
            try:
                image = open_image(file)
            except OSError as exc:
                log.warning("%s: %s", file, exc)
                return None
            distance = np.bitwise_count(hashes ^ np.uint64(phash(image)))
            matches = []
            for i in np.argsort(distance, kind="stable")[:20]:
                if distance[i] > HASH_DISTANCE:
                    break
                if same_picture(image, open_image(looks[i][0])):
                    matches.append(looks[i][0])
            return min(matches, key=lambda p: not p.is_relative_to(root), default=None)

        for old, file in zip(found.values(), pool.map(match, found.items())):
            if file is None:
                file = next((pins_away[pin_of(p)] for p in old.files if pin_of(p) in pins_away), None)
            if file is not None:
                old.match = file
                old.status = AGAIN if file.is_relative_to(root) else HIDDEN
    return found


def details(file):
    """What gallery-dl wrote next to the file: title, link. {} without it."""
    try:
        data = json.loads(file.with_name(file.name + ".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def card(old, older, reasons):
    file = old.files[0]
    pins = list(dict.fromkeys(filter(None, map(pin_of, old.files))))
    folders = list(dict.fromkeys(str(p.parent.relative_to(older)) for p in old.files))
    reason = next((reasons[p] for p in pins if p in reasons), None)
    uri = html.escape(file.as_uri())
    if reason and reason.lower() in WITHHELD:
        picture = "<span>Picture left out on purpose</span>"
    elif file.suffix.lower() in VIDEOS:
        picture = f'<video controls preload="none" src="{uri}"></video>'
    else:
        picture = f'<a href="{uri}" target="_blank"><img loading="lazy" alt="" src="{uri}"></a>'
    info = next(filter(None, map(details, old.files)), {})
    title = info.get("title") or info.get("grid_title") or ""
    title = title.strip() if isinstance(title, str) else ""
    links = [web_link(PIN.format(p), f"Pin {p}") for p in pins]
    if isinstance(info.get("link"), str):
        links.append(web_link(info["link"], "Source"))
    if old.match:
        links.append(
            f'<a href="{html.escape(old.match.as_uri())}" target="_blank">The archive\'s file</a>'
        )
    attributes = data_attributes(
        status=old.status,
        account=Path(folders[0]).parts[0] if Path(folders[0]).parts else "",
        folder=folders[0],
        type="Video" if file.suffix.lower() in VIDEOS else "Picture",
    )
    lines = [html.escape(folder) for folder in folders]
    if reason:
        lines.append(f'<span class="removed">Pinterest flagged it: {html.escape(reason)}</span>')
    return (
        f'<article{attributes}><div class="picture">{picture}</div>'
        f"<h2>{html.escape(title or file.name)}</h2><p>{old.status}</p>"
        + "".join(f"<p>{line}</p>" for line in lines)
        + f"<p>{' · '.join(links)}</p></article>"
    )


def flagged(session):
    """{pin id: reason} of the pins that Pinterest took down or flagged."""
    return dict(tuple(r) for r in session.execute(select(Violation.pin_id, Violation.reason)))


def write_page(session, found, older, path):
    reasons = flagged(session)
    order = [MISSING, HIDDEN, AGAIN]
    found = sorted(found.values(), key=lambda old: (order.index(old.status), str(old.files[0])))
    folders = [old.files[0].parent.relative_to(older) for old in found]
    filters = (
        options("status", [old.status for old in found], MISSING)
        + options("account", [f.parts[0] if f.parts else "" for f in folders])
        + options("folder", map(str, folders))
        + options(
            "type",
            ["Video" if o.files[0].suffix.lower() in VIDEOS else "Picture" for o in found],
        )
    )
    intro = (
        f'Pictures in "{older.name}" whose pin is not in the archive. "{AGAIN}": the archive has the '
        f'same picture from a different pin. "{HIDDEN}": it was put there by tidy or by hand.'
    )
    write(path, "Older pins", intro, filters, [card(old, older, reasons) for old in found])
