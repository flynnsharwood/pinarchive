"""End to end through gallery-dl's real extractor and downloader; only Pinterest is faked."""

import functools
import http.server
import threading
from types import SimpleNamespace

import pytest
from gallery_dl.exception import NotFoundError
from gallery_dl.extractor.pinterest import PinterestAPI
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from pinarchive.db import init_db
from pinarchive.models import Board, BoardPin, File
from pinarchive.deleted import find_deleted, link_folder, list_live
from pinarchive.pinterest import PinterestClient
from pinarchive.sync import SyncManager
from pinarchive.tidy import apply_plan, make_plan, unwanted_pins
from pinarchive.verify import verify_storage

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00"


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(QuietHandler, directory=remote)
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    owner = {"username": "me"}
    boards = {}
    feeds = {}  # board or section id -> pins, newest first
    sections = {}
    read = []  # ids of the pins that were asked for

    def add_board(id, name, privacy="public"):
        boards[id] = {
            "id": id,
            "name": name,
            "url": f"/me/{name}/",
            "owner": owner,
            "privacy": privacy,
            "section_count": 0,
        }
        feeds[id] = []

    def pin(id, content=None):
        (remote / f"{id}.jpg").write_bytes(JPEG + (content or id).encode())
        return {"id": id, "type": "pin", "images": {"orig": {"url": f"{base}/{id}.jpg"}}}

    unlisted = set()  # pins that exist but are missing from the listings

    def get_pin(self, id):
        if id in unlisted or any(p["id"] == id for f in feeds.values() for p in f):
            return {"id": id}
        raise NotFoundError("pin")

    def feed(id):
        for p in feeds[id]:
            if isinstance(p, Exception):
                raise p
            read.append(p["id"])
            yield dict(p)

    def section(self, id):
        return {"id": id, "title": sections[id][1], "board": boards[sections[id][0]]}

    fakes = {
        "pin": get_pin,
        "boards": lambda self, user: iter([dict(b) for b in boards.values()]),
        "board": lambda self, user, slug: next(
            dict(b) for b in boards.values() if b["name"] == slug
        ),
        "board_pins": lambda self, id: feed(id),
        "board_sections": lambda self, id: [
            {"id": s, "title": t} for s, (b, t) in sections.items() if b == id
        ],
        "board_section": section,
        "board_section_pins": lambda self, id: feed(id),
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(PinterestAPI, name, fake)

    engine = create_engine(f"sqlite:///{tmp_path}/db.sqlite")
    init_db(engine)
    factory = sessionmaker(engine)
    root = tmp_path / "storage"
    manager = SyncManager(
        {"storage": {"root": str(root), "hidden": str(tmp_path / "hidden")}, "sync": {"stop_after_known": 2}}, factory
    )

    def sync(full=False):
        read.clear()
        return manager.sync_account({"username": "me"}, full=full)

    with factory() as session:
        yield SimpleNamespace(**locals())
    server.shutdown()


def entry(env, pin_id, section_id=""):
    env.session.expire_all()
    return env.session.scalar(
        select(BoardPin).where(BoardPin.pin_id == pin_id, BoardPin.section_id == section_id)
    )


def test_downloads_and_indexes(env):
    env.add_board("1", "art")
    env.feeds["1"] = [env.pin("11"), env.pin("10")]
    env.sections["5"] = ("1", "sketches")
    env.feeds["5"] = [env.pin("12")]
    assert env.sync()

    assert (env.root / "me/art/pinterest_11.jpg").is_file()
    assert (env.root / "me/art/sketches/pinterest_12.jpg").is_file()
    assert entry(env, "10").complete
    assert entry(env, "12", "5").section_title == "sketches"
    report = verify_storage(env.root, env.session, check_hash=True)
    assert report.ok and report.checked == 3 and not report.untracked


def test_incremental_stops_early_but_still_reads_sections(env):
    env.add_board("1", "art")
    env.feeds["1"] = [env.pin(str(i)) for i in range(20, 10, -1)]
    env.sections["5"] = ("1", "s")
    env.feeds["5"] = []
    assert env.sync()
    env.feeds["1"].insert(0, env.pin("21"))
    env.feeds["5"] = [env.pin("30")]
    assert env.sync()
    assert env.read == ["21", "20", "19", "30"]


def test_interrupted_sync_leaves_no_gap(env):
    env.add_board("1", "art")
    pins = [env.pin(str(i)) for i in range(16, 10, -1)]
    env.feeds["1"] = [*pins[:3], RuntimeError("connection lost"), *pins[3:]]
    assert not env.sync()
    assert entry(env, "14").complete and entry(env, "13") is None
    env.feeds["1"] = pins
    assert env.sync()
    assert entry(env, "11").complete


def test_failed_download_is_retried(env):
    env.add_board("1", "art")
    env.feeds["1"] = [env.pin("13"), env.pin("12"), env.pin("11")]
    (env.remote / "11.jpg").unlink()
    assert not env.sync()
    assert not entry(env, "11").complete
    env.pin("11")
    assert env.sync()
    assert entry(env, "11").complete


def test_removed_pin_keeps_file_and_can_return(env):
    env.add_board("1", "art")
    pins = [env.pin("12"), env.pin("11")]
    env.feeds["1"] = pins
    env.sync()
    env.feeds["1"] = pins[:1]
    env.sync(full=True)
    assert entry(env, "11").removed_at
    assert entry(env, "12").removed_at is None
    assert (env.root / "me/art/pinterest_11.jpg").is_file()
    env.feeds["1"] = pins
    env.sync(full=True)
    assert entry(env, "11").removed_at is None


def test_empty_answers_remove_nothing(env):
    env.add_board("1", "art")
    env.feeds["1"] = [env.pin("11")]
    env.sync()
    env.feeds["1"] = []
    env.sync(full=True)
    assert entry(env, "11").removed_at is None
    env.boards.clear()
    env.sync()
    env.session.expire_all()
    assert env.session.scalar(select(Board)).removed_at is None


def test_removed_boards(env):
    env.add_board("1", "art")
    env.add_board("2", "old")
    env.add_board("3", "hidden", privacy="secret")
    env.sync()
    del env.boards["2"], env.boards["3"]
    env.sync()
    env.session.expire_all()
    removed = {b.name: bool(b.removed_at) for b in env.session.scalars(select(Board))}
    # no secret board was listed at all, which is what expired cookies look like
    assert removed == {"art": False, "old": True, "hidden": False}


def test_same_image_on_two_boards_is_hardlinked(env):
    env.add_board("1", "art")
    env.add_board("2", "refs")
    env.feeds["1"] = [env.pin("11", "same")]
    env.feeds["2"] = [env.pin("11", "same"), env.pin("99", "same")]
    env.sync()
    a = env.root / "me/art/pinterest_11.jpg"
    assert a.samefile(env.root / "me/refs/pinterest_11.jpg")
    assert a.samefile(env.root / "me/refs/pinterest_99.jpg")
    assert env.session.scalar(select(func.count()).select_from(File)) == 3


def test_existing_files_are_indexed_not_replaced(env):
    env.add_board("1", "art")
    env.feeds["1"] = [env.pin("11")]
    path = env.root / "me/art/pinterest_11.jpg"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"already here")
    env.sync()
    assert path.read_bytes() == b"already here"
    assert env.session.scalar(select(File.size)) == len(b"already here")


