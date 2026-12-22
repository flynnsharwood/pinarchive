"""
accounts 1-n boards n-n pins 1-n files

Nothing is deleted when it disappears from Pinterest: boards and board_pins get a
removed_at date, and the files stay on disk.
"""

from datetime import datetime, timezone

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String, unique=True)


class Board(Base):
    __tablename__ = "boards"
    __table_args__ = (UniqueConstraint("account_id", "board_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    board_id: Mapped[str] = mapped_column(String)  # Pinterest's id
    name: Mapped[str] = mapped_column(String)
    url: Mapped[str] = mapped_column(String)
    privacy: Mapped[str | None] = mapped_column(String)
    # True until a sync has finished cleanly. Pins are saved newest first, so after an
    # interrupted run there can be a gap below the newest known pins.
    needs_full_sync: Mapped[bool] = mapped_column(default=True)
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_synced_at: Mapped[datetime | None]
    removed_at: Mapped[datetime | None]


class Pin(Base):
    __tablename__ = "pins"

    pin_id: Mapped[str] = mapped_column(String, primary_key=True)
    title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(Text)  # the page the pin points to
    created_at: Mapped[datetime | None]
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)


class BoardPin(Base):
    """A pin's place on a board. The same pin can be on several boards and sections."""

    __tablename__ = "board_pins"

    board_id: Mapped[int] = mapped_column(ForeignKey("boards.id"), primary_key=True)
    section_id: Mapped[str] = mapped_column(String, primary_key=True, default="")
    pin_id: Mapped[str] = mapped_column(
        ForeignKey("pins.pin_id"), primary_key=True, index=True
    )
    section_title: Mapped[str | None] = mapped_column(String)
    complete: Mapped[bool] = mapped_column(default=False)  # every file is on disk
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    removed_at: Mapped[datetime | None]


class File(Base):
    """One file on disk. Carousels have several per pin, and each board has its own path."""

    __tablename__ = "files"

    id: Mapped[int] = mapped_column(primary_key=True)
    pin_id: Mapped[str] = mapped_column(ForeignKey("pins.pin_id"), index=True)
    path: Mapped[str] = mapped_column(Text, unique=True)  # relative to storage.root
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    source_url: Mapped[str | None] = mapped_column(Text)
    added_at: Mapped[datetime] = mapped_column(default=utcnow)


class Label(Base):
    """Your own verdict on an image, by content, so it also holds for copies."""

    __tablename__ = "labels"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(10))  # ai, real or unsure
    labelled_at: Mapped[datetime] = mapped_column(default=utcnow)


class Fingerprint(Base):
    """What an archived image looks like, to recognise other sizes and formats of it."""

    __tablename__ = "fingerprints"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    phash: Mapped[str] = mapped_column(String(16))  # 64 bits, hex
    width: Mapped[int]
    height: Mapped[int]


class Copy(Base):
    """A copy of an archived image on the web, at least as large as ours."""

    __tablename__ = "copies"
    __table_args__ = (UniqueConstraint("sha256", "url"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64))
    url: Mapped[str] = mapped_column(Text)
    page_url: Mapped[str | None] = mapped_column(Text)
    width: Mapped[int]
    height: Mapped[int]
    larger: Mapped[bool]  # and not just enlarged
    source: Mapped[str] = mapped_column(String)  # userscript or reverse-search
    found_at: Mapped[datetime] = mapped_column(default=utcnow)


class ImageSearch(Base):
    """One request to a reverse image search, to stay within the free monthly amount."""

    __tablename__ = "image_searches"

    id: Mapped[int] = mapped_column(primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    engine: Mapped[str] = mapped_column(String)
    searched_at: Mapped[datetime] = mapped_column(default=utcnow)


class Violation(Base):
    """A pin that Pinterest took down or flagged, and why. Kept if Pinterest forgets it."""

    __tablename__ = "violations"

    action_id: Mapped[str] = mapped_column(String, primary_key=True)  # Pinterest's id
    account: Mapped[str] = mapped_column(String)
    pin_id: Mapped[str] = mapped_column(String, index=True)  # often not in pins
    board: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String)  # Deactivated, Reinstated, ...
    reason: Mapped[str] = mapped_column(String)
    explanation: Mapped[str] = mapped_column(Text)
    policy_url: Mapped[str | None] = mapped_column(Text)
    preview_url: Mapped[str | None] = mapped_column(Text)
    masked: Mapped[bool] = mapped_column(default=False)  # Pinterest blurs the picture
    appealed: Mapped[bool] = mapped_column(default=False)
    found_at: Mapped[datetime | None]
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
