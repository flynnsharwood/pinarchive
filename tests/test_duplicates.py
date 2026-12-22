import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from pinarchive.db import init_db
from pinarchive.duplicates import find_duplicates, remove, write_page
from pinarchive.models import Account, Board, BoardPin, File, Pin


class FakeClient:
    def __init__(self, pins, works=True):
        self.pins, self.works = pins, works

    def pin_exists(self, pin_id):
        return pin_id in self.pins

    def delete_pin(self, pin_id):
        if self.works:
            self.pins.remove(pin_id)


@pytest.fixture
def groups(tmp_path):
    pins = []
    with Session(create_engine("sqlite://")) as session:
        init_db(session.bind)
        session.add(Account(id=1, username="me"))
        session.add(Board(id=1, account_id=1, board_id="1", name="b", url="/me/b/"))
        for pin_id, content, section, link, pinner in (
            ("10", "same", "", "", "me"),
            ("11", "same", "", "https://source", "me"),  # kept: has a link
            ("12", "same", "", "", "friend"),
            ("13", "same", "s", "", "me"),  # another section
            ("14", "different", "", "", "me"),
            ("15", "same", "", "", "me"),  # not completely archived
        ):
            (tmp_path / f"{pin_id}.jpg").write_text(content)
            session.add(Pin(pin_id=pin_id))
            session.add(File(pin_id=pin_id, path=f"{pin_id}.jpg", size=1, sha256=content))
            session.add(
                BoardPin(board_id=1, pin_id=pin_id, section_id=section, complete=pin_id != "15")
            )
            pins.append(
                dict(id=pin_id, board="/me/b/", section_id=section, section=section, link=link)
                | dict(pinner=pinner, title="", description="<b>")
            )
        session.commit()
        return find_duplicates(session, tmp_path, None, pins)


def test_find(groups):
    [group] = groups
    assert group.keep["id"] == "11" and [p["id"] for p in group.extra] == ["10", "12"]


def test_remove(groups, tmp_path):
    log = tmp_path / "log"
    pins = {"10", "11", "12"}
    results = [(p["id"], r) for p, r in remove(groups, {"friend": FakeClient(pins)}, log)]
    assert results == [("10", "needs login as me"), ("12", "removed")]
    results = [(p["id"], r) for p, r in remove(groups, {"me": FakeClient(pins)}, log, limit=1)]
    assert results == [("10", "removed")] and pins == {"11"}
    assert [json.loads(line)["id"] for line in log.read_text().splitlines()] == ["12", "10"]
    write_page(groups, {"10": "removed"}, tmp_path / "page.html")
    assert "pin/12/" in (tmp_path / "page.html").read_text()


def test_remove_stops_when_something_is_wrong(groups, tmp_path):
    with pytest.raises(RuntimeError, match="still there"):
        list(remove(groups, {"me": FakeClient({"10", "11"}, works=False)}, tmp_path / "log"))
    pins = {"10", "12"}
    with pytest.raises(RuntimeError, match="keep is gone"):
        list(remove(groups, {"me": FakeClient(pins)}, tmp_path / "log"))
    assert pins == {"10", "12"}
