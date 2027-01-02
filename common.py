"""Settings and small checks shared by alerts.py and describe.py. Python standard library only."""
import ipaddress
import json
import os
import re
import urllib.parse


def fail(message):
    raise SystemExit("settings: " + message)


def text(name, default=""):
    return os.environ.get(name, default).strip()


def switch(name, default="0"):
    value = text(name, default)
    if value not in ("0", "1"):
        fail(f"{name} must be 0 or 1")
    return value == "1"


def number(name, default, low, high, kind=int):
    try:
        value = kind(text(name, str(default)))
    except ValueError:
        fail(f"{name} must be a number")
    if not low <= value <= high:
        fail(f"{name} must be between {low} and {high}")
    return value


def names(name, default=""):
    return {part.strip() for part in text(name, default).split(",") if part.strip()}


def pairs(name):
    """'driveway:one,porch:two' as a dict."""
    result = {}
    for part in names(name):
        key, colon, value = part.partition(":")
        if not (colon and key.strip() and value.strip()):
            fail(f"{name} must look like camera:value,camera:value")
        result[key.strip()] = value.strip()
    return result


def secret(name):
    """A secret from the variable NAME, or from the file named by NAME_FILE. Never printed."""
    value, path = text(name), text(name + "_FILE")
    if value and path:
        fail(f"set either {name} or {name}_FILE, not both")
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                value = f.read().strip()
        except (OSError, UnicodeDecodeError) as e:
            fail(f"{name}_FILE can't be read ({type(e).__name__})")
        if not value:
            fail(f"{name}_FILE is empty")
    if value and not re.fullmatch(r"[\x21-\x7e]+", value):
        fail(f"{name} may only hold plain characters without spaces")
    return value


def address(name, default=""):
    """A checked http(s) address without a trailing slash; '' when it is not set."""
    value = text(name, default).rstrip("/")
    if not value:
        return ""
    try:
        parsed = urllib.parse.urlsplit(value)
        parsed.port  # raises when it is not a number
    except ValueError:
        fail(f"{name} is not a proper address")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        fail(f"{name} must start with http:// or https://")
    if parsed.username is not None or parsed.query or parsed.fragment:
        fail(f"{name} can't hold a user name, password, ? or #")
    return value


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def json_object(name):
    try:
        value = json.loads(text(name) or "{}")
    except ValueError:
        value = None
    if not isinstance(value, dict):
        fail(f"{name} must be a JSON object")
    return value


KINDS = ("first", "ai", "offline", "online")
LEVELS = ("loud", "silent", "off")
WAIT_RANGE = (10, 1200)
HOURS = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]-([01][0-9]|2[0-3]):[0-5][0-9]")


def read_choices(d):
    """A checked copy of the choices made on the settings page. Only what was really chosen is in it; anything odd is left
    out, so that the normal setting counts. "*" in levels stands for every camera without a choice of its own."""
    d, clean = d if isinstance(d, dict) else {}, {"levels": {}}
    wait, quiet, levels = d.get("wait"), d.get("quiet"), d.get("levels")
    if d.get("pair") is True:   # made while an AI from the page was connected; see for_pair
        clean["pair"] = True
    if isinstance(wait, int) and not isinstance(wait, bool) and WAIT_RANGE[0] <= wait <= WAIT_RANGE[1]:
        clean["wait"] = wait
    if isinstance(quiet, str) and (not quiet or HOURS.fullmatch(quiet) and quiet[:5] != quiet[6:]):   # "": no quiet hours
        clean["quiet"] = quiet
    for cam, row in (levels if isinstance(levels, dict) else {}).items():
        row = {k: v for k, v in (row if isinstance(row, dict) else {}).items() if k in KINDS and v in LEVELS}
        if isinstance(cam, str) and row:
            clean["levels"][cam] = row
    return clean


def for_pair(levels):
    """Choices made for one alert, read for a first notice plus an AI text: together they are as loud as the one was."""
    new = {cam: {k: v for k, v in row.items() if k not in ("first", "ai")} for cam, row in levels.items()}
    for cam, row in levels.items():
        if "first" in row:
            new[cam].update({"first": "silent" if row["first"] == "loud" else row["first"], "ai": row["first"]})
    return {cam: row for cam, row in new.items() if row}


def for_one(levels):
    """The other way round, when there is no AI: the one alert is as loud as the louder of the two."""
    new = {cam: {k: v for k, v in row.items() if k != "ai"} for cam, row in levels.items()}
    everyone = {"first": "silent", "ai": "loud", **levels.get("*", {})}
    for cam, row in levels.items():
        if "first" in row or "ai" in row:
            both = {**everyone, **row}
            new[cam]["first"] = min(both["first"], both["ai"], key=LEVELS.index)
    return new


def read_control(d):
    """Checks a whole answer of the pause/mute/privacy feed before any of it is used. Raises when it is not a proper one."""
    until, muted, privacy = d.get("paused_until"), d.get("muted"), d.get("privacy")
    if isinstance(until, bool) or not isinstance(until, (int, float, type(None))):
        raise ValueError("paused_until")
    if not all(isinstance(v, list) and all(isinstance(c, str) for c in v) for v in (muted, privacy)):
        raise ValueError("camera list")
    return until or 0, set(muted), set(privacy)
