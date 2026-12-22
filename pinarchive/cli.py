import os
import subprocess
import sys
import webbrowser
from collections import Counter
from pathlib import Path

import click
from sqlalchemy.exc import OperationalError, ProgrammingError

from .choose import Chooser
from .choose import make_server as make_choice_server
from .config import ConfigError, expand, load_config
from .copies import Mirrors
from .db import get_engine, get_session_factory, init_db
from .deleted import find_deleted, link_folder, list_live
from .duplicates import find_duplicates, list_pins, remove, write_page
from .google import (
    SearchError,
    choose,
    find_larger,
    used_this_month,
    used_today,
    write_found,
    write_queue,
)
from .label import make_server, pick
from .logging_conf import configure_logging
from .looks import Index, open_image, update_fingerprints
from .older import MISSING, compare, flagged
from .older import write_page as write_older
from .pinterest import PinterestClient
from .pixboards import generate_html
from .serve import Archive, load_token
from .serve import make_server as make_api_server
from .sync import SyncManager
from .tidy import apply_plan, make_plan, unwanted_pins
from .verify import verify_storage
from .violations import save as save_violations
from .violations import write_page as write_violations

CONFIG_FILE = "configs/accounts.yml"


class Group(click.Group):
    """Shows expected errors as one line instead of a traceback."""

    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except (ConfigError, FileNotFoundError, subprocess.CalledProcessError, SearchError) as exc:
            raise click.ClickException(str(exc)) from exc
        except OperationalError as exc:
            raise click.ClickException(f"database: {exc.orig}") from exc
        except ProgrammingError as exc:
            raise click.ClickException(
                f"database: {exc.orig}\nHave you run 'pinarchive init-db'?"
            ) from exc


@click.group(cls=Group)
@click.option("--config", default=CONFIG_FILE, show_default=True)
@click.pass_context
def cli(ctx, config):
    configure_logging()
    ctx.obj = load_config(config)


def run_sync(cfg, full, usernames):
    accounts = cfg["accounts"]
    if usernames:
        unknown = set(usernames) - {a["username"] for a in accounts}
        if unknown:
            raise click.BadParameter(f"not in the config: {', '.join(sorted(unknown))}")
        accounts = [a for a in accounts if a["username"] in usernames]

    manager = SyncManager(cfg, get_session_factory(cfg))
    # a list, so that one failing account doesn't stop the others
    return all([manager.sync_account(a, full=full) for a in accounts])


def run_build(cfg, key="command"):
    command = (cfg.get("pixboards") or {}).get(key)
    if not command:
        raise ConfigError(f"'pixboards: {key}' is missing from the config")
    generate_html(command)


def sync_options(f):
    f = click.option(
        "--full", is_flag=True, help="Read whole boards; also finds removed pins."
    )(f)
    return click.option(
        "--account", "usernames", multiple=True, help="Only this account (repeatable)."
    )(f)


@cli.command("init-db")
@click.pass_obj
def init_db_command(cfg):
    """Create the database tables."""
    init_db(get_engine(cfg))
    click.echo("tables ready")


@cli.command()
@sync_options
@click.pass_obj
def sync(cfg, full, usernames):
    """Download new pins and update the database."""
    if not run_sync(cfg, full, usernames):
        sys.exit(1)


@cli.command()
@click.option("--hash", "check_hash", is_flag=True, help="Also compare file contents.")
@click.pass_obj
def verify(cfg, check_hash):
    """Compare the database with the files on disk."""
    with get_session_factory(cfg)() as session:
        report = verify_storage(
            cfg["storage"]["root"], session, check_hash, cfg["storage"]["hidden"]
        )
    for label in ("missing", "changed"):
        for path in getattr(report, label):
            click.echo(f"{label}: {path}")
    click.echo(
        f"{report.checked} files checked: {len(report.missing)} missing, "
        f"{len(report.changed)} changed; {len(report.untracked)} not in the database"
    )
    if not report.ok:
        sys.exit(1)


@cli.command()
@click.option("--apply", is_flag=True, help="Move the files. Without it, only show the plan.")
@click.pass_obj
def tidy(cfg, apply):
    """Hide ai/delete/move folders, and copies of what is in them, in the hidden folder."""
    root, hidden = Path(cfg["storage"]["root"]), cfg["storage"]["hidden"]
    with get_session_factory(cfg)() as session:
        plan = make_plan(root, unwanted_pins(session))
    for file, reason in sorted(plan.hide.items()):
        click.echo(f"hide: {file.relative_to(root)} ({reason})")
    for file in plan.unmatched:
        click.echo(f"no copy elsewhere, left in place: {file.relative_to(root)}")
    if apply:
        apply_plan(plan, root, hidden)
    click.echo(
        f"{len(plan.hide)} files {'moved' if apply else 'would be moved'} to {hidden}; "
        f"{len(plan.unmatched)} left in place"
    )


