import json
import threading
import urllib.error
import urllib.request

import pytest

from pinarchive.choose import Chooser, make_server
from pinarchive.older import AGAIN, Old


@pytest.fixture
def place(tmp_path):
    def file(name):
        path = tmp_path / "older" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
        return path

    (tmp_path / "root/me/b").mkdir(parents=True)
    found = {
        "a": Old([file("me/b/pinterest_1 - Copy.jpg"), file("me/b/pinterest_1.jpg")]),
        "b": Old([file("me/gone/s/pinterest_2.mp4")]),
        "ai": Old([file("me/possibly ai art/pinterest_3.jpg")]),
        "again": Old([file("me/b/pinterest_4.jpg")], AGAIN),
        "flagged": Old([file("me/b/pinterest_5.jpg")]),
    }

    def start():
        reasons = {"5": "Child safety", "2": "Adult content"}
        return Chooser(
            found, tmp_path / "older", tmp_path / "root", tmp_path / "log", tmp_path / "undone", reasons
        )

    start.path = tmp_path
    return start


@pytest.fixture
def served(place):
    chooser = place()
    server, url = make_server(chooser)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, data=None, address=url):
        body = None if data is None else json.dumps(data).encode()
        try:
            with urllib.request.urlopen(address.replace("/?", path + "?"), body) as answer:
                return answer.status, answer.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    call.url = url
    yield call
    server.shutdown()


def test_choices(place, served):
    root = place.path / "root"

    def choose(image, choice, folder=""):
        return served("/choose", {"image": image, "choice": choice, "folder": folder})[0]

    state = json.loads(served("/items")[1])
    assert [(i["image"], i["folder"], i["video"]) for i in state["items"]] == [
        ("a", "me/b", False),
        ("b", "me/gone/s", True),
    ]
    assert state["folders"] == ["me/b"] and state["items"][1]["reason"] == "Adult content"

    assert choose("b", "add", "me/gone/s") == 200  # a folder that doesn't exist any more
    assert (root / "me/gone/s/pinterest_2.mp4").read_text() == "me/gone/s/pinterest_2.mp4"
    assert choose("b", "add", "me/b") == 200  # changed my mind
    assert not (root / "me/gone/s/pinterest_2.mp4").exists()
    assert choose("b", "skip") == 200
    assert not (root / "me/b/pinterest_2.mp4").exists()
    assert (place.path / "undone/me/b/pinterest_2.mp4").is_file()
    assert choose("a", "add", "me/b") == 200
    assert (root / "me/b/pinterest_1.jpg").is_file()
    assert len(list((place.path / "older").rglob("*.*"))) == 6  # nothing taken away

    # the next start knows what was skipped
    assert {i["image"]: i["choice"] for i in place().state()["items"]}["b"] == "skip"


def test_refused(place, served):
    (place.path / "root/me/b/pinterest_1.jpg").write_text("something else")
    for folder in ("me/b", "b", "", "/etc/x", "me/../../x", "me/.git", "me/ai art", "me/x/move"):
        status, _ = served("/choose", {"image": "a", "choice": "add", "folder": folder})
        assert status == 409, folder
    assert (place.path / "root/me/b/pinterest_1.jpg").read_text() == "something else"
    for data in ({}, [], {"image": "ai", "choice": "add", "folder": "me/b"}, {"image": ["a"]}):
        assert served("/choose", data)[0] == 400
    assert served("/image/a")[0] == 200
    assert served("/image/ai")[0] == served("/image/flagged")[0] == 404
    assert served("/items", address=served.url[:-1])[0] == 403
