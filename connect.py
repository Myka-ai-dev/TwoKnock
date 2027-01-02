"""Connects an AI from the launcher page, so nobody has to edit a file or start a second program.

It looks for Ollama, LM Studio and similar programs on this machine, or at one address at home. The chosen model has to
name the colour of two small drawn pictures, which proves that it can see. Then alerts.py runs describe.py by itself with
that model. On request it also adds the needed settings to Frigate.

Until Frigate has really received a first description, the alerts stay as they were: one loud one. What is kept (address,
model, key) is in ai.json in the state folder, readable only by this user. VISION_URL or ALERT_AI=1 in the settings
always win; then this page only says so. Python standard library only, but describe.py itself needs Pillow.
"""
import base64
import http.client
import importlib.util
import json
import os
import random
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

import common
import network

PLACES = (("Ollama", 11434), ("LM Studio", 1234), ("", 8080), ("", 8090))   # llama.cpp uses 8080 unless told otherwise
PROGRAM = Path(__file__).resolve().with_name("describe.py")
LOAD_LASTS, ANSWER_LASTS = 240, 60   # seconds for the first answer (a big model has to load first) and for the next one
SLOW = 15                            # seconds for one small picture; a real event has more and larger ones
TICK = 5                             # seconds between looks at describe.py
MOST = 2_000_000                     # bytes in one answer
COLOURS = {"red": (220, 30, 30), "green": (20, 160, 60), "blue": (30, 70, 220), "yellow": (250, 215, 30)}
QUESTION = "What colour is this picture? Answer with one word: red, green, blue or yellow."
# A model that thinks first has no words left for the description. Each program has its own way to switch that off.
NO_THINKING = ({}, {"reasoning_effort": "none"}, {"chat_template_kwargs": {"enable_thinking": False}})
NOT_FOR_THIS = re.compile("embed|rerank|whisper|(^|[/_-])bge-|tts", re.I)
PROMPT = "twoknock event {id}"


class Failed(Exception):
    """Holds a sentence for the page."""


class Refused(Failed):
    """The program would not answer a question with a picture."""


