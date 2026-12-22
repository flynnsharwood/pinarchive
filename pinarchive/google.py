"""Looks for larger copies of low-resolution images with Google Cloud Vision's web detection."""

import base64
import html
import json
import logging
import urllib.error
import urllib.request
from pathlib import Path

from sqlalchemy import func, select

from .copies import check_url, record
from .fetch import FetchError
from .looks import Index, Match
from .models import Board, BoardPin, Copy, File, Fingerprint, ImageSearch, utcnow
from .storage import find_file, folder_kind

log = logging.getLogger(__name__)
URL = "https://vision.googleapis.com/v1/images:annotate"
FREE_PER_MONTH = 1000
MONTHLY_LIMIT = 950  # Google's month starts at another hour than ours
ENGINE = "google"
CANDIDATES = 8  # downloads per image


class SearchError(Exception):
    pass


def used_this_month(session):
    return used_since(session, utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0))


def used_today(session):
    return used_since(session, utcnow().replace(hour=0, minute=0, second=0, microsecond=0))


def used_since(session, start):
    return session.scalar(
        select(func.count())
        .select_from(ImageSearch)
        .where(ImageSearch.engine == ENGINE, ImageSearch.searched_at >= start)
    )


def choose(session, root, index, limit, max_side):
    """
    The queue: smallest images first, without those we have a larger copy of. Never ones that
    are, or were, on a board that isn't public.
    """
    private = (
        select(BoardPin.pin_id)
        .join(Board, Board.id == BoardPin.board_id)
        .where(Board.privacy.is_distinct_from("public"))
    )
    on_public = select(BoardPin.pin_id).where(BoardPin.pin_id.not_in(private))
    # the same picture can also be on a secret board as another pin
    private_files = select(File.sha256).where(File.pin_id.not_in(on_public))
    side = func.greatest if session.bind.dialect.name == "postgresql" else func.max
    longest = side(Fingerprint.width, Fingerprint.height)
    rows = session.execute(
        select(File.sha256, File.path, Fingerprint.width, Fingerprint.height)
        .join(Fingerprint, Fingerprint.sha256 == File.sha256)
        .where(
            File.pin_id.in_(on_public),
            File.sha256.not_in(private_files),
            File.sha256.not_in(select(ImageSearch.sha256).where(ImageSearch.engine == ENGINE)),
            longest <= max_side,
        )
        .order_by(longest, File.sha256)
    )
    chosen = {}
    for digest, path, width, height in rows:
        if len(chosen) >= limit:
            break
        file = root / path  # not the hidden ones
        if digest not in chosen and file.is_file() and not folder_kind(*path.split("/")[1:-1]):
            match = Match(digest, path, file, width, height)
            if index.larger_copy(match) is None:
                chosen[digest] = match
    return list(chosen.values())


def web_detection(key, content):
    """Returns [(image url, page url or None)], best first."""
    body = {
        "requests": [
            {
                "image": {"content": base64.b64encode(content).decode()},
                "features": [{"type": "WEB_DETECTION", "maxResults": 20}],
            }
        ]
    }
    request = urllib.request.Request(
        URL,
        json.dumps(body).encode(),
        {"Content-Type": "application/json", "X-Goog-Api-Key": key},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            answer = json.load(response)["responses"][0]
    except urllib.error.HTTPError as exc:
        try:
            message = json.load(exc)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = exc.reason
        raise SearchError(f"Google: {message}") from exc
    except (OSError, ValueError, KeyError, IndexError) as exc:
        raise SearchError(f"Google: {exc}") from exc
    if "error" in answer:
        raise SearchError(f"Google: {answer['error'].get('message')}")

    web = answer.get("webDetection", {})
    found = {}
    for kind in ("fullMatchingImages", "partialMatchingImages"):
        for page in web.get("pagesWithMatchingImages", []):
            for image in page.get(kind, []):
                found.setdefault(image["url"], page.get("url"))
        for image in web.get(kind, []):
            found.setdefault(image["url"], None)
    return list(found.items())


def find_larger(session, mirrors, root, hidden, key, limit, max_side, search=web_detection):
    """Yields (Match, [results of record()]) per searched image."""
    limit = min(limit, MONTHLY_LIMIT - used_this_month(session))
    index = Index(session, root, hidden)
    for match in choose(session, root, index, limit, max_side):
        # counted before asking: a request that fails halfway may still be billed
        entry = ImageSearch(sha256=match.sha256, engine=ENGINE)
        session.add(entry)
        session.commit()
        try:
            urls = search(key, match.file.read_bytes())
        except SearchError:
            entry.sha256 = ""  # still counted, but the image stays in the queue
            session.commit()
            raise
        results = []
        for url, page in urls[:CANDIDATES]:
            try:
                if checked := check_url(url, index, expected=match.sha256):
                    _, image, final = checked
                    results.append(
                        record(session, mirrors, match, image, final, "reverse-search", page)
                    )
            except FetchError as exc:
                log.debug("%s: %s", url, exc)
        session.commit()
        yield match, results


STYLE = """body{margin:0 auto;max-width:1000px;padding:24px 16px;background:#282828;color:#ebdbb2;
font:15px/1.5 system-ui,sans-serif} a{color:#fabd2f} ol{padding-left:52px}
li{padding:10px 0;border-top:1px solid #504945;overflow-wrap:anywhere}
img{width:80px;height:80px;object-fit:contain;vertical-align:middle;margin-right:14px}"""


def _page(path, title, intro, items):
    Path(path).write_text(
        f'<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>{title}</title>'
        f'<meta name="viewport" content="width=device-width"><style>{STYLE}</style>'
        f"<h1>{title}</h1><p>{intro}</p><ol>{''.join(items)}</ol></html>",
        encoding="utf-8",
    )


def _image(file):
    return f'<img loading="lazy" alt="" src="{html.escape(file.as_uri())}">'


def write_queue(matches, path):
    items = [
        f"<li>{_image(m.file)}{m.width}×{m.height} {html.escape(m.path)}</li>" for m in matches
    ]
    intro = f"{len(items)} images, searched in this order. Only images from public boards."
    _page(path, "Google search queue", intro, items)


def write_found(session, root, hidden, path):
    """The best larger copy of each image."""
    rows = session.execute(
        select(Copy, Fingerprint.width, Fingerprint.height)
        .join(Fingerprint, Fingerprint.sha256 == Copy.sha256)
        .where(Copy.larger)
        .order_by((Copy.width * Copy.height).desc())
    )
    items = {}
    for copy, width, height in rows:
        archived = session.scalar(select(File.path).where(File.sha256 == copy.sha256))
        file = archived and find_file(root, hidden, archived)
        if copy.sha256 in items or file is None:
            continue
        page = f' (<a href="{html.escape(copy.page_url)}">page</a>)' if copy.page_url else ""
        items[copy.sha256] = (
            f"<li>{_image(file)}{width}×{height} → "
            f'<a href="{html.escape(copy.url)}">{copy.width}×{copy.height}</a>{page} '
            f"{html.escape(archived)}</li>"
        )
    intro = f"{len(items)} archived images have a larger copy online."
    _page(path, "Larger copies found", intro, items.values())
