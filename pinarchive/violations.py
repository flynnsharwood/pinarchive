"""Why Pinterest took pins down: its "Reports and violations" list, kept and shown as a page."""

import html
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from .deleted import PREFIX, pin_id_of
from .models import Violation, utcnow
from .pages import PIN, data_attributes, options, web_link, write
from .sync import check_id

DETAILS = "https://www.pinterest.com/reports-and-violations/violations/saved/details/{}/"
# The page lists these pins, but never shows, links or loads the picture.
WITHHELD = {"child safety"}
APPEAL_CLOSED = "Your window to appeal this violation has closed."


def save(session, account, items):
    """Add or update entries. Those that Pinterest no longer lists are kept."""
    for item in items:
        about, status = item["object_information"], item["latest_status"]
        check_id(about["id"])
        policy = item.get("policy_violation") or {}
        text = (status.get("explanation") or {}).get("text") or ""
        entry = session.get(Violation, item["action_id"]) or Violation(action_id=item["action_id"])
        entry.account = account
        entry.pin_id = str(about["id"])
        entry.board = about.get("name")
        entry.status = status["component"]["value"]
        entry.reason = policy.get("name") or "No reason given"
        entry.explanation = re.sub(r"\s*View policy\s*", " ", text).strip()
        entry.policy_url = policy.get("url")
        entry.preview_url = about.get("preview_url")
        entry.masked = about.get("image_mask_status") not in (None, "none")
        entry.appealed = any(
            step.get("status_name") == "Submit appeal" for step in item.get("action_history") or []
        )
        stamp = status.get("timestamp")
        entry.found_at = datetime.fromtimestamp(stamp, timezone.utc) if stamp else None
        entry.last_seen_at = utcnow()
        session.add(entry)


def local_files(folders, pin_ids):
    """{pin id: file}, by file name: pins deleted early on are not in the database."""
    found = defaultdict(list)
    for folder in folders:
        for file in sorted(Path(folder).rglob(PREFIX + "*")):
            if file.suffix != ".part" and (pin_id := pin_id_of(file)) in pin_ids:
                found[pin_id].append(file)
    return {pin_id: files[0] for pin_id, files in found.items()}


def card(entry, file):
    removed = entry.status != "Reinstated"
    if entry.reason.lower() in WITHHELD and (file or entry.preview_url):
        picture, place = "<span>Picture left out on purpose</span>", ""
    else:
        source = file.as_uri() if file else entry.preview_url
        picture = "<span>No picture left</span>"
        if source:
            picture += (
                f'<img loading="lazy" alt="" referrerpolicy="no-referrer" onerror="this.remove()"'
                f' src="{html.escape(source)}">'
            )
        if file:
            picture = f'<a href="{html.escape(file.as_uri())}" target="_blank">{picture}</a>'
        place = "In the archive" if file else "Not in the archive"
    explanation = entry.explanation.replace(APPEAL_CLOSED, "").strip()
    notes = [
        place,
        "Appealed" if entry.appealed else "",
        "Too late to appeal" if removed and APPEAL_CLOSED in entry.explanation else "",
    ]
    link = web_link(DETAILS.format(entry.pin_id), "Details on Pinterest")
    if not removed:
        link = web_link(PIN.format(entry.pin_id), "Pin") + " · " + link
    attributes = data_attributes(
        status=entry.status, reason=entry.reason, account=entry.account
    )
    return (
        f'<article{attributes}><div class="picture">{picture}</div>'
        f"<h2>{web_link(entry.policy_url, entry.reason)}</h2>"
        f'<p class="{"removed" if removed else "back"}">{html.escape(entry.status)}'
        f"{f' · {entry.found_at:%Y-%m-%d}' if entry.found_at else ''}</p>"
        f"<p>{html.escape(entry.account)} / {html.escape(entry.board or '?')}</p>"
        f"<p>{html.escape(explanation)}</p>"
        f"<p><small>{'. '.join(filter(None, notes))}</small></p><p>{link}</p></article>"
    )


def write_page(session, folders, path):
    """Returns the entries that are on the page."""
    entries = session.scalars(
        select(Violation).order_by(Violation.found_at.desc(), Violation.action_id)
    ).all()
    files = local_files(folders, {entry.pin_id for entry in entries})
    statuses = [entry.status for entry in entries]
    filters = (
        options("status", statuses, "Deactivated" if "Deactivated" in statuses else "")
        + options("reason", [entry.reason for entry in entries])
        + options("account", [entry.account for entry in entries])
    )
    write(
        path,
        "Pins taken down by Pinterest",
        'From Pinterest\'s "Reports and violations" page. "Reinstated" pins were flagged, then put back.',
        filters,
        [card(entry, files.get(entry.pin_id)) for entry in entries],
    )
    return entries