def picture(colour, side=224):
    """A plain square as a PNG."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + bytes(COLOURS[colour]) * side) * side
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
                            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")).decode()


class Server:
    """One program with models. Only at home: the pictures must not leave by mistake."""
    def __init__(self, address, key="", name=""):
        if not isinstance(address, str) or not isinstance(key, str) or len(address) > 300 or len(key) > 500:
            raise Failed("That is not a proper address.")
        address = address.strip().rstrip("/")
        address = address if "://" in address else "http://" + address
        address = address[:-3] if address.endswith("/v1") else address
        try:
            parts = urllib.parse.urlsplit(address)
            port = parts.port
        except ValueError:
            raise Failed("That is not a proper address.") from None
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None or parts.query \
                or parts.fragment or not re.fullmatch(r"[\x21-\x7e]+", address):
            raise Failed("That is not a proper address. It looks like http://192.168.1.20:11434")
        if key and not re.fullmatch(r"[\x21-\x7e]+", key):
            raise Failed("A key has only plain characters, without spaces.")
        self.address, self.key, self.name, self.parts = address, key, name, parts
        self.port = port or (443 if parts.scheme == "https" else 80)
        self.sock, self.stopped = None, False

    def ask(self, method, path, body=None, lasts=5):
        """Returns (status, what it said). A redirect is not followed."""
        tls = self.parts.scheme == "https"
        link = network.TlsAtHome(self.parts.hostname, self.port, timeout=min(lasts, 5), context=network.TLS) if tls \
            else network.PlainAtHome(self.parts.hostname, self.port, timeout=min(lasts, 5))
        try:
            end = time.monotonic() + lasts
            link.connect()
            self.sock = link.sock   # the answer keeps using it after the connection let go of it
            self.sock.deadline = end
            if self.stopped:
                raise Failed("Stopped.")
            headers = {"Accept": "application/json", "Connection": "close"}
            if self.key:
                headers["Authorization"] = "Bearer " + self.key
            if body is not None:
                body, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
            link.request(method, self.parts.path + path, body, headers)
            answer = link.getresponse()
            raw = answer.read(MOST + 1)
        except network.NotAtHome:
            raise Failed("That address is on the internet. Here you can only connect an AI at home.") from None
        except (socket.gaierror, UnicodeError):
            raise Failed("No computer answers to that name.") from None
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise Failed("Stopped." if self.stopped else "It took too long to answer." if isinstance(e, TimeoutError)
                         else "Nothing answers there. Is the program running, and may other computers use it?"
                         if isinstance(e, ConnectionRefusedError) else "The connection broke off.") from None
        finally:
            link.close()
        if self.stopped:
            raise Failed("Stopped.")
        try:
            return answer.status, json.loads(raw) if len(raw) <= MOST else None
        except (ValueError, RecursionError):
            return answer.status, None

    def stop(self):
        self.stopped = True
        try:
            if self.sock:
                self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass   # it had already ended

    def models(self, lasts=5):
        """[{id, sees, cloud}]. sees: True, False, or None when the program does not say."""
        status, said = self.ask("GET", "/v1/models", lasts=lasts)
        if status in (401, 403):
            raise Failed("It wants a key, or the key is not right.")
        rows = said.get("data") if isinstance(said, dict) else None
        if status != 200 or not isinstance(rows, list):
            raise Failed("Something answers there, but it is not an AI that TwoKnock can use. Check the address.")
        rows = [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str) and 0 < len(r["id"]) <= 300
                and r["id"].isprintable() and not NOT_FOR_THIS.search(r["id"])][:100]
        if not self.name:
            self.name = "llama.cpp" if any(r.get("owned_by") == "llamacpp" for r in rows) else "Custom Server"
        sees = self.seeing([r["id"] for r in rows])
        return [{"id": r["id"], "sees": sees.get(r["id"]), "cloud": is_cloud(r["id"])} for r in rows]

    def seeing(self, names):
        """Which models can see, as LM Studio and Ollama tell it. Asking this loads nothing."""
        known, end = {}, time.monotonic() + 6
        try:
            _, said = self.ask("GET", "/api/v0/models", lasts=3)
            for row in said["data"]:
                if row.get("type") in ("vlm", "llm"):
                    known[row["id"]] = row["type"] == "vlm"
        except (Failed, TypeError, KeyError, AttributeError):
            pass
        for name in [] if known else names:
            if time.monotonic() > end:
                break
            try:
                status, said = self.ask("POST", "/api/show", {"model": name}, lasts=3)
                if status != 200 or not isinstance(said.get("capabilities"), list):
                    break   # not Ollama, or an old one
                known[name] = "vision" in said["capabilities"]
            except (Failed, AttributeError):
                break
        return known

    def colour(self, model, colour, extra, lasts):
        """What the model says about one picture, asked the way describe.py asks."""
        status, said = self.ask("POST", "/v1/chat/completions", {
            "max_tokens": 72, "temperature": 0.1, **extra, "model": model, "stream": False,
            "messages": [{"role": "user", "content": [{"type": "text", "text": QUESTION}, {
                "type": "image_url", "image_url": {"url": "data:image/png;base64," + picture(colour)}}]}]}, lasts)
        if status in (401, 403):
            raise Failed("It wants a key, or the key is not right.")
        if status != 200:
            blind = status in (400, 415, 422) or re.search("image|vision|multimodal|mmproj", json.dumps(said or ""), re.I)
            raise Refused("This model can’t look at pictures. Pick one that can: they often have “vision” or “VL” in the name."
                          if blind else "The program could not run this model. It may be too big for that computer. Try a smaller one.")
        try:
            text = said["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise Failed("Its answer made no sense.") from None
        return text if isinstance(text, str) else ""


def is_cloud(model):
    return bool(re.search("[:-]cloud$", model.lower()))


def look_test(server, model, own):
    """Two pictures, two colours. Returns (extra fields that are needed, seconds for the second picture)."""
    first, second = random.sample(sorted(COLOURS), 2)
    right = lambda text, colour: {w for w in re.findall("[a-z]+", text.lower()) if w in COLOURS} == {colour}
    lasts = LOAD_LASTS
    for extra in ({},) if own else NO_THINKING:   # with VISION_EXTRA_BODY set, its owner has already decided
        try:
            text = server.colour(model, first, {**own, **extra}, lasts)
        except Refused:
            if extra:
                continue   # it does not know this field
            raise
        lasts = ANSWER_LASTS
        if not text.strip():
            continue   # it was still thinking
        start = time.monotonic()
        if right(text, first) and right(server.colour(model, second, {**own, **extra}, lasts), second):
            return extra, time.monotonic() - start
        raise Failed("This model answers, but it did not see what was in two simple test pictures. Pick another one.")
    raise Failed("This model thinks too long before it answers. Pick one without “thinking”.")


class Setup:
    """What the page sees, and describe.py as a helper of alerts.py."""
    def __init__(self, alerts):
        self.alerts, self.file = alerts, Path(alerts.STATE_DIR) / "ai.json"
        self.fixed = bool(alerts.AI or common.text("VISION_URL") or not alerts.DESCRIBE_URL)   # the settings decide
        self.lock, self.wake = threading.Lock(), threading.Event()
        self.kept, self.child, self.born, self.trying, self.last, self.restarted, self.tries = None, None, 0, None, None, 0, 0
        self.ready, self.failures, self.silent = threading.Event(), 0, 0   # of describe.py
        self.frigate_busy, self.up, self.closing = threading.Lock(), False, False

    # --- what is kept ---

    def start(self):
        if self.fixed:
            return
        self.alerts.MANAGED = True
        try:
            self.kept = self.checked(json.loads(self.file.read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, Failed):
            self.alerts.log("the AI from the launcher page can't be read; connect it again there")
        self.sound()
        threading.Thread(target=self.watch, daemon=True).start()

    def sound(self):
        """Tells alerts.py whether it can count on the AI."""
        works = bool(self.kept and self.kept["works"])
        with self.alerts.SOUND:
            self.alerts.AI, self.alerts.AI_DOWN = works and self.up, works and not self.up

    @staticmethod
    def checked(d):
        if not isinstance(d, dict) or not isinstance(d.get("model"), str) or not d["model"] or not isinstance(d.get("extra"), dict):
            raise ValueError("ai.json")
        server = Server(d.get("address"), d.get("key"))
        return {"address": server.address, "key": server.key, "model": d["model"], "extra": d["extra"], "works": d.get("works") is True}

    def keep(self, values):
        """Raises OSError when it can't be saved: then nothing changes."""
        if values is None:
            self.file.unlink(missing_ok=True)
        else:
            tmp = self.file.with_suffix(".tmp")
            tmp.unlink(missing_ok=True)
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                json.dump(values, f)
            os.replace(tmp, self.file)
        self.kept = values

    # --- describe.py ---

    def environment(self):
        k = self.kept
        private = ("PUSHOVER_", "ALERT_PAGE_KEY", "VISION_", "CREDENTIALS_DIRECTORY")   # not for describe.py
        env = {n: v for n, v in os.environ.items() if not n.startswith(private) or n == "VISION_TIMEOUT_SECONDS"}
        return {**env, "VISION_URL": k["address"] + "/v1", "VISION_MODEL": k["model"], "VISION_KEY": k["key"],
                "VISION_EXTRA_BODY": json.dumps({**common.json_object("VISION_EXTRA_BODY"), **k["extra"]}), "TWOKNOCK_HELPER": "1"}

    def watch(self):
        """Keeps describe.py running, and lets the AI alerts begin once Frigate really got a description."""
        while not self.closing:
            try:
                self.tick()
            except Exception as e:
                self.alerts.log(f"the AI helper had a problem ({type(e).__name__})")
            self.wake.wait(TICK)
            self.wake.clear()

    def tick(self):
        if self.kept and self.trouble():
            self.failures = 2
            return
        with self.lock:
            if self.kept and not self.running() and time.monotonic() - self.born > 2 * TICK:
                self.born = time.monotonic()
                if self.child:   # it ended by itself
                    self.failures = 0 if self.ready.is_set() else self.failures + 1
                self.ready = threading.Event()
                self.child = subprocess.Popen([sys.executable, "-B", str(PROGRAM)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=self.environment())
                threading.Thread(target=self.relay, args=(self.child, self.ready), daemon=True).start()
            child, kept = self.child, self.kept
        counts = self.health() if kept and self.running() and self.ready.is_set() else None   # not before it has the port: the request holds a key
        with self.lock:
            if kept is not self.kept or child is not self.child:
                return   # changed in the meantime; the next look counts
            self.up = counts is not None
            self.silent = 0 if self.up or not self.ready.is_set() else self.silent + 1
            if self.silent > 5:   # it runs, but never answers
                self.failures = 2
            if self.up and not kept["works"] and counts.get("delivered"):
                self.keep({**kept, "works": True})
                self.alerts.log("Frigate got its first AI description: from now on the description is the loud alert")
            self.sound()

    @staticmethod
    def relay(child, ready):
        """Passes on what describe.py logs, and notices that it is ready."""
        with child.stdout:
            for line in child.stdout:
                if line.startswith(b'{"ready": true'):
                    ready.set()
                print(line.decode("utf-8", "replace"), end="", flush=True)

    def running(self):
        return self.child is not None and self.child.poll() is None

    def health(self):
        try:
            with network.OPENER.open(self.helper("/health"), timeout=3) as r:
                return json.loads(r.read(10000))["counts"]
        except Exception:
            return None

    def helper(self, path):
        key = self.alerts.DESCRIBE_KEY
        return urllib.request.Request(self.alerts.DESCRIBE_URL + path, headers={"Authorization": "Bearer " + key} if key else {})

    def end_child(self):
        child, self.child, self.born, self.up = self.child, None, -1000, False
        self.failures = self.silent = 0
        self.sound()
        if child:
            child.stdin.close()
            child.terminate()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()

    def close(self):
        self.closing = True
        self.wake.set()
        with self.lock:
            self.end_child()

    # --- what the page asks ---

    def find(self):
        """The programs that answer on this machine. All places are asked at once."""
        found = [None] * len(PLACES)

        def knock(at, name, port):
            try:
                found[at] = self.look(f"http://127.0.0.1:{port}", "", name)
            except Failed:
                pass
        every = [threading.Thread(target=knock, args=(at, *place), daemon=True) for at, place in enumerate(PLACES)]
        for one in every:
            one.start()
        end = time.monotonic() + 10
        for one in every:
            one.join(max(0, end - time.monotonic()))
        return [one for one in found if one]

    def trouble(self):
        """What in the settings would keep describe.py from working, or its key from going to the right place."""
        if self.alerts.DESCRIBE_TROUBLE:
            return self.alerts.DESCRIBE_TROUBLE.removeprefix("settings: ")
        host, there = common.text("DESCRIBE_HOST", "127.0.0.1"), urllib.parse.urlsplit(self.alerts.DESCRIBE_URL)
        same = host == there.hostname or common.is_loopback(there.hostname) and (common.is_loopback(host) or host in ("0.0.0.0", "::"))
        if not same or there.port != common.number("DESCRIBE_PORT", 11436, 1, 65535):
            return "ALERT_DESCRIBE_URL has to lead to DESCRIBE_HOST and DESCRIBE_PORT"
        if not common.is_loopback(host) and not self.alerts.DESCRIBE_KEY:
            return "DESCRIBE_HOST is open to other machines, so DESCRIBE_KEY is needed"
        return "DESCRIBE_KEY must be at least 24 characters" if 0 < len(self.alerts.DESCRIBE_KEY) < 24 else ""

    def mine(self):
        if self.fixed:
            raise Failed("The AI is set in the settings file. Change it there.")

    @staticmethod
    def look(address, key, name=""):
        server = Server(address, key, name)
        models = server.models()
        return {"name": server.name, "address": server.address, "models": models}

    def connect(self, address, key, model):
        """Starts a try in the background; shown() tells how it goes. Returns its number."""
        self.mine()
        if self.trouble():
            raise Failed("There is a problem in the settings file: " + self.trouble() + ".")
        if not importlib.util.find_spec("PIL"):
            raise Failed("The AI part needs the add-on Pillow on the computer TwoKnock runs on. "
                         "The README says how to add it. Restart TwoKnock after that.")
        if not isinstance(model, str) or not 0 < len(model) <= 300 or not model.isprintable():
            raise Failed("Pick a model.")
        server = Server(address, key)
        with self.lock:
            if self.trying:
                raise Failed("Another model is being tried right now.")
            self.tries += 1
            self.trying, self.last = (server, model, str(self.tries)), None
            threading.Thread(target=self.test, args=self.trying, daemon=True).start()
            return str(self.tries)

    def test(self, server, model, number):
        last = {"fine": False, "words": "That didn’t work."}
        try:
            extra, seconds = look_test(server, model, common.json_object("VISION_EXTRA_BODY"))
            with self.lock:
                if server.stopped:
                    return
                self.keep({"address": server.address, "key": server.key, "model": model, "extra": extra,
                           "works": bool(self.kept and self.kept["works"])})
                self.end_child()
                self.last, self.trying = {"fine": True, "slow": seconds > SLOW, "id": number}, None
            self.wake.set()
        except Failed as e:
            last = {"fine": False, "words": str(e)}
        except OSError as e:
            self.alerts.log(f"the AI from the launcher page could not be saved ({type(e).__name__})")
            last = {"fine": False, "words": "That could not be saved."}
        finally:
            with self.lock:
                if self.trying and self.trying[2] == number:
                    self.last, self.trying = None if server.stopped else {**last, "id": number}, None

    def cancel(self, number):
        """Only that try. When it was just saved, this comes too late, and shown() says so."""
        self.mine()
        with self.lock:
            if self.trying and self.trying[2] == number:
                self.trying[0].stop()
                self.trying = None

    def forget(self):
        self.mine()
        with self.lock:
            if self.trying:
                self.trying[0].stop()
            self.trying = self.last = None
            self.keep(None)
            self.end_child()

    def shown(self, config):
        """config: Frigate's settings, or None when it does not answer."""
        kept, trying = self.kept, self.trying
        d = {"by": "file" if self.fixed else "page" if kept else "none"}
        if kept and not self.fixed:
            d.update(model=kept["model"], cloud=is_cloud(kept["model"]), up=self.up, works=self.up and kept["works"], broken=self.failures > 1, frigate=self.frigate(config))
        if trying:
            d.update(trying=trying[1], id=trying[2])
        elif self.last:
            d["last"] = self.last
        return d

    # --- Frigate ---

    def frigate(self, config):
        """ready: it asks describe.py. empty: the settings can be added. saved: they are in its file, but it has to restart.
        other: it already has AI settings of its own."""
        since = time.monotonic() - self.restarted if self.restarted else 1000
        if not isinstance(config, dict):
            return "restarting" if since < 180 else "down"
        mine = lambda g: isinstance(g, dict) and g.get("enabled") and g.get("prompt") == PROMPT and "person" in (g.get("objects") or [])
        if any(isinstance(g, dict) and "descriptions" in (g.get("roles") or []) and self.leads_here(str(g.get("base_url")))
               for g in (config.get("genai") or {}).values()) \
                and any(mine((c.get("objects") or {}).get("genai")) for c in config.get("cameras", {}).values()):
            return "ready"
        if since < 60:
            return "restarting"   # it still answers with its old settings
        written = self.written()
        if written is None:
            return "down"
        if self.has_ours(written):
            return "saved"
        active = any(((c.get("objects") or {}).get("genai") or {}).get("enabled") for c in (config, *config.get("cameras", {}).values()))
        if config.get("genai") or active or re.search(r"^[^#\n]*\bgenai\b", written, re.M):   # also when it is switched off
            return "other"
        return "byhand" if self.alerts.DESCRIBE_KEY else "empty"

    def leads_here(self, address):
        if self.alerts.DESCRIBE_KEY:   # set up by hand, so Frigate may know this machine by another name
            return bool(re.fullmatch(rf"https?://[^/]+:{urllib.parse.urlsplit(self.alerts.DESCRIBE_URL).port}/v1/?", address))
        return address.rstrip("/") == self.alerts.DESCRIBE_URL + "/v1"

    def has_ours(self, written):
        """Are the settings from set_frigate in this file, and switched on?"""
        def part(lines, name):
            """The lines under "name:", without the indent of the first."""
            for at, line in enumerate(lines):
                if line.rstrip() == name + ":":
                    under = []
                    for one in lines[at + 1:]:
                        if one[0] not in " -":
                            break
                        under.append(one)
                    indent = len(under[0]) - len(under[0].lstrip()) if under else 0
                    return [one[indent:] for one in under]
            return []
        lines = [line.partition(" #")[0].rstrip() for line in written.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        said = lambda under, name, value: any(re.fullmatch(rf"""{name}: *["']?{re.escape(value)}["']?""", line) for line in under)
        writer, asks = part(part(lines, "genai"), "twoknock"), part(part(lines, "objects"), "genai")
        return said(writer, "base_url", self.alerts.DESCRIBE_URL + "/v1") and "- descriptions" in [line.strip() for line in part(writer, "roles")] \
            and said(asks, "enabled", "true") and said(asks, "prompt", PROMPT) and "- person" in [line.strip() for line in part(asks, "objects")]

    def written(self):
        """Frigate's settings file as it is saved now; None when it can't be read."""
        try:
            text = self.alerts.get("/api/config/raw", timeout=5)
            return text if isinstance(text, str) and text.strip() else None
        except Exception:
            return None

    def tell_frigate(self, method, path, body, lasts=20):
        """True or False as Frigate says, "odd" when it had a fault of its own, None when no proper answer came. The same calls that its own pages make."""
        request = urllib.request.Request(self.alerts.FRIGATE + path, json.dumps(body).encode(), {
            "Content-Type": "application/json", "X-CSRF-TOKEN": "1"}, method=method)
        try:
            with network.OPENER.open(request, timeout=lasts) as r:
                said = json.loads(r.read(MOST))
            return isinstance(said, dict) and said.get("success") is True
        except urllib.error.HTTPError as e:
            e.close()
            return False if e.code < 500 else "odd"
        except (OSError, ValueError, http.client.HTTPException):
            return None

    def set_frigate(self):
        """Adds the settings of examples/frigate.yml to Frigate and restarts it. Never touches AI settings that are already there."""
        self.mine()
        if not self.frigate_busy.acquire(blocking=False):
            raise Failed("That is already going on.")
        try:
            if not self.up:
                raise Failed("The AI part isn’t running yet. Try again in a moment.")
            base = self.alerts.DESCRIBE_URL + "/v1"
            if True is not self.tell_frigate("POST", "/api/genai/probe", {"provider": "openai", "base_url": base, "api_key": "none"}):
                raise Failed("Frigate can’t reach TwoKnock. That happens when Frigate runs in Docker with a network of its own. "
                             "See “Frigate in Docker” in the README. Nothing was changed.")
            try:
                state = self.frigate(self.alerts.get("/api/config", timeout=5))
            except Exception:
                state = "down"
            if state not in ("empty", "saved"):
                raise Failed("Frigate isn’t answering. Try again." if state == "down" else "Frigate’s settings have changed. Nothing was done.")
            if state == "empty":
                said = self.tell_frigate("PUT", "/api/config/set", {"requires_restart": 1, "config_data": {
                    "genai": {"twoknock": {"provider": "openai", "base_url": base, "api_key": "none", "model": "twoknock", "roles": ["descriptions"]}},
                    "objects": {"genai": {"enabled": True, "objects": ["person"], "prompt": PROMPT,
                                          "send_triggers": {"tracked_object_end": False, "after_significant_updates": 4}}}}})
                if said is False:
                    raise Failed("Frigate did not accept the settings. Nothing was changed.")
                if not self.has_ours(self.written() or ""):   # look what really happened
                    raise Failed("It isn’t clear whether Frigate has saved the settings. Look again in a minute.")
            self.alerts.log("the AI settings are in Frigate; asking it to restart")
            if self.tell_frigate("POST", "/api/restart", {}) in (False, "odd"):
                raise Failed("The settings are in Frigate now. Restart Frigate yourself to start using them.")
            self.restarted = time.monotonic()   # no answer at all is normal too: it may already be stopping
        finally:
            self.frigate_busy.release()
