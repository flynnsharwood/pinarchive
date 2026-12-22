import logging
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path

from sqlalchemy import select

from .models import Account, Board, BoardPin, File, Pin, utcnow
from .pinterest import PinterestClient
from .storage import find_file, folder_kind, link_duplicate, sha256

log = logging.getLogger(__name__)


class LoggedOutError(Exception):
    """
    Pinterest gives logged-out visitors other pin ids ("e1_Afq...") than a logged-in user.
    Accepting them would download and index every pin again. A logged-in user gets numeric
    ids, and for a few pins opaque ones without the "e1_" ("AWG-o4p..."), which are fine.
    """


def check_id(pin_id):
    if str(pin_id).startswith("e1_"):
        raise LoggedOutError(
            "Pinterest returned logged-out pin ids; export fresh cookies for this account"
        )


@dataclass
class Result:
    new_pins: int = 0
    downloaded: int = 0
    failed: int = 0
    removed: int = 0
    seen: set = field(default_factory=set)  # (section id, pin id)


def parse_date(value):
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None


class FeedTracker:
    """Records one feed (a board's own pins, or one section) while it is downloaded."""

    def __init__(
        self, session, root, board, result, stop_after=None, section=None, hidden=None
    ):
        self.session = session
        self.root = Path(root)
        self.hidden = Path(hidden) if hidden else None
        self.board = board
        self.result = result
        self.stop_after = stop_after  # None: read the whole feed
        self.section_id = section["id"] if section else ""
        self.section_title = section.get("title") if section else None
        # ai/delete/move sections: "tidy" needs to know their pins, nobody needs the files
        self.download = folder_kind(board.name, self.section_title or "") is None
        self.pin_id = None
        self.failed = 0

    def track(self, pins):
        known = 0
        for pin in pins:
            if not pin.get("id") or pin.get("type", "pin") != "pin":
                continue  # feeds can contain ads and suggestions

            check_id(pin["id"])
            entry = self._begin(pin)
            was_known = entry.complete and entry.removed_at is None
            entry.removed_at = None

            yield pin  # gallery-dl handles the pin's files before asking for the next

            # "count" is missing if gallery-dl could not read the pin
            if "count" not in pin:
                self.file_failed(f"pin {self.pin_id}")
            entry.complete = not self.failed
            self.session.commit()

            known = known + 1 if was_known and entry.complete else 0
            if self.stop_after and known >= self.stop_after:
                return

    def _begin(self, data):
        self.pin_id = str(data["id"])
        self.failed = 0
        self.result.seen.add((self.section_id, self.pin_id))

        pin = self.session.get(Pin, self.pin_id)
        if pin is None:
            pin = Pin(pin_id=self.pin_id)
            self.session.add(pin)
        # keep what we have if Pinterest no longer returns it
        pin.title = data.get("title") or data.get("grid_title") or pin.title
        pin.description = data.get("description") or pin.description
        pin.link = data.get("link") or pin.link
        pin.created_at = parse_date(data.get("created_at")) or pin.created_at
        self.session.flush()

        key = (self.board.id, self.section_id, self.pin_id)
        entry = self.session.get(BoardPin, key)
        if entry is None:
            entry = BoardPin(
                board_id=self.board.id,
                section_id=self.section_id,
                pin_id=self.pin_id,
                complete=False,
            )
            self.session.add(entry)
            self.result.new_pins += 1
        entry.section_title = self.section_title
        return entry

    def file_failed(self, url):
        log.warning("not saved: %s", url)
        self.failed += 1
        self.result.failed += 1

    def find(self, path):
        return find_file(self.root, self.hidden, path.relative_to(self.root))

    def file_saved(self, url, path, new):
        relative = path.relative_to(self.root).as_posix()
        path = self.find(path)
        size = path.stat().st_size
        row = self.session.scalar(select(File).where(File.path == relative))
        if row is not None and not new and row.size == size:
            return

        digest = sha256(path)
        if new:
            self.result.downloaded += 1
            self._link(path, relative, digest)

        if row is None:
            row = File(path=relative)
            self.session.add(row)
        row.pin_id = self.pin_id
        row.size = size
        row.sha256 = digest
        row.source_url = url

    def _link(self, path, relative, digest):
        """Share disk space with an identical file. Only done for new downloads."""
        others = select(File.path).where(File.sha256 == digest, File.path != relative)
        for other in self.session.scalars(others):
            original = self.root / other
            # the file may have been edited since it was recorded
            if original.is_file() and sha256(original) == digest:
                link_duplicate(path, original)
                return


