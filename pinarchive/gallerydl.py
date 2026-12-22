"""Runs gallery-dl in-process, so one pass over a board both indexes and downloads it."""

import json
from pathlib import Path

from gallery_dl import config, cookies, exception
from gallery_dl.job import DownloadJob

# Firefox stores no name for its own containers until they are edited
CONTAINERS = {"personal": 1, "work": 2, "banking": 3, "shopping": 4}
find_cookies = cookies._firefox_cookies_database


def find_container(browser_name, profile=None, container=None):
    """gallery-dl's lookup, which also knows Firefox's own containers by name."""
    try:
        return find_cookies(browser_name, profile, container)
    except ValueError:
        number = CONTAINERS.get(container.lower())
        path, _ = find_cookies(browser_name, profile)
        known = json.loads(Path(path).with_name("containers.json").read_text("utf-8"))
        for one in known["identities"]:
            if one["userContextId"] == number and not one.get("name"):
                return path, number
        raise


cookies._firefox_cookies_database = find_container


def configure(root, cookies_file=None):
    """Set gallery-dl's (global) options. The user's own gallery-dl config is not loaded."""
    options = {
        "base-directory": str(root),
        "cookies": cookies_file,
        # sync.py goes through the sections itself, so that a board's own feed can
        # stop early without skipping them
        "sections": False,
    }
    for key, value in options.items():
        config.set(("extractor", "pinterest"), key, value)

    # gallery-dl's default folders, minus the leading "pinterest"
    board = ["{board[owner][username]}", "{board[name]}"]
    config.set(("extractor", "pinterest", "board"), "directory", board)
    config.set(
        ("extractor", "pinterest", "section"), "directory", [*board, "{section[title]}"]
    )


class FeedJob(DownloadJob):
    """
    Download one board or section feed and report to a tracker:

    tracker.download                     False: only index the pins
    tracker.track(pins)                  wraps the pin iterator, may end it early
    tracker.file_saved(url, path, new)   new is False if the file was already there
    tracker.file_failed(url)
    tracker.find(path)                   where the file really is (it may be hidden), or None

    run() returns non-zero only if the feed itself could not be read to the end.
    """

    def __init__(self, extr, tracker):
        super().__init__(extr)
        self.tracker = tracker
        self.error = None
        self._skipped = False

        pins = extr.pins
        extr.pins = lambda: self._track(pins())

    def _track(self, pins):
        try:
            yield from self.tracker.track(pins)
        except exception.GalleryDLException:
            raise
        except Exception as exc:
            self._stop(exc)

    def _stop(self, exc):
        # Job.run() would log our own errors as gallery-dl bugs and swallow them
        self.error = exc
        raise exception.StopExtraction() from exc

    def run(self):
        status = super().run()
        if self.error is not None:
            raise self.error
        return status

    def initialize(self, kwdict=None):
        super().initialize(kwdict)
        if self.pathfmt is not None:
            exists = self.pathfmt.exists
            self.pathfmt.exists = lambda: (
                exists() or self.tracker.find(Path(self.pathfmt.path)) is not None
            )

    def handle_skip(self):
        self._skipped = True
        super().handle_skip()

    def handle_url(self, url, kwdict):
        if not self.tracker.download:
            return
        try:
            for candidate in self._candidates(url, kwdict):
                if path := self._download(candidate, kwdict):
                    self.tracker.file_saved(candidate, path, new=not self._skipped)
                    return
            self.tracker.file_failed(url)
        except exception.GalleryDLException:
            raise
        except Exception as exc:
            self._stop(exc)

    @staticmethod
    def _candidates(url, kwdict):
        yield url
        # gallery-dl derives the url of a carousel's originals from a thumbnail, which is
        # always a .jpg. A _fallback would save the .png under a name that the next sync
        # doesn't look for, so change the extension as well.
        if kwdict.get("carousel_data") and url.endswith(".jpg"):
            for kwdict["extension"] in ("png", "webp"):
                yield url[:-3] + kwdict["extension"]

    def _download(self, url, kwdict):
        """Return the file's path, or None if it could not be downloaded."""
        self._skipped = False
        status, self.status = self.status, 0
        try:
            super().handle_url(url, kwdict)
        finally:
            failed, self.status = self.status, status
        path = Path(self.pathfmt.path)
        return path if not failed and self.tracker.find(path) else None
