"""Copies of archived images found on the web, and their entry as mirrors in imgUploader."""

import hashlib
import logging
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import create_engine, make_url, select, text

from .config import ConfigError
from .fetch import FetchError, fetch_image
from .looks import adds_detail, open_image
from .models import Copy

log = logging.getLogger(__name__)
HOSTS = {"catbox.moe": "catbox", "imgchest.com": "imgchest", "pinimg.com": "pinterest"}


class Mirrors:
    """imgUploader's image_mirrors table. Only images it has uploaded can have mirrors."""

    def __init__(self, env_file):
        for line in Path(env_file).read_text(encoding="utf-8").splitlines():
            if line.startswith("DATABASE_URL="):
                url = make_url(line.split("=", 1)[1].strip().strip("'\""))
                self.engine = create_engine(url.set(drivername="postgresql+psycopg"))
                return
        raise ConfigError(f"{env_file} has no DATABASE_URL")

    def add(self, md5, link, source):
        """Returns "added", "known" or "not uploaded"."""
        host = urlsplit(link).netloc.lower()
        name = next((n for h, n in HOSTS.items() if h in host), host)
        with self.engine.begin() as db:
            if not db.scalar(text("SELECT 1 FROM image_cache WHERE hash = :h"), {"h": md5}):
                return "not uploaded"
            # the link was just downloaded, so it counts as checked, as in PostgresStore.add_mirror
            added = db.execute(
                text(
                    "INSERT INTO image_mirrors (hash, mirror_name, link, uploaded_at, source_type,"
                    " last_checked_at, last_ok_at, last_status, fail_count, health)"
                    " VALUES (:h, :n, :l, NULL, :s, NOW(), NOW(), 200, 0, 1.0)"
                    " ON CONFLICT (hash, link) DO NOTHING"
                ),
                {"h": md5, "n": name, "l": link, "s": source},
            ).rowcount
        return "added" if added else "known"


def check_url(url, index, expected=None):
    """
    Download url and compare it with the archive, or only with the Match expected.
    Returns (Match, image, final url), or None if it shows something else.
    """
    body, final = fetch_image(url)
    try:
        image = open_image(body)
    except OSError as exc:
        raise FetchError(str(exc)) from exc
    match = index.find(image)
    if match is None or (expected and match.sha256 != expected):
        return None
    return match, image, final


def record(session, mirrors, match, image, url, source, page_url=None):
    """
    Save a copy that is at least as large as the archived file. Returns a dict for display.
    """
    pixels, archived = image.width * image.height, match.width * match.height
    result = {
        "path": match.path,
        "archived": [match.width, match.height],
        "found": [image.width, image.height],
        "url": url,
        "larger": False,
        "mirror": None,
    }
    if pixels < archived * 0.98:
        return result
    if pixels > archived * 1.1:
        result["larger"] = adds_detail(image, open_image(match.file))
        result["enlarged"] = not result["larger"]
        if result["enlarged"]:
            return result  # bigger file, same or less detail: no use as a mirror

    if mirrors:
        md5 = hashlib.md5(Path(match.file).read_bytes()).hexdigest()
        result["mirror"] = mirrors.add(md5, url, source)
    row = session.scalar(select(Copy).where(Copy.sha256 == match.sha256, Copy.url == url))
    if row is None:
        row = Copy(sha256=match.sha256, url=url)
        session.add(row)
    row.width, row.height, row.larger = image.width, image.height, result["larger"]
    row.source, row.page_url = source, page_url
    return result
