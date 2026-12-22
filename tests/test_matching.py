import functools
import io
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageDraw
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from pinarchive import copies, google
from pinarchive.db import init_db
from pinarchive.fetch import FetchError, fetch_image
from pinarchive.looks import Index, adds_detail, open_image, phash, same_picture, update_fingerprints
from pinarchive.models import Account, Board, BoardPin, Copy, File, ImageSearch, Pin
from pinarchive.serve import Archive, make_server
from pinarchive.storage import sha256

HASH = "0123456789abcdef0123456789abcdef"


@functools.cache
def picture(seed, size=(900, 1200)):
    """Overlapping shapes of all sizes: sharp edges and flat areas, like most pictures."""
    rng = np.random.default_rng(seed)
    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)
    for radius in np.geomspace(400, 2, 500):
        x, y = rng.uniform((0, 0), size)
        width = radius * rng.uniform(0.3, 1)
        colour = tuple(int(c) for c in rng.integers(0, 255, 3))
        draw.ellipse((x - width, y - radius, x + width, y + radius), fill=colour)
    return image


def encoded(image, kind="JPEG", **options):
    out = io.BytesIO()
    image.save(out, kind, **options)
    return out.getvalue()


def test_same_picture_in_other_size_and_format():
    original = picture(1)
    for other in (
        encoded(original.resize((300, 400)), quality=60),
        encoded(original.resize((450, 600)), "WEBP", quality=50),
    ):
        other = open_image(other)
        assert (phash(original) ^ phash(other)).bit_count() <= 10
        assert same_picture(original, other)
    assert not same_picture(original, picture(2))
    assert not same_picture(original, original.crop((100, 100, 700, 900)))
    with pytest.raises(OSError):
        open_image(b"<html>")


def test_enlarged_copy_adds_no_detail():
    large = picture(1)
    small = open_image(encoded(large.resize((450, 600), Image.Resampling.LANCZOS), quality=90))
    enlarged = small.resize((900, 1200), Image.Resampling.BICUBIC)
    assert adds_detail(open_image(encoded(large, quality=85)), small)
    assert not adds_detail(open_image(encoded(enlarged, quality=85)), small)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/a.png",
        "http://localhost:5432/",
        "http://192.168.1.1/a.png",
        "http://[::1]/a.png",
        "http://169.254.169.254/",
        "file:///etc/passwd",
    ],
)
def test_only_public_addresses_are_fetched(url):
    with pytest.raises(FetchError):
        fetch_image(url)


class FakeMirrors:
    def __init__(self):
        self.links = []

    def add(self, md5, link, source):
        self.links.append((link, source))
        return "added"


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/db.sqlite")
    init_db(engine)
    factory = sessionmaker(engine)
    root, hidden = tmp_path / "root", tmp_path / "hidden"
    with factory.begin() as session:
        session.add(Account(id=1, username="me"))
        for i, privacy in ((1, "public"), (2, "secret")):
            session.add(
                Board(id=i, account_id=1, board_id=str(i), name=f"b{i}", url="", privacy=privacy)
            )
        # pin 3 is on a public and a secret board; 4 shows on a public board what 2 has in secret
        for pin, seed, boards in ((1, 1, [1]), (2, 2, [2]), (3, 3, [1, 2]), (4, 2, [1])):
            path = f"me/b{boards[0]}/pinterest_{pin}.jpg"
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            picture(seed).resize((300, 400), Image.Resampling.LANCZOS).save(root / path)
            url = f"https://i.pinimg.com/originals/01/23/45/{HASH}.jpg" if pin == 1 else None
            session.add(Pin(pin_id=str(pin)))
            session.add(
                File(pin_id=str(pin), path=path, size=1, sha256=sha256(root / path), source_url=url)
            )
            for board in boards:
                session.add(BoardPin(board_id=board, pin_id=str(pin), section_id=""))
    with factory() as session:
        assert update_fingerprints(session, root, hidden) == 3
        assert update_fingerprints(session, root, hidden) == 0

    small = picture(1).resize((300, 400), Image.Resampling.LANCZOS)
    web = {
        "https://x.example/large.png": encoded(picture(1), "PNG"),
        "https://x.example/thumb.jpg": encoded(small.resize((240, 320))),
        "https://x.example/enlarged.png": encoded(small.resize((900, 1200)), "PNG"),
        "https://x.example/other.jpg": encoded(picture(9)),
    }

    def fetch(url):
        if url not in web:
            raise FetchError("HTTP 404")
        return web[url], url

    monkeypatch.setattr(copies, "fetch_image", fetch)
    return SimpleNamespace(**locals(), mirrors=FakeMirrors())