class SyncManager:
    def __init__(self, cfg, session_factory, client_class=PinterestClient):
        self.root = cfg["storage"]["root"]
        self.hidden = cfg["storage"].get("hidden")
        self.stop_after = cfg["sync"]["stop_after_known"]
        self.session_factory = session_factory
        self.client_class = client_class

    def sync_account(self, account, full=False):
        """Sync all boards of an account. Returns False if anything went wrong."""
        username = account["username"]
        client = self.client_class(self.root, account.get("cookies"))
        ok = True

        with self.session_factory() as session:
            try:
                listed = client.list_boards(username)
            except Exception as exc:
                log.error("%s: cannot list boards: %s", username, exc)
                return False

            boards = self._update_boards(session, username, listed)
            for board in boards:
                name = f"{username}/{board.name}"
                try:
                    ok &= self.sync_board(session, client, board, name, full)
                except LoggedOutError as exc:
                    log.error("%s: %s", name, exc)
                    session.rollback()
                    return False  # the other boards would fail too
                except Exception:
                    log.exception("%s: sync failed", name)
                    session.rollback()
                    ok = False
        return ok

    def _update_boards(self, session, username, listed):
        account = session.scalar(select(Account).where(Account.username == username))
        if account is None:
            account = Account(username=username)
            session.add(account)
            session.flush()

        known = {
            b.board_id: b
            for b in session.scalars(select(Board).where(Board.account_id == account.id))
        }
        current = {}
        for data in listed:
            board_id = str(data["id"])
            board = known.get(board_id)
            if board is None:
                board = Board(account_id=account.id, board_id=board_id)
                session.add(board)
            board.name = data["name"]
            board.url = data["url"]
            board.privacy = data.get("privacy")
            board.removed_at = None
            current[board_id] = board

        gone = [b for i, b in known.items() if i not in current and not b.removed_at]
        if gone and not current:
            log.warning("%s: Pinterest returned no boards; none marked removed", username)
            gone = []
        # without a valid login Pinterest just leaves the secret boards out
        if not any(b.privacy == "secret" for b in current.values()):
            secret = [b for b in gone if b.privacy == "secret"]
            if secret:
                log.warning(
                    "%s: no secret boards returned, are the cookies still valid? "
                    "Not marked removed: %s",
                    username,
                    ", ".join(b.name for b in secret),
                )
                gone = [b for b in gone if b.privacy != "secret"]
        for board in gone:
            log.info("%s/%s is no longer on Pinterest; files kept", username, board.name)
            board.removed_at = utcnow()

        session.commit()
        return list(current.values())

    def sync_board(self, session, client, board, name, full=False):
        full = full or board.needs_full_sync
        log.info("%s: %s sync", name, "full" if full else "incremental")
        board.needs_full_sync = True  # until this run has finished cleanly
        session.commit()

        result = Result()
        for section in (None, *client.list_sections(board.board_id, board.url)):
            tracker = FeedTracker(
                session,
                self.root,
                board,
                result,
                stop_after=None if full else self.stop_after,
                section=section,
                hidden=self.hidden,
            )
            status = client.sync_feed(board.url, tracker, section and section["id"])
            session.commit()
            if status:
                log.error("%s: stopped early (gallery-dl status %d)", name, status)
                return False

        if full:
            self._mark_removed(session, client, board, name, result)
        board.needs_full_sync = result.failed > 0
        board.last_synced_at = utcnow()
        session.commit()

        log.info(
            "%s: %d new pins, %d files downloaded, %d failed, %d removed from the board",
            name,
            result.new_pins,
            result.downloaded,
            result.failed,
            result.removed,
        )
        return not result.failed

    def _mark_removed(self, session, client, board, name, result):
        """Only valid after a full sync: an incremental one doesn't see the old pins."""
        entries = session.scalars(
            select(BoardPin).where(
                BoardPin.board_id == board.id, BoardPin.removed_at.is_(None)
            )
        ).all()
        if entries and not result.seen:
            log.warning("%s: Pinterest returned no pins; none marked removed", name)
            return
        listed = {pin_id for _, pin_id in result.seen}
        for entry in entries:
            if (entry.section_id, entry.pin_id) in result.seen:
                continue
            # on this board in another section, or gone
            if entry.pin_id in listed or not client.pin_exists(entry.pin_id):
                entry.removed_at = utcnow()
                result.removed += 1
