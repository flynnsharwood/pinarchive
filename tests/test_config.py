import os

import pytest

from pinarchive.config import parse_cookies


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