def test_index_can_be_limited_to_some_paths(env):
    with env.factory() as session:
        index = Index(session, env.root, env.hidden)
    assert index.find(picture(2), accept=lambda p: p.endswith("_4.jpg")).path.endswith("_4.jpg")
    assert index.find(picture(2), accept=lambda p: False) is None


def test_server(env):
    archive = Archive(env.factory, env.root, env.hidden, env.mirrors)
    server = make_server(archive, "secret", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    def post(path, data, **headers):
        headers = {"X-Pinarchive-Token": "secret", **headers}
        request = urllib.request.Request(base + path, json.dumps(data).encode(), headers)
        return json.load(urllib.request.urlopen(request))

    def status(call):
        with pytest.raises(urllib.error.HTTPError) as error:
            call()
        return error.value.code

    asked = {"pins": ["2", "77"], "images": [HASH, "f" * 32]}
    assert post("/archived", asked) == {"2": ["me/b2"], HASH: ["me/b1"]}

    urls = ["large.png", "thumb.jpg", "enlarged.png", "other.jpg", "gone.jpg"]
    images = [[f"https://x.example/{u}"] for u in urls]
    images.append(["https://x.example/gone.jpg", "https://x.example/large.png"])
    large, thumb, enlarged, other, gone, second = post("/match", {"page": "p", "images": images})
    assert large["larger"] and large["mirror"] == "added"
    assert large["path"] == "me/b1/pinterest_1.jpg" and large["found"] == [900, 1200]
    assert not thumb["larger"] and thumb["mirror"] is None
    assert enlarged["enlarged"] and enlarged["mirror"] is None
    assert other is None and "error" in gone and second["larger"]
    assert {link for link, _ in env.mirrors.links} == {"https://x.example/large.png"}
    with env.factory() as session:
        assert session.scalar(select(func.count()).select_from(Copy)) == 1

    script = urllib.request.urlopen(f"{base}/pinarchive.user.js?token=secret").read().decode()
    assert '"secret"' in script and "__" not in script
    assert status(lambda: urllib.request.urlopen(f"{base}/pinarchive.user.js")) == 403
    assert status(lambda: post("/archived", asked, **{"X-Pinarchive-Token": "x"})) == 403
    assert status(lambda: post("/archived", asked, Host="evil.example")) == 403
    assert status(lambda: post("/archived", {"pins": 1})) == 400
    server.shutdown()


def test_google_gets_only_public_images_and_stops_at_the_free_amount(env, monkeypatch):
    sent = []

    def search(key, content):
        sent.append(content)
        return [(f"https://x.example/{u}", "https://page") for u in ("other.jpg", "large.png")]

    with env.factory() as session:
        run = lambda: list(  # noqa: E731
            google.find_larger(session, env.mirrors, env.root, env.hidden, "k", 10, 600, search)
        )
        [(match, results)] = run()
        assert match.path == "me/b1/pinterest_1.jpg"
        assert sent == [Path(match.file).read_bytes()]
        assert [r["larger"] for r in results] == [True]
        assert run() == []  # already searched

        session.query(ImageSearch).delete()
        monkeypatch.setattr(google, "MONTHLY_LIMIT", 0)
        assert run() == [] and len(sent) == 1
        google.write_found(session, env.root, env.hidden, env.tmp_path / "found.html")
        assert "900×1200" in (env.tmp_path / "found.html").read_text()


def test_a_failed_search_is_counted_and_repeated(env):
    def broken(key, content):
        raise google.SearchError("no")

    def queue():
        return google.choose(session, env.root, Index(session, env.root, env.hidden), 9, 600)

    with env.factory() as session:
        with pytest.raises(google.SearchError):
            list(google.find_larger(session, None, env.root, env.hidden, "k", 9, 600, broken))
        assert google.used_this_month(session) == google.used_today(session) == 1
        assert len(queue()) == 1

        # with a larger copy in the archive there is no need to search
        path = "me/b1/pinterest_9.jpg"
        picture(1).save(env.root / path)
        session.add(Pin(pin_id="9"))
        session.add(File(pin_id="9", path=path, size=1, sha256=sha256(env.root / path)))
        session.flush()
        update_fingerprints(session, env.root, env.hidden)
        assert queue() == []