@cli.command()
@click.option("--build", is_flag=True, help="Also build the pixBoards site.")
@click.pass_obj
def deleted(cfg, build):
    """Find files whose pin is gone from Pinterest and collect links to them."""
    root, target = cfg["storage"]["root"], cfg["storage"]["deleted_links"]
    clients = {
        a["username"]: PinterestClient(root, a.get("cookies")) for a in cfg["accounts"]
    }
    live = list_live(clients)

    def pin_exists(pin_id):  # each account only finds the pins on its own secret boards
        return any(client.pin_exists(pin_id) for client in clients.values())

    init_db(get_engine(cfg))
    with get_session_factory(cfg)() as session:
        update_fingerprints(session, Path(root), Path(cfg["storage"]["hidden"]))
        index = Index(session, Path(root), Path(cfg["storage"]["hidden"]))

    def saved_again(file, is_live):
        try:
            return index.find(open_image(file), accept=is_live) is not None
        except OSError:  # a video
            return False

    found = find_deleted(root, live, pin_exists, saved_again)
    link_folder(found.deleted, root, target)
    for folder, files in sorted(found.unknown.items()):
        click.echo(f"cannot tell, board not visible: {folder} ({len(files)} files)")
    click.echo(
        f"{len(found.deleted)} deleted, linked in {target}; {len(found.unlisted)} still "
        f"exist but are not listed on a board; {len(found.moved)} saved again as another pin"
    )
    if build:
        run_build(cfg, "deleted_command")


@cli.command()
@click.option("--count", default=200, show_default=True)
@click.option("--open/--no-open", "open_page", default=True, help="Open the browser.")
@click.pass_obj
def label(cfg, count, open_page):
    """Label images as AI or not, on a page only this computer can open."""
    init_db(get_engine(cfg))
    click.echo("choosing images ...")
    images = pick(cfg["storage"]["root"], cfg["storage"]["hidden"], count)
    server, url = make_server(images, get_session_factory(cfg))
    click.echo(f"{len(images)} images at {url}\nCtrl+C stops it; labels are saved as you go.")
    if open_page:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def prepare_matching(cfg):
    """Returns (session factory, root, hidden, mirrors) with all fingerprints up to date."""
    init_db(get_engine(cfg))
    factory = get_session_factory(cfg)
    root, hidden = Path(cfg["storage"]["root"]), Path(cfg["storage"]["hidden"])
    with factory() as session:
        if added := update_fingerprints(session, root, hidden):
            click.echo(f"{added} images fingerprinted")
    env_file = (cfg.get("mirrors") or {}).get("env_file")
    return factory, root, hidden, Mirrors(expand(env_file)) if env_file else None


