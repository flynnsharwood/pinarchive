import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from pinarchive.db import init_db
from pinarchive.models import Violation
from pinarchive.pinterest import PinterestClient
from pinarchive.violations import save, write_page


def item(pin_id, reason="Adult content", status="Deactivated", **about):
    return {
        "action_id": "action-" + pin_id,
        "object_information": {
            "id": pin_id,
            "name": "<board>",
            "preview_url": f"https://i.pinimg.com/{pin_id}.jpg",
            "image_mask_status": "none",
            **about,
        },
        "latest_status": {
            "component": {"value": status},
            "timestamp": 1795657074,
            "explanation": {"text": "It broke <rules>. View policy"},
        },
        "action_history": [{"status_name": "Submit appeal"}],
        "policy_violation": {"name": reason, "url": "javascript:alert(1)"},
    }


@pytest.fixture
def session():
    with Session(create_engine("sqlite://")) as session:
        init_db(session.bind)
        yield session


def test_entries_are_updated_and_kept(session):
    save(session, "me", [item("1"), item("2")])
    save(session, "me", [item("2", status="Reinstated")])
    found = {v.pin_id: v for v in session.scalars(select(Violation))}
    assert {pin_id: v.status for pin_id, v in found.items()} == {
        "1": "Deactivated",
        "2": "Reinstated",
    }
    assert found["1"].explanation == "It broke <rules>." and found["1"].appealed


def test_page(session, tmp_path):
    files = tmp_path / "files"
    files.mkdir()
    for pin_id in ("1", "3"):
        (files / f"pinterest_{pin_id}.jpg").touch()
    items = [item("1"), item("2", image_mask_status="blur"), item("3", "Private information")]
    save(session, "me", [*items, item("4", "Child safety")])
    write_page(session, [files], tmp_path / "page.html")
    page = (tmp_path / "page.html").read_text()
    assert "pinterest_1.jpg" in page and "pinimg.com/1.jpg" not in page  # the archived file
    assert 'src="https://i.pinimg.com/2.jpg"' in page and "pinterest_3.jpg" in page
    assert "pinimg.com/4" not in page and page.count("left out on purpose") == 1
    assert "<board>" not in page and "<rules>" not in page and "javascript:" not in page


class FakeApi:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def _call(self, resource, options):
        self.asked.append(options["data"].get("bookmark"))
        return {"resource_response": self.answers.pop(0)}


@pytest.fixture
def client(monkeypatch):
    client = PinterestClient("/nowhere")
    client.api = FakeApi([])
    extractor = type("Extractor", (), {"api": client.api, "initialize": lambda self: None})()
    monkeypatch.setattr(client, "_extractor", lambda url: extractor)
    return client


def test_all_pages_are_read(client):
    client.api.answers = [
        {"data": {"items": [item("1")]}, "bookmark": "next"},
        {"data": {"items": [item("1"), item("2")]}},
    ]
    assert [i["action_id"] for i in client.list_violations()] == ["action-1", "action-2"]
    assert client.api.asked == [None, "next"]


def test_unknown_answer_is_an_error(client):
    client.api.answers = [{"data": None}]
    with pytest.raises(RuntimeError, match="unknown format"):
        client.list_violations()
