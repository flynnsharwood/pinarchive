import json

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from test_matching import encoded, picture

from pinarchive.db import init_db
from pinarchive.models import Violation
from pinarchive.older import AGAIN, HIDDEN, MISSING, compare, write_page


def test_compare(tmp_path):
    older, root, hidden = (tmp_path / name for name in ("older", "root", "hidden"))

    def add(folder, name, content):
        (folder / "me/b").mkdir(parents=True, exist_ok=True)
        (folder / "me/b" / name).write_bytes(content)

    big, small = encoded(picture(1)), encoded(picture(1).resize((300, 400)))
    add(older, "pinterest_1.jpg", b"old")  # the same pin
    add(root, "pinterest_1.jpg", b"new")
    add(older, "pinterest_2.jpg", small)  # looks the same
    add(root, "pinterest_20.jpg", big)
    add(older, "pinterest_3.jpg", b"hidden before")  # the same pin, hidden
    add(hidden, "pinterest_3.jpg", b"hidden")
    add(older, "pinterest_4.mp4", b"video")  # identical, both here and hidden
    add(hidden, "pinterest_40.mp4", b"video")
    add(root, "pinterest_41.mp4", b"video")
    missing = encoded(picture(2))
    add(older, "pinterest_5.jpg", missing)
    add(older, "pinterest_5 - Copy.jpg", missing)
    add(older, "pinterest_5.jpg.json", json.dumps({"title": "<b>", "link": "javascript:"}).encode())
    add(older, "pinterest_6.jpg", encoded(picture(3)))

    with Session(create_engine("sqlite://")) as session:
        init_db(session.bind)
        session.add(
            Violation(
                action_id="1", account="me", pin_id="6", status="Deactivated",
                reason="Child safety", explanation="",
            )
        )
        found = compare(session, older, root, hidden)
        assert {(o.files[0].name, o.status, len(o.files)) for o in found.values()} == {
            ("pinterest_2.jpg", AGAIN, 1),
            ("pinterest_3.jpg", HIDDEN, 1),
            ("pinterest_4.mp4", AGAIN, 1),
            ("pinterest_5 - Copy.jpg", MISSING, 2),
            ("pinterest_6.jpg", MISSING, 1),
        }
        write_page(session, found, older, tmp_path / "page.html")
    page = (tmp_path / "page.html").read_text()
    assert "pinterest_6.jpg\"" not in page and "left out on purpose" in page
    assert page.count("/pin/5/") == 1 and "javascript:" not in page and "<h2><b>" not in page
