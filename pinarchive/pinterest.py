import json

from gallery_dl import exception, extractor

from .gallerydl import FeedJob, configure

ROOT = "https://www.pinterest.com"
VIOLATION_FIELDS = ",".join(
    [f"reportsandviolationscentercontent.{f}" for f in ("items", "show_self_harm_resources")]
    + [
        f"enforcementinformation.{f}"
        for f in ("action_id", "object_information", "latest_status", "action_history")
        + ("policy_violation",)
    ]
    + [f"enforcementpolicyviolation.{f}" for f in ("name", "url")]
    + [
        f"enforcementobjectinformation.{f}"
        for f in ("id", "type_name", "name", "preview_url", "image_mask_status")
    ]
    + [f"enforcementlateststatus.{f}" for f in ("component", "timestamp", "explanation")]
    + [f"enforcementstatuscomponent.{f}" for f in ("name", "value", "type")]
    + [f"enforcementactionhistory.{f}" for f in ("status_name", "timestamp")]
    + ["richtext.text"]
)


class PinterestClient:
    """Pinterest access through gallery-dl's extractors."""

    def __init__(self, root, cookies_file=None):
        self.root = root
        self.cookies_file = cookies_file

    def _extractor(self, url):
        configure(self.root, self.cookies_file)
        return extractor.find(url)

    def list_boards(self, username):
        """Return Pinterest's board dicts: id, name, url ("/user/board/"), privacy, ..."""
        extr = self._extractor(f"{ROOT}/{username}/")
        extr.initialize()
        return [b for b in extr.api.boards(username) if b.get("id") and b.get("url")]

    def list_sections(self, board_id, board_url):
        extr = self._extractor(ROOT + board_url)
        extr.initialize()
        return list(extr.api.board_sections(board_id))

    def list_pins(self, board_id, board_url):
        """Yield the pin dicts of a board and its sections. Downloads nothing."""
        for pin, _ in self.list_pins_by_section(board_id, board_url):
            yield pin

    def list_pins_by_section(self, board_id, board_url):
        """Yield (pin dict, section dict or None)."""
        extr = self._extractor(ROOT + board_url)
        extr.initialize()
        for pin in extr.api.board_pins(board_id):
            yield pin, None
        for section in extr.api.board_sections(board_id):
            for pin in extr.api.board_section_pins(section["id"]):
                yield pin, section

    def pin_exists(self, pin_id):
        """Board listings leave out some pins, so ask for the pin itself."""
        extr = self._extractor(f"{ROOT}/pin/{pin_id}/")
        extr.initialize()
        try:
            return bool(extr.api.pin(pin_id))
        except exception.NotFoundError:
            return False

    def logged_in_as(self):
        extr = self._extractor(f"{ROOT}/pin/1/")
        extr.initialize()
        data = extr.api._call("UserSettings", {})["resource_response"]["data"]
        return (data or {}).get("username")

    def list_violations(self):
        """The saved pins on the "Reports and violations" page of whoever is logged in."""
        extr = self._extractor(f"{ROOT}/pin/1/")
        extr.initialize()
        items, bookmark = {}, None
        while True:
            data = {"fields": VIOLATION_FIELDS, "page_size": 100, "section_type": 3}  # 3: saved
            if bookmark:
                data["bookmark"] = bookmark
            answer = extr.api._call(
                "Api", {"url": "/v3/reports_and_violations_center/content/", "data": data}
            )
            page = (answer["resource_response"].get("data") or {}).get("items")
            if page is None:
                raise RuntimeError("Pinterest's list of violations has an unknown format")
            known = len(items)
            items.update((item["action_id"], item) for item in page)
            bookmark = answer["resource_response"].get("bookmark")
            if not bookmark or bookmark == "-end-" or len(items) == known:
                return list(items.values())

    def delete_pin(self, pin_id):
        """Delete a pin on Pinterest. This can't be undone. Raises if it is refused."""
        extr = self._extractor(f"{ROOT}/pin/{pin_id}/")
        extr.initialize()
        extr.sleep(2, "delete")
        response = extr.request(
            f"{ROOT}/resource/PinResource/delete/",
            method="POST",
            headers={
                **extr.api.headers,
                "X-CSRFToken": extr.api.cookies["csrftoken"],
                "Referer": f"{ROOT}/pin/{pin_id}/",
                "Origin": ROOT,
            },
            cookies=extr.api.cookies,
            data={
                "source_url": f"/pin/{pin_id}/",
                "data": json.dumps({"options": {"id": pin_id}, "context": {}}),
            },
            fatal=False,
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise RuntimeError(f"Pinterest refused: HTTP {response.status_code} {response.text[:200]}")

    def sync_feed(self, board_url, tracker, section_id=None):
        """Download a board's own pins, or those of one section. Returns 0 on success."""
        url = ROOT + board_url
        if section_id:
            url += "id:" + section_id
        return FeedJob(self._extractor(url), tracker).run()
