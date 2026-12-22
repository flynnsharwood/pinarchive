from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select

from .models import File
from .storage import find_file, sha256


@dataclass
class Report:
    checked: int = 0
    missing: list = field(default_factory=list)
    changed: list = field(default_factory=list)
    untracked: list = field(default_factory=list)  # on disk, not in the database

    @property
    def ok(self):
        return not (self.missing or self.changed)


def verify_storage(root, session, check_hash=False, hidden=None):
    """Compare the database with the files on disk. Changes nothing."""
    root = Path(root)
    hidden = Path(hidden) if hidden else None
    if not root.is_dir():
        raise FileNotFoundError(f"storage root {root} does not exist")

    report = Report()
    tracked = set()
    for path, size, digest in session.execute(
        select(File.path, File.size, File.sha256).order_by(File.path)
    ):
        tracked.add(path)
        report.checked += 1
        file = find_file(root, hidden, path)
        if file is None:
            report.missing.append(path)
        elif file.stat().st_size != size or (check_hash and sha256(file) != digest):
            report.changed.append(path)

    for file in root.rglob("*"):
        if file.is_file():
            path = file.relative_to(root).as_posix()
            if path not in tracked:
                report.untracked.append(path)
    report.untracked.sort()
    return report