def test_verify_finds_problems(env):
    env.add_board("1", "art")
    env.feeds["1"] = [env.pin("12"), env.pin("11")]
    env.sync()
    folder = env.root / "me/art"
    (folder / "pinterest_11.jpg").unlink()
    (folder / "pinterest_12.jpg").write_bytes(JPEG + b"21")  # same size
    (folder / "extra.jpg").write_bytes(b"x")
    report = verify_storage(env.root, env.session, check_hash=True)
    assert report.missing == ["me/art/pinterest_11.jpg"]
    assert report.changed == ["me/art/pinterest_12.jpg"]
    assert report.untracked == ["me/art/extra.jpg"]


def test_opaque_ids_of_logged_in_users_are_accepted(env):
    env.add_board("1", "art")
    env.feeds["1"] = [env.pin("12"), env.pin("AWG-o4pt9BYr"), env.pin("11")]
    assert env.sync()
    assert entry(env, "AWG-o4pt9BYr").complete and entry(env, "11").complete


def test_logged_out_ids_change_nothing(env):
    env.add_board("1", "art")
    env.feeds["1"] = [env.pin("11")]
    env.sync()
    env.feeds["1"] = [env.pin("e1_AfqPSh")]
    assert not env.sync(full=True)
    assert entry(env, "e1_AfqPSh") is None
    assert entry(env, "11").removed_at is None
    assert len(list(env.root.rglob("*.jpg"))) == 1


