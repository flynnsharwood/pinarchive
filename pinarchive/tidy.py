"""
Moves the contents of "ai", "delete" and "move" folders, and their duplicates, out of the
archive into one hidden folder. Nothing is deleted: files keep their relative path there,
and moves.jsonl lists every move.
"""

import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select

from .deleted import pin_id_of
from .models import BoardPin, utcnow
from .storage import folder_kind, sha256

LOG = "moves.jsonl"


@dataclass
class Plan:
    hide: dict = field(default_factory=dict)  # file -> reason
    kept: dict = field(default_factory=dict)  # file in a move folder -> the copy that stays
    unmatched: list = field(default_factory=list)  # in a move folder, no copy elsewhere


def age_key(file):
    """Pin ids grow with time. For copies of one pin, take the file that arrived last."""
    pin_id = file.stem.removeprefix("pinterest_").split("_")[0]
    return (int(pin_id) if pin_id.isdecimal() else -1, file.stat().st_ctime)


def unwanted_pins(session):
    """Pins that are in an ai/delete section on Pinterest. Sync doesn't download those."""
    rows = session.execute(
        select(BoardPin.pin_id, BoardPin.section_title).where(
            BoardPin.section_title.is_not(None), BoardPin.removed_at.is_(None)
        )
    )
    return {pin_id for pin_id, title in rows if folder_kind(title) == "unwanted"}


def make_plan(root, unwanted=frozenset()):
    """unwanted: ids of pins to hide wherever they are, see unwanted_pins()."""
    root = Path(root)
    files = [p for p in sorted(root.rglob("pinterest_*")) if p.is_file() and p.suffix != ".part"]
    kinds = {p: folder_kind(*p.relative_to(root).parts[1:-1]) for p in files}
    by_pin = {p for p in files if pin_id_of(p) in unwanted}
    kinds.update(dict.fromkeys(by_pin, "unwanted"))
    same = defaultdict(set)  # by name (same pin and image) and by content
    digests = {p: sha256(p) for p in files}
    for p in files:
        same[p.stem].add(p)
        same[digests[p]].add(p)

    def copies(p):
        return (same[p.stem] | same[digests[p]]) - {p}

    plan = Plan()
    for p in files:
        if kinds[p] == "unwanted":
            plan.hide[p] = (
                "in an ai/delete section" if p in by_pin else "in an ai/delete folder"
            )
            for copy in copies(p):
                if kinds[copy] != "unwanted":
                    plan.hide[copy] = f"duplicate of {p.relative_to(root)}"

    for p in files:
        if kinds[p] != "move" or p in plan.hide:
            continue
        elsewhere = [c for c in copies(p) if kinds[c] is None and c not in plan.hide]
        if not elsewhere:
            plan.unmatched.append(p)
            continue
        latest = max(elsewhere, key=age_key)
        plan.kept[p] = latest
        for copy in (p, *elsewhere):
            if copy != latest:
                plan.hide[copy] = f"moved; kept {latest.relative_to(root)}"
    # a copy kept for one file must not be hidden because of another
    for latest in plan.kept.values():
        plan.hide.pop(latest, None)
    return plan


def apply_plan(plan, root, hidden):
    root, hidden = Path(root), Path(hidden)
    hidden.mkdir(parents=True, exist_ok=True)
    if hidden.stat().st_dev != root.stat().st_dev:
        raise OSError(f"{hidden} is not on the same filesystem as {root}")
    targets = {file: hidden / file.relative_to(root) for file in plan.hide}
    if existing := [t for t in targets.values() if t.exists()]:
        raise FileExistsError(f"already hidden, nothing moved: {existing[0]}")

    with open(hidden / LOG, "a", encoding="utf-8") as log:
        for file, target in targets.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            entry = {"from": str(file), "to": str(target), "reason": plan.hide[file]}
            log.write(json.dumps({"at": utcnow().isoformat(), **entry}) + "\n")
            log.flush()
            os.rename(file, target)