@cli.command()
@click.option("--port", default=8798, show_default=True)
@click.pass_obj
def serve(cfg, port):
    """Run the local server that the browser userscript talks to."""
    factory, root, hidden, mirrors = prepare_matching(cfg)
    token = load_token(expand("~/.local/share/pinarchive/token"))
    server = make_api_server(Archive(factory, root, hidden, mirrors), token, port)
    click.echo(f"Install the userscript: http://127.0.0.1:{port}/pinarchive.user.js?token={token}")
    click.echo("Running. Ctrl+C stops it.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


@cli.command()
@click.option("--delete", is_flag=True, help="Delete the extra pins on Pinterest. Not undoable.")
@click.option("--limit", type=int, help="Delete at most this many.")
@click.pass_obj
def duplicates(cfg, delete, limit):
    """List pins saved more than once in the same board and section."""
    root, hidden = Path(cfg["storage"]["root"]), Path(cfg["storage"]["hidden"])
    clients = {a["username"]: PinterestClient(root, a.get("cookies")) for a in cfg["accounts"]}
    with get_session_factory(cfg)() as session:
        groups = find_duplicates(session, root, hidden, list_pins(clients))
    page = Path(expand("~/.local/share/pinarchive/duplicates.html"))
    page.parent.mkdir(parents=True, exist_ok=True)
    write_page(groups, {}, page)
    click.echo(f"{sum(len(g.extra) for g in groups)} extra pins, listed in {page}")
    if not delete:
        return
    # the browser can be logged in as somebody else than the config says
    logins = {client.logged_in_as(): client for client in clients.values()}
    click.echo("logged in as " + ", ".join(sorted(filter(None, logins))))
    status = {}
    try:
        for pin, result in remove(groups, logins, page.with_name("removed_pins.jsonl"), limit):
            status[pin["id"]] = result
            click.echo(f"{pin['id']} {result}")
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        write_page(groups, status, page)


@cli.command()
@click.pass_obj
def violations(cfg):
    """List the pins Pinterest took down, with its reasons, on a page."""
    root = cfg["storage"]["root"]
    init_db(get_engine(cfg))
    page = Path(expand("~/.local/share/pinarchive/violations.html"))
    page.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    with get_session_factory(cfg)() as session:
        for account in cfg["accounts"]:
            client = PinterestClient(root, account.get("cookies"))
            # the browser can be logged in as somebody else than the config says
            login = client.logged_in_as()
            if login and login not in done:
                items = client.list_violations()
                save_violations(session, login, items)
                session.commit()
                done.add(login)
                click.echo(f"{login}: {len(items)} listed by Pinterest")
        entries = write_violations(session, [root, cfg["storage"]["hidden"]], page)
        reasons = Counter(e.reason for e in entries if e.status != "Reinstated")
    for reason, count in reasons.most_common():
        click.echo(f"{count:4} {reason}")
    click.echo(f"{reasons.total()} pins taken down, {len(entries) - reasons.total()} put back: {page}")
    if not done:
        raise click.ClickException("not logged in to Pinterest, so nothing was updated")
    if missing := {a["username"] for a in cfg["accounts"]} - done:
        click.echo(f"not logged in as {', '.join(sorted(missing))}: showing what was stored before")


@cli.command()
@click.argument("folder", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--choose", is_flag=True, help="Show the missing ones one by one, to add them.")
@click.option("--open/--no-open", "open_page", default=True, help="With --choose: open the browser.")
@click.pass_obj
def older(cfg, folder, choose, open_page):
    """List the pictures in FOLDER, an older download, that the archive doesn't have."""
    factory, root, hidden, _ = prepare_matching(cfg)
    folder, data = folder.resolve(), Path(expand("~/.local/share/pinarchive"))
    data.mkdir(parents=True, exist_ok=True)
    page = data / "older-pins.html"
    with factory() as session:
        found = compare(session, folder, root, hidden)
        write_older(session, found, folder, page)
        reasons = flagged(session)
    for status, count in Counter(one.status for one in found.values()).most_common():
        click.echo(f"{count:5} {status}")
    click.echo(f"See {page}")
    if not choose:
        return
    log = data / "older-choices.jsonl"
    chooser = Chooser(found, folder, root, log, data / "undone", reasons)
    missing = sum(one.status == MISSING for one in found.values())
    click.echo(f"{len(chooser.items)} to choose from; {missing - len(chooser.items)} left out")
    server, url = make_choice_server(chooser)
    click.echo(f"{url}\nCtrl+C stops it; every choice is saved as you go.")
    if open_page:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        click.echo(f"\n{len(chooser.added)} added to {root}")


@cli.command("find-larger")
@click.option("--limit", default=20, show_default=True, help="Images to search for.")
@click.option("--per-day", type=int, help="Instead of --limit: up to this many a day.")
@click.option("--max-side", default=1000, show_default=True, help="Only images up to this size.")
@click.option("--dry-run", is_flag=True, help="Only write the queue, in order, to a page.")
@click.pass_obj
def find_larger_command(cfg, limit, per_day, max_side, dry_run):
    """Search Google for larger copies of small images (public boards only)."""
    factory, root, hidden, mirrors = prepare_matching(cfg)
    pages = Path(expand("~/.local/share/pinarchive"))
    pages.mkdir(parents=True, exist_ok=True)
    with factory() as session:
        if dry_run:
            images = choose(session, root, Index(session, root, hidden), 100_000, max_side)
            write_queue(images, pages / "search-queue.html")
            return click.echo(f"{len(images)} images queued, see {pages / 'search-queue.html'}")
        key = os.environ.get("GOOGLE_VISION_API_KEY") or (cfg.get("google") or {}).get("api_key")
        if not key and per_day:
            return click.echo("no Google key yet, nothing searched")
        if not key:
            raise ConfigError("no Google key: set 'google: api_key' in the config")
        if per_day:
            limit = max(per_day - used_today(session), 0)
        searched = improved = 0
        for match, results in find_larger(session, mirrors, root, hidden, key, limit, max_side):
            searched += 1
            larger = [r for r in results if r["larger"]]
            if larger:
                improved += 1
                best = max(larger, key=lambda r: r["found"][0] * r["found"][1])
                size = "x".join(map(str, best["found"]))
                click.echo(f"{match.width}x{match.height} -> {size} {match.path}\n  {best['url']}")
        write_found(session, root, hidden, pages / "larger.html")
        click.echo(
            f"{searched} searched, {improved} with a larger copy; "
            f"{used_this_month(session)} of 1000 free searches used this month. Results: {pages / 'larger.html'}"
        )


@cli.command("build-html")
@click.pass_obj
def build_html(cfg):
    """Run pixBoards."""
    run_build(cfg)


@cli.command("sync-and-build")
@sync_options
@click.pass_obj
def sync_and_build(cfg, full, usernames):
    """Sync, then run pixBoards (also when part of the sync failed)."""
    ok = run_sync(cfg, full, usernames)
    run_build(cfg)
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    cli()
