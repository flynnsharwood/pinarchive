import hashlib
import logging
import os
import re

log = logging.getLogger(__name__)

UNWANTED = {"ai", "delete", "deleted", "remove", "removed"}


def folder_kind(*names):
    """
    "unwanted", "move" or None, by the words in the names of a file's board and section.
    A name that says both, like "move / delete", counts as "move".
    """
    words = {word for name in names for word in re.split(r"[^a-z0-9]+", name.lower())}
    if "move" in words:
        return "move"
    return "unwanted" if words & UNWANTED else None


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def link_duplicate(path, original):
    """Replace path with a hardlink to original, which has the same content."""
    if os.path.samefile(path, original):
        return
    temp = path.with_name(path.name + ".link")
    try:
        os.link(original, temp)
        os.replace(temp, path)
    except OSError as exc:  # e.g. another filesystem: keep the separate copy
        log.debug("cannot link %s: %s", path, exc)
        temp.unlink(missing_ok=True)


def find_file(root, hidden, relative):
    """The file's place in the archive or, after "tidy", in the hidden folder. Or None."""
    for base in (root, hidden):
        if base and (base / relative).is_file():
            return base / relative
    return None
