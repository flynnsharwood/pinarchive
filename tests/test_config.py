import json
import os

import pytest

from pinarchive.config import parse_cookies
from pinarchive.gallerydl import find_container


@pytest.mark.parametrize(
    "value, profile, container",
    [
        ("firefox", None, None),
        ("firefox:abc.default", "abc.default", None),
        ("firefox::Personal", None, "Personal"),
        ("firefox:abc.default::Personal", "abc.default", "Personal"),
    ],
)
def test_firefox(value, profile, container):
    assert parse_cookies(value) == ["firefox", profile, None, container, ".pinterest.com"]


def test_file():
    assert parse_cookies("~/firefox.txt") == os.path.expanduser("~/firefox.txt")


def test_containers(tmp_path):
    (tmp_path / "cookies.sqlite").touch()
    identities = [
        {"userContextId": 1},
        {"userContextId": 2, "name": "Job"},
        {"userContextId": 6, "name": "Art"},
    ]
    (tmp_path / "containers.json").write_text(json.dumps({"identities": identities}))

    def number(name):
        return find_container("firefox", str(tmp_path), name)[1]

    assert number("Personal") == 1 and number("Art") == 6 and number(None) is False
    for missing in ("Work", "Shopping", "Nobody"):  # Work was renamed to Job
        with pytest.raises(ValueError):
            number(missing)
