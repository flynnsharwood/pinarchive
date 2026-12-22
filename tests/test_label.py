import json
import threading
import urllib.error
import urllib.request

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from pinarchive.db import init_db
from pinarchive.label import make_server, pick
from pinarchive.models import Label


def test_label(tmp_path):
    root, hidden = tmp_path / "root", tmp_path / "hidden"
    for base, folder, n in ((root, "me/fair", 6), (hidden, "me/art/ai_delete", 4)):
        (base / folder).mkdir(parents=True)
        for i in range(n):
            (base / folder / f"pinterest_{i}.jpg").write_text(f"{folder}{i}")
    images = pick(root, hidden, 6)
    assert images == pick(root, hidden, 6)
    assert sorted(p.is_relative_to(hidden) for _, p in images) == [False] * 3 + [True] * 3

    engine = create_engine(f"sqlite:///{tmp_path}/db.sqlite")
    init_db(engine)
    factory = sessionmaker(engine)
    server, url = make_server(images, factory)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, data=None, address=url, **headers):
        body = None if data is None else json.dumps(data).encode()
        request = urllib.request.Request(address.replace("/?", path + "?"), body, headers)
        return urllib.request.urlopen(request).read()

    def status(*args, **kwargs):
        with pytest.raises(urllib.error.HTTPError) as error:
            call(*args, **kwargs)
        return error.value.code

    digest, path = images[0]
    assert b"<title>" in call("/")
    assert call(f"/image/{digest}") == path.read_bytes()
    call("/label", {"image": digest, "label": "ai"})
    call("/label", {"image": digest, "label": "real"})
    assert json.loads(call("/images"))[0] == [digest, "real"]
    with factory() as session:
        assert session.scalars(select(Label.label)).all() == ["real"]

    assert status("/images", address=url[:-1]) == 403
    assert status("/images", Host="evil.example") == 403
    assert status("/image/../../db.sqlite") == 404
    assert status("/label", {"image": digest, "label": "x"}) == 400
    server.shutdown()
