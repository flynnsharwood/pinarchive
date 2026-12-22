"""Compares pictures by what they show, so that other sizes and formats of one image match."""

import io
import logging
import warnings
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageOps
from sqlalchemy import select

from .models import File, Fingerprint
from .storage import find_file

log = logging.getLogger(__name__)
warnings.simplefilter("error", Image.DecompressionBombWarning)
TYPES = {".jpg", ".jpeg", ".png", ".webp"}

HASH_DISTANCE = 10  # of 64 bits; only selects candidates for same_picture()
# Measured on this archive: copies down to 150 px wide differ by 4.2 at most, two photos of one
# scene by 6.
PIXEL_DIFFERENCE = 5.0  # mean, of 255
# Rejects 9 of 10 enlarged copies or more, and keeps 8 of 10 real ones at 1.5x, nearly all at 3x.
DETAIL = 0.35
SHAPE_TOLERANCE = 0.03


def _dct_matrix(n=32, keep=8):
    k, x = np.arange(keep)[:, None], np.arange(n)[None, :]
    return np.cos(np.pi * k * (2 * x + 1) / (2 * n))


DCT = _dct_matrix()


def open_image(source):
    """source: a path or bytes. Returns an upright RGB image; raises OSError if it can't."""
    try:
        image = Image.open(io.BytesIO(source) if isinstance(source, bytes) else source)
        image = ImageOps.exif_transpose(image)
        if image.mode in ("P", "LA", "RGBA", "PA"):
            image = image.convert("RGBA")
            image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
        return image.convert("RGB")
    except (ValueError, SyntaxError, Warning, Image.DecompressionBombError) as exc:
        raise OSError(f"not a usable image: {exc}") from exc


def phash(image):
    """64-bit perceptual hash (DCT)."""
    pixels = np.asarray(image.convert("L").resize((32, 32), Image.Resampling.LANCZOS), float)
    low = (DCT @ pixels @ DCT.T).ravel()
    bits = low > np.median(low[1:])
    return int(np.packbits(bits).view(">u8")[0])


def same_picture(a, b):
    """Closer than a hash: rejects crops, other shapes and pictures that are only similar."""
    if abs(a.width / a.height / (b.width / b.height) - 1) > SHAPE_TOLERANCE:
        return False
    small = [
        np.asarray(i.resize((64, 64), Image.Resampling.LANCZOS), float) for i in (a, b)
    ]
    return float(np.abs(small[0] - small[1]).mean()) <= PIXEL_DIFFERENCE


def adds_detail(large, small):
    """False if large looks like an enlarged copy: shrinking it to small's size loses nothing."""
    size = small.size
    reduced = large.resize(size, Image.Resampling.LANCZOS)
    again = reduced.resize(large.size, Image.Resampling.BICUBIC)
    lost = np.abs(np.asarray(large, float) - np.asarray(again, float)).mean()
    # compared with what the same step loses in the small image, which allows for its content
    half = small.resize((max(size[0] // 2, 1), max(size[1] // 2, 1)), Image.Resampling.LANCZOS)
    half = half.resize(size, Image.Resampling.BICUBIC)
    usual = np.abs(np.asarray(small, float) - np.asarray(half, float)).mean()
    return bool(lost > DETAIL * max(usual, 0.3))


def update_fingerprints(session, root, hidden):
    """Fingerprint archived images that have none yet. Returns how many were added."""
    todo = session.execute(
        select(File.sha256, File.path)
        .outerjoin(Fingerprint, Fingerprint.sha256 == File.sha256)
        .where(Fingerprint.sha256.is_(None))
    ).all()
    added = set()
    for digest, path in todo:
        file = find_file(root, hidden, path)
        if digest in added or file is None or file.suffix.lower() not in TYPES:
            continue
        try:
            image = open_image(file)
        except OSError as exc:
            log.warning("%s: %s", path, exc)
            continue
        session.add(
            Fingerprint(
                sha256=digest, phash=f"{phash(image):016x}", width=image.width, height=image.height
            )
        )
        added.add(digest)
        if len(added) % 200 == 0:
            session.commit()
    session.commit()
    return len(added)


@dataclass
class Match:
    sha256: str
    path: str
    file: object
    width: int
    height: int


class Index:
    """All fingerprints in memory. Look up with find()."""

    def __init__(self, session, root, hidden):
        self.root, self.hidden = root, hidden
        self.rows = session.execute(
            select(Fingerprint.sha256, Fingerprint.phash, Fingerprint.width, Fingerprint.height)
        ).all()
        self.hashes = np.array([int(r.phash, 16) for r in self.rows], dtype=np.uint64)
        self.paths = {}
        for digest, path in session.execute(select(File.sha256, File.path).order_by(File.id)):
            self.paths.setdefault(digest, []).append(path)

    def larger_copy(self, match):
        """Path of an archived image that shows the same picture with more pixels, or None."""
        own = next((int(r.phash, 16) for r in self.rows if r.sha256 == match.sha256), None)
        if own is None:
            return None
        image = None
        distance = np.bitwise_count(self.hashes ^ np.uint64(own))
        for i in np.nonzero(distance <= HASH_DISTANCE)[0]:
            row = self.rows[i]
            if row.width * row.height <= match.width * match.height * 1.1:
                continue
            for path in self.paths.get(row.sha256, []):
                if (file := find_file(self.root, None, path)) is None:
                    continue  # hidden ones don't count
                image = image or open_image(match.file)
                if same_picture(image, open_image(file)):
                    return path
                break
        return None

    def find(self, image, accept=lambda path: True):
        """The archived image that shows the same picture, or None."""
        if not self.rows:
            return None
        distance = np.bitwise_count(self.hashes ^ np.uint64(phash(image)))
        for i in np.argsort(distance, kind="stable")[:20]:
            if distance[i] > HASH_DISTANCE:
                break
            row = self.rows[i]
            for path in filter(accept, self.paths.get(row.sha256, [])):
                file = find_file(self.root, self.hidden, path)
                if file is None:
                    continue
                if same_picture(image, open_image(file)):
                    return Match(row.sha256, path, file, row.width, row.height)
                break  # other paths have the same content
        return None