def test_carousel_image_that_is_really_a_png(env):
    env.add_board("1", "art")
    env.pin("a")
    (env.remote / "b.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"b")
    slots = [
        {"id": s, "images": {"736x": {"url": f"{env.base}/{s}.jpg"}}} for s in ("a", "b")
    ]

    def carousel():
        return {
            "id": "11",
            "type": "pin",
            "carousel_data": {"carousel_slots": [dict(s) for s in slots]},
        }

    env.feeds["1"] = [carousel()]
    assert env.sync()
    names = {"pinterest_11_a.jpg", "pinterest_11_b.png"}
    assert {p.name for p in env.root.rglob("*.*")} == names
    assert entry(env, "11").complete

    env.feeds["1"] = [carousel()]
    assert env.sync(full=True)
    assert {p.name for p in env.root.rglob("*.*")} == names
    assert env.session.scalar(select(func.count()).select_from(File)) == 2


def test_unlisted_pin_is_not_marked_removed(env):
    env.add_board("1", "art")
    pins = [env.pin("12"), env.pin("11")]
    env.feeds["1"] = pins
    env.sync()
    env.feeds["1"] = pins[:1]
    env.unlisted.add("11")
    env.sync(full=True)
    assert entry(env, "11").removed_at is None


def test_deleted(env):
    env.add_board("1", "art")
    env.feeds["1"] = [env.pin(i) for i in ("14", "13", "12", "11")]
    env.sync()
    env.feeds["1"] = env.feeds["1"][:1]
    env.unlisted.add("13")
    other = env.root / "me/secret board/pinterest_5.jpg"
    other.parent.mkdir()
    other.write_bytes(b"x")

    client = PinterestClient(env.root)
    found = find_deleted(env.root, list_live({"me": client}), client.pin_exists, lambda file, is_live: file.stem == "pinterest_12" and is_live("pinterest_14.jpg"))
    assert [p.stem for p in found.deleted] == ["pinterest_11"]
    assert [p.stem for p in found.unlisted] == ["pinterest_13"]
    assert [p.stem for p in found.moved] == ["pinterest_12"]
    assert dict(found.unknown) == {"me/secret board": [other]}

    target = env.tmp_path / "links"
    link_folder(found.deleted, env.root, target)
    assert (target / "me/art/pinterest_11.jpg").samefile(found.deleted[0])
    link_folder([], env.root, target)
    assert not list(target.iterdir()) and found.deleted[0].is_file()


def put(root, path, content):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content)
    return file


def test_tidy_plan(tmp_path):
    ai = put(tmp_path, "me/art/ai _ delete/pinterest_1.jpg", "one")
    same_pin = put(tmp_path, "me/art/pinterest_1.png", "one, other encoding")
    same_image = put(tmp_path, "me/refs/pinterest_2.jpg", "one")
    moved = put(tmp_path, "me/art/move _ delete/pinterest_3.jpg", "three")
    old = put(tmp_path, "me/refs/pinterest_4.jpg", "three")
    latest = put(tmp_path, "me/art/pinterest_10.jpg", "three")
    alone = put(tmp_path, "me/art/move _ delete/pinterest_6.jpg", "six")
    put(tmp_path, "me/fair maidens/pinterest_7.jpg", "seven")

    plan = make_plan(tmp_path)
    assert set(plan.hide) == {ai, same_pin, same_image, moved, old}
    assert plan.kept == {moved: latest}
    assert plan.unmatched == [alone]


def test_tidied_files_are_not_downloaded_again(env):
    env.add_board("1", "art")
    env.sections["5"] = ("1", "sketches")
    env.feeds["5"] = [env.pin("11")]
    env.sync()
    (env.root / "me/art/sketches").rename(env.root / "me/art/ai")
    hidden = env.tmp_path / "hidden"
    apply_plan(make_plan(env.root), env.root, hidden)
    (hidden / "me/art/sketches").mkdir()
    (hidden / "me/art/ai/pinterest_11.jpg").rename(hidden / "me/art/sketches/pinterest_11.jpg")
    assert env.sync(full=True)
    assert not (env.root / "me/art/sketches/pinterest_11.jpg").exists()
    assert entry(env, "11", "5").complete
    report = verify_storage(env.root, env.session, check_hash=True, hidden=hidden)
    assert report.ok and report.checked == 1


def test_unwanted_sections_are_indexed_but_not_downloaded(env):
    env.add_board("1", "art")
    env.feeds["1"] = [env.pin("12"), env.pin("11")]
    assert env.sync()
    # sorted on Pinterest: 11 goes to the ai section, 13 is new there, 14 waits to be moved
    env.sections.update({"5": ("1", "ai / delete"), "6": ("1", "move")})
    env.feeds.update({"1": env.feeds["1"][:1], "5": [env.pin("13"), env.feeds["1"][1]]})
    env.feeds["6"] = [env.pin("14")]
    assert env.sync(full=True)
    names = {p.name for p in env.root.rglob("*.jpg")}
    assert names == {"pinterest_11.jpg", "pinterest_12.jpg"}
    assert entry(env, "13", "5").complete and entry(env, "14", "6").complete

    unwanted = unwanted_pins(env.session)
    assert unwanted == {"11", "13"}
    assert [p.name for p in make_plan(env.root, unwanted).hide] == ["pinterest_11.jpg"]
