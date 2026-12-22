import os
import re
from pathlib import Path

import yaml


class ConfigError(Exception):
    pass


def expand(path) -> str:
    return os.path.expanduser(os.path.expandvars(str(path)))


def parse_cookies(value):
    """
    A cookies.txt path, or "firefox[:PROFILE][::CONTAINER]" to read them from Firefox.
    Returns gallery-dl's "cookies" option; only Pinterest's cookies are read.
    """
    if match := re.fullmatch(r"firefox(?::(?!:)(.+?))?(?:::(.+))?", str(value)):
        profile, container = match.groups()
        return ["firefox", profile and expand(profile), None, container, ".pinterest.com"]
    return expand(value)


def load_config(path: str):
    path = Path(expand(path))
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        raise ConfigError(
            f"{path} not found (copy configs/accounts.example.yml to create it)"
        ) from None

    for key in ("postgres", "storage", "accounts"):
        if not cfg.get(key):
            raise ConfigError(f"{path}: '{key}' is missing")

    if password := os.environ.get("PINARCHIVE_DB_PASSWORD"):
        cfg["postgres"]["password"] = password

    storage = cfg["storage"]
    storage["root"] = expand(storage["root"])
    storage["hidden"] = expand(storage.get("hidden") or "~/.pinterest_hidden")
    storage["deleted_links"] = expand(
        storage.get("deleted_links") or "~/.local/share/pinarchive/deleted-pins"
    )
    for key in ("hidden", "deleted_links"):
        if Path(storage[key]).is_relative_to(storage["root"]):
            raise ConfigError(f"storage: '{key}' must be outside 'root'")
    cfg.setdefault("sync", {}).setdefault("stop_after_known", 50)

    for account in cfg["accounts"]:
        if account.get("cookies"):
            account["cookies"] = parse_cookies(account["cookies"])

    return cfg
