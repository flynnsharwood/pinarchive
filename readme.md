# pinarchive

Pinterest archival system: finds an account's boards, downloads new pins with
[gallery-dl](https://github.com/mikf/gallery-dl), keeps an index in PostgreSQL and
rebuilds the [pixBoards](https://github.com/flynnsharwood/pixBoards) site.

## Setup

```sh
python -m venv .venv && .venv/bin/pip install -e '.[test]'
cp configs/accounts.example.yml configs/accounts.yml   # then edit it
createdb -h localhost -U postgres pinterest
.venv/bin/pinarchive init-db
```

`pixboards` is a separate program and has to be on the PATH.

## Commands

| Command | What it does |
|---|---|
| `init-db` | Create the tables (existing ones are not changed) |
| `sync [--full] [--account NAME]` | Download new pins and index them |
| `verify [--hash]` | Compare the database with the files on disk; changes nothing |
| `tidy [--apply]` | Move ai/delete/move folders and their duplicates to `storage.hidden` |
| `deleted [--build]` | Collect links to files whose pin is gone from Pinterest, as a pixBoards site |
| `label [--count N]` | Label images as AI or not on a local page, to test AI detectors with |
| `serve` | Local server for the browser userscript; prints the link to install it |
| `duplicates [--delete]` | List pins saved twice in one place; `--delete` removes the extra ones on Pinterest |
| `violations` | List pins that Pinterest took down, with its reasons, on a page: `~/.local/share/pinarchive/violations.html` |
| `older FOLDER [--choose]` | Compare an older download with the archive and list what is missing on a page: `~/.local/share/pinarchive/older-pins.html`; `--choose` shows them one by one, to add them to the archive |
| `find-larger [--limit N \| --per-day N] [--dry-run]` | Search Google for larger copies of small images |
| `build-html` | Run pixBoards |
| `sync-and-build` | `sync`, then `build-html` |

The config is `configs/accounts.yml`, or `pinarchive --config FILE COMMAND`.

## Autostart

`scripts/autostart.sh` waits for the network and PostgreSQL, then runs `sync`, `tidy --apply`, `violations`,
`find-larger --per-day 30` and `build-html`. It logs to `~/.local/state/pinarchive/autostart.log` and sends a desktop
notification if something fails. `PINARCHIVE_DRY=1` only shows the steps.

## Userscript

With `pinarchive serve` running, open the link it prints; Tampermonkey offers to install the script.
- **On Pinterest,** archived images get a yellow outline, also when they appear as someone else's
  pin. Hover to see the folder.
  AI images are dimmed (hover to see them; the menu can hide or show them) if Pinterest labels
  them, or their text or link says so. Most AI images say nothing, so this misses most.
  Pin pages show the image in its original resolution and have a "Full size" button (middle click
  opens the original in a tab). Corners are square. The menu can switch these off, and can hide the
  pins on the home page and the related pins on pin pages.
- **On any page,** the menu entry "Find archived images on this page" compares its images with the
  archive by appearance. Copies at least as large as the archived file are saved in `copies`, and as
  mirrors if imgUploader knows the image. Nothing is sent to the server on other pages until you
  choose this entry. The server downloads the images itself, without your browser's logins.

## Larger copies through Google

`find-larger` uses Cloud Vision's web detection. It needs a key (`google: api_key`) of a project
with the Vision API and billing enabled, and stops at 950 searches a month (1,000 are
free). The smallest images come first; `--dry-run` writes the whole queue to a page. Autostart
searches 30 a day. Images that are or were on a board that isn't public are never sent.

## How sync works

- Files go to `<root>/<board owner>/<board>/[<section>/]`, the same folders and names as
  plain gallery-dl. Files that are already there are indexed, not downloaded again.
- **Incremental:** each board or section is read newest first until `stop_after_known`
  complete pins in a row. The first sync of a board, and the one after an interrupted or
  partly failed sync, reads all of it.
- **`--full`** reads everything, which is the only way to notice pins that were taken off a
  board. They get a `removed_at` date; files are never deleted.
- A new download that is identical to an archived file becomes a hardlink to it. Editing
  such a file in place changes every copy.
- Sections with "ai", "delete", "remove" or "move" in their name are indexed but not downloaded.
- Files moved by `tidy` are not downloaded again. `moves.jsonl` in the hidden folder lists
  every move, to undo them.
- `cookies: firefox` uses the browser's current login, so there is nothing to export.
- Valid cookies are required: logged-out visitors get different pin ids, and sync refuses them.
- Renaming a board on Pinterest starts a new folder; the old one stays.
