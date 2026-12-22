"""Finds archived files whose pin is no longer on any board. Reads Pinterest, writes links."""

import logging
import os
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from .sync import check_id

log = logging.getLogger(__name__)
PREFIX = "pinterest_"


@dataclass
class Live:
    """What is on Pinterest now."""

    pins: set = field(default_factory=set)
    folders: set = field(default_factory=set)  # "<owner>/<board>"


@dataclass
class Found:
    deleted: list = field(default_factory=list)
    moved: list = field(default_factory=list)  # the same image is on a board as another pin
    unlisted: list = field(default_factory=list)  # still exists, but no board lists it
    unknown: dict = field(default_factory=lambda: defaultdict(list))  # by "<owner>/<board>"


def list_live(clients):
    """clients: {username: PinterestClient}. Any error is raised: a partial list is useless."""
    live = Live()
    done = set()
    for username, client in clients.items():
        for board in client.list_boards(username):
            if board["id"] in done:  # shared between the accounts
                continue
            done.add(board["id"])
            owner = board["url"].strip("/").split("/")[0]
            live.folders.add(f"{owner}/{board['name'].replace('/', '_')}")
            count = 0
            for pin in client.list_pins(board["id"], board["url"]):
                if not pin.get("id") or pin.get("type", "pin") != "pin":
                    continue
                check_id(pin["id"])
                live.pins.add(str(pin["id"]))
                count += 1
            log.info("%s/%s: %d pins", owner, board["name"], count)
            if not count and board.get("pin_count"):
                raise RuntimeError(f"Pinterest returned none of the pins of {board['name']}")
    return live


def is_live(name, pins):
    """name: "pinterest_<pin id>[_<media id>].<ext>"; opaque pin ids can contain "_" too."""
    parts = Path(name).stem.removeprefix(PREFIX).split("_")
    return any("_".join(parts[:n]) in pins for n in range(1, len(parts) + 1))


def pin_id_of(file):
    name = file.stem.removeprefix(PREFIX)
    first = name.split("_")[0]
    return first if first.isdecimal() else name


def find_deleted(root, live, pin_exists, saved_again=lambda file, is_live: False):
    """saved_again(file, is_live): is the same picture archived from a pin that still exists?"""
    root = Path(root)
    pin_exists = cache(pin_exists)
    leftover = []
    for file in sorted(root.rglob(PREFIX + "*")):
        if not file.is_file() or file.suffix == ".part":
            continue
        if not is_live(file.name, live.pins):
            leftover.append(file)

    found = Found()
    for file in leftover:
        folder = "/".join(file.relative_to(root).parts[:2])
        if folder not in live.folders:
            found.unknown[folder].append(file)
        elif pin_exists(pin_id_of(file)):
            found.unlisted.append(file)
        elif saved_again(file, lambda path: is_live(Path(path).name, live.pins)):
            found.moved.append(file)
        else:
            found.deleted.append(file)
    return found


def link_folder(files, root, target):
    """Make target a tree of symlinks to files. Only ever removes symlinks from it."""
    target = Path(target)
    wanted = {target / file.relative_to(root): file for file in files}
    for path in list(target.rglob("*")):
        if path.is_symlink() and path not in wanted:
            path.unlink()
    for path, file in wanted.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            if Path(os.readlink(path)) == file:
                continue
            path.unlink()
        path.symlink_to(file)
    for folder in sorted((p for p in target.rglob("*") if p.is_dir()), reverse=True):
        if not any(folder.iterdir()):
            folder.rmdir()
