"""The TwoKnock launcher: a small web page that decides which alerts are loud, silent or off.

It runs inside alerts.py when ALERT_PAGE=1. Python standard library only. It can change these choices and nothing else:
it shows no pictures, no keys and no alert texts. Without a key it only answers on and to this machine.
"""
import base64
import hmac
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import common

PAGE = Path(__file__).resolve().with_name("launcher.html")
LIMIT = 1024   # bytes in one change
SAVING = threading.Lock()


def changed(choices, change, cameras):
    """The choices after one change from the page. Raises ValueError when the change is not a proper one."""
    if not isinstance(change, dict):
        raise ValueError("change")
    new = {k: v for k, v in choices.items() if k != "levels"}
    levels = {cam: dict(row) for cam, row in choices["levels"].items()}
    if set(change) == {"camera", "kind", "level"}:
        cam, kind, level = change["camera"], change["kind"], change["level"]
        if kind not in common.KINDS or level not in common.LEVELS or not isinstance(cam, str) or cam != "*" and cam not in cameras:
            raise ValueError("level")
        if cam == "*":
            for row in levels.values():
                row.pop(kind, None)
        levels.setdefault(cam, {})[kind] = level
    elif set(change) in ({"wait"}, {"quiet"}):
        new.update(change)
    else:
        raise ValueError("change")
    new["levels"] = {cam: row for cam, row in levels.items() if row}
    if common.read_choices(new) != new:
        raise ValueError("value")
    return new


def start(alerts):
    """alerts: the running alerts.py. A problem here never stops the alerts."""
    try:
        server = ThreadingHTTPServer((alerts.PAGE_HOST, alerts.PAGE_PORT), handler(alerts))
    except OSError as e:
        alerts.log(f"the launcher page can't start ({type(e).__name__}); alerts go on without it")
        return None
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    alerts.log(f"launcher page on {alerts.PAGE_HOST}:{server.server_port}")
    return server


def handler(alerts):
    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version, timeout = "TwoKnock", "", 10

        def log_message(self, *_):
            pass

        def answer(self, code, body, kind="application/json", **headers):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            for name, value in {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                                "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src "
                                "'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
                                **headers}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def refused(self):
            """True when this caller may not go on; the answer is already sent."""
            self.close_connection = True
            if alerts.PAGE_KEY:
                scheme, _, given = self.headers.get("Authorization", "").partition(" ")
                try:
                    given = base64.b64decode(given, validate=True).partition(b":")[2] if scheme.lower() == "basic" else b""
                except ValueError:
                    given = b""
                if not hmac.compare_digest(given, alerts.PAGE_KEY.encode()):
                    self.answer(401, {"error": "key needed"}, **{"WWW-Authenticate": 'Basic realm="TwoKnock", charset="UTF-8"'})
                    return True
            else:   # another website could point its own name at this machine; only this machine's own names are served
                try:
                    host = urllib.parse.urlsplit("//" + self.headers.get("Host", "")).hostname or ""
                except ValueError:
                    host = ""
                if not common.is_loopback(host):
                    self.answer(403, {"error": "open this page on the machine itself, or set ALERT_PAGE_KEY"})
                    return True
            return False

        def cameras(self):
            """Every camera in Frigate; None when it does not answer."""
            try:
                return sorted(alerts.get("/api/config", timeout=3)["cameras"])
            except Exception:
                return None

        def shown(self):
            known, chosen = self.cameras(), alerts.CHOICES["now"]
            names = known if known is not None else sorted(c for c in chosen["levels"] if c != "*")
            quiet = chosen.get("quiet", alerts.common.text("ALERT_QUIET_HOURS"))
            return {"ai": alerts.AI, "frigate": known is not None, "wait": alerts.ai_wait(), "quiet": quiet.replace(" ", ""),
                    "cameras": [{"id": c, "name": alerts.pretty(c), "muted": c in alerts.MUTED,
                                 "levels": {k: alerts.level(c, k) for k in common.KINDS}} for c in names]}

        def do_GET(self):
            if self.refused():
                return
            path = urllib.parse.urlsplit(self.path).path
            if path == "/":
                self.answer(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif path == "/choices":
                self.answer(200, self.shown())
            else:
                self.answer(404, {"error": "not found"})

        def do_POST(self):
            if self.refused():
                return
            origin = urllib.parse.urlsplit(self.headers.get("Origin", ""))
            if origin.scheme not in ("http", "https") or origin.netloc != self.headers.get("Host") \
                    or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
                return self.answer(403, {"error": "changes only come from the page itself"})
            length = self.headers.get("Content-Length", "")
            if self.path != "/choices" or self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json" \
                    or not length.isdigit() or not 0 < int(length) <= LIMIT:
                return self.answer(400, {"error": "not a proper change"})
            try:
                change = json.loads(self.rfile.read(int(length)))
                cameras = self.cameras() if isinstance(change, dict) and change.get("camera", "*") != "*" else []
                if cameras is None:
                    return self.answer(503, {"error": "Frigate is not answering. Try again."})
                with SAVING:
                    alerts.save_choices(changed(alerts.CHOICES["now"], change, cameras))
            except (ValueError, TypeError, RecursionError):
                return self.answer(400, {"error": "not a proper change"})
            except OSError as e:
                alerts.log(f"a choice from the launcher page could not be saved ({type(e).__name__})")
                return self.answer(500, {"error": "That could not be saved. Nothing changed."})
            self.answer(200, self.shown())
    return Handler
