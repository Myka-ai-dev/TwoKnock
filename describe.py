#!/usr/bin/env python3
"""TwoKnock: optional AI descriptions for Frigate, from any OpenAI-compatible vision server.

Frigate calls this service as if it were its own AI provider ("openai" with a base_url). Frigate's request only says
that an event started, so the service takes a few sharp pictures from the camera's full-size stream over the next
seconds and cuts each one to where Frigate saw the person at that moment. Then it asks the vision model for one short
sentence. Anything uncertain (no single matching event, a camera that is off, picture errors, a very short event)
falls back to the small pictures Frigate sent along.

When the person is small in the picture, the model is first asked "is there really a person?" about an enlarged
picture, because a detector sometimes marks a tree, a bin or a light. Only if it says no to two different pictures does
the text say that nobody is clearly visible. The alert itself never depends on the text.

Frigate forgets a description that arrives while the person is still moving, so this service keeps its own answers for a
while and alerts.py can ask for them.

All settings come from environment variables; see README.md. Keys, pictures and descriptions are never logged.
"""
import base64
import hashlib
import hmac
import http.client
import io
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

import common

FRIGATE = common.address("FRIGATE_URL", "http://127.0.0.1:5000")
GO2RTC = common.address("GO2RTC_URL", "http://127.0.0.1:1984")
STREAMS = common.pairs("GO2RTC_STREAMS")             # only for cameras whose stream has another name
CONTROL_URL = common.address("ALERT_CONTROL_URL")    # the same optional feed that alerts.py reads
VISION_URL = common.address("VISION_URL")            # up to and including /v1
VISION_MODEL = common.text("VISION_MODEL")
VISION_KEY = common.secret("VISION_KEY")
VISION_TIMEOUT = common.number("VISION_TIMEOUT_SECONDS", 35, 5, 110)   # for one question
VISION_EXTRA = common.json_object("VISION_EXTRA_BODY")
PICTURES = common.number("PICTURE_COUNT", 3, 0, 6)   # 0: only the pictures Frigate sends
PERSON_CHECK = common.switch("PERSON_CHECK", "1")
HOST = common.text("DESCRIBE_HOST", "127.0.0.1")
PORT = common.number("DESCRIBE_PORT", 11436, 1, 65535)
LISTEN_KEY = common.secret("DESCRIBE_KEY")

# Per camera: the height in the picture (0 is the top, 1 the bottom) where a far-away person's feet would vanish.
HORIZON = {}
for _camera, _value in common.pairs("CAMERA_HORIZONS").items():
    try:
        HORIZON[_camera] = float(_value)
    except ValueError:
        HORIZON[_camera] = -1
    if not 0 <= HORIZON[_camera] < 1:
        common.fail("CAMERA_HORIZONS must look like driveway:0.12,porch:0.3 (from 0 up to 1)")

MAX_PIXELS = 16_000_000
BUSY = threading.BoundedSemaphore(3)
STATS = {"described": 0, "failed": 0, "sharp": 0, "frigate_pictures": 0}
NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
EVENT_ID = re.compile(r"[0-9]+(?:\.[0-9]+)?-[A-Za-z0-9_-]{1,32}\Z")
CAPTURE_AT = tuple(i * 1.25 for i in range(PICTURES))   # seconds after the request
CAPTURE_TIMEOUT = 3               # seconds for one picture
LAG = 0.75                        # a sharp picture is this much ahead of Frigate's own (slower) view of the scene
MAX_COLLECT = max(CAPTURE_AT, default=0) + 3.5   # never wait longer than this for pictures
SHARP_SIDE, SHARP_MARGIN = 448, 1.5
SMALL = 0.2                       # a person less tall than this part of the picture gets the "is it a person?" check
LOOK_SIDE, LOOK_MARGIN = 336, 2
LOOK_TIMEOUT = 8                  # seconds; if the check fails or is slow, the description is made as usual
TOTAL = 110                       # seconds for one whole request; Frigate itself stops waiting after 120
BODY_TIMEOUT = 15                 # seconds for receiving a request
CANDIDATE_AGE = 30                # Frigate usually asks within seconds, but later for something that hardly moves
RETRY_AGE = 150                   # Frigate repeats a failed request; the repeat must not be matched with another event
CLAIMED, RECENT = {}, {}
ANSWERS, KEEP = {}, 3600           # descriptions by event, and how many seconds they are kept (in memory only)
WHICH = re.compile(r"twoknock event (\S+)")   # Frigate fills this in, see examples/frigate.yml
CLAIM_LOCK = threading.Lock()

SHARP_PROMPT = '''These images show one security camera event in time order. The first image is less sharp than the others. Write one short, plain sentence (at most 20 words) saying what the person is doing. Always say "person" or "child".
Add the colour of their top and trousers when it is clear. Mention a hat only if you can plainly see one. Mention something they are carrying only if you can tell what it is.
If the person is missing from the later images, describe only what the first image shows. If there are more people, say so.
State only what you can see clearly. Leave out anything you are unsure of, without saying it is unclear or missing. Never guess. Do not mention brands or writing. Do not say that the person leaves or goes out of view.
Output only the sentence.'''

LOOK_PROMPT = '''A security camera marked the middle of this picture as a possible person. The camera is often wrong: it marks tree trunks, bins, fire hydrants, signs, lights and parked cars.
Is there really a person in this picture? A blurry or partly hidden person counts. Answer with one word: yes or no.'''

UNCLEAR = "Possible person, but nobody is clearly visible. The picture may be unclear, so check the camera."
VAGUE = "Person detected, but the AI could not describe them clearly. Check the camera."


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the key and the pictures to another server."""
    def redirect_request(self, *_):
        return None


class Deadline:
    """For a socket: every send and read gets only the time that is left, so a trickle of data can't stretch a limit."""
    deadline = 0

    def limit(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("Out of time")
        self.settimeout(left)

    def recv_into(self, *args):
        self.limit()
        return super().recv_into(*args)

    def send(self, *args):
        self.limit()
        return super().send(*args)

    def sendall(self, *args):
        self.limit()
        return super().sendall(*args)


class PlainSocket(Deadline, socket.socket):
    pass


class TlsSocket(Deadline, ssl.SSLSocket):
    pass


class PlainConnection(http.client.HTTPConnection):
    def connect(self):
        deadline = time.monotonic() + self.timeout
        super().connect()
        self.sock = PlainSocket(fileno=self.sock.detach())
        self.sock.deadline = deadline


class TlsConnection(http.client.HTTPSConnection):
    def connect(self):
        deadline = time.monotonic() + self.timeout
        super().connect()   # makes a TlsSocket, because the context below says so
        self.sock.deadline = deadline


class PlainHandler(urllib.request.HTTPHandler):
    def http_open(self, request):
        return self.do_open(PlainConnection, request)


class TlsHandler(urllib.request.HTTPSHandler):
    def https_open(self, request):
        return self.do_open(TlsConnection, request, context=TLS)


TLS = ssl.create_default_context()
TLS.sslsocket_class = TlsSocket
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect, PlainHandler, TlsHandler)


def log(**fields):
    print(json.dumps(fields), flush=True)


# --- pictures --------------------------------------------------------------------------------------------------------

def encode(image, side, quality=75):
    image.thumbnail((side, side))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return base64.b64encode(buffer.getvalue()).decode()


def read_image(raw):
    """Looks at the format and size before the pixels are unpacked."""
    with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG")) as source:
        if source.width * source.height > MAX_PIXELS:
            raise ValueError("Picture too large")
        return source.convert("RGB")


def shrink(raw, side):
    return encode(read_image(raw), side)


def enlarge(image):
    """Small things are easier to recognise when the picture is made bigger first."""
    buffer = io.BytesIO()
    image.convert("RGB").resize((LOOK_SIDE, LOOK_SIDE), Image.LANCZOS).save(buffer, format="JPEG", quality=85)
    return base64.b64encode(buffer.getvalue()).decode()


def crop(raw, box, margin):
    """Square crop around the person, `margin` times the box."""
    image = read_image(raw)
    W, H = image.size
    x, y, w, h = box
    side = min(max(w * W, h * H) * margin, W, H)
    cx, cy = (x + w / 2) * W, (y + h / 2) * H
    x0 = min(max(cx - side / 2, 0), W - side)
    y0 = min(max(cy - side / 2, 0), H - side)
    return image.crop((int(x0), int(y0), int(x0 + side), int(y0 + side)))


def prepare(doc):
    """Checks Frigate's request and returns (event, pictures): the event its prompt names, if any, and its first
    and last picture, resized. The rest of its prompt is not used."""
    if "response_format" in doc:
        raise ValueError("Only object descriptions are supported, not review summaries")
    text, images = [], []
    for message in doc.get("messages", []):
        if message.get("role") != "user" or not isinstance(message.get("content"), list):
            raise ValueError("Expected image-description messages")
        for part in message["content"]:
            if part.get("type") == "text":
                text.append(part.get("text", ""))
            elif part.get("type") == "image_url":
                url = part.get("image_url", {}).get("url", "")
                if not url.startswith(("data:image/jpeg;base64,", "data:image/png;base64,")):
                    raise ValueError("Only inline pictures are accepted")
                images.append(url.split(",", 1)[1])
    if not images or not text:
        raise ValueError("A picture and a prompt are required")
    if len("\n".join(text)) > 8000:
        raise ValueError("Prompt too long")
    if len(images) > 2:
        images = [images[0], images[-1]]
    which = WHICH.search("\n".join(text))
    return (which[1] if which and EVENT_ID.fullmatch(which[1]) else None,
            [shrink(base64.b64decode(encoded, validate=True), 384) for encoded in images])


# --- what Frigate knows ----------------------------------------------------------------------------------------------

def fetch(url, timeout=2, limit=5_000_000):
    with OPENER.open(url, timeout=timeout) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Response too large")
    return raw


def frigate(path):
    # Frigate's web server repeats an earlier answer for some seconds, unless it is asked not to.
    return json.loads(fetch(urllib.request.Request(FRIGATE + path, headers={"X-Cache-Bypass": "1"}), limit=2_000_000))


def private_cameras():
    """Cameras that are off in Frigate or private in the feed; None if that can't be told (then no sharp pictures)."""
    try:
        cameras = frigate("/api/config")["cameras"]
        private = {c for c, v in cameras.items() if v.get("enabled") is not True}
        if CONTROL_URL:
            private |= common.read_control(json.loads(fetch(CONTROL_URL, timeout=1, limit=65536)))[2]
        return private
    except Exception:
        return None


def may_look(camera):
    private = private_cameras()
    return private is not None and camera not in private


def repeated(raw):
    """True for a request that came before with the same content, also while the first one is still being answered."""
    digest, now = hashlib.sha256(raw).digest(), time.monotonic()
    with CLAIM_LOCK:
        for old in [d for d, at in RECENT.items() if at < now - RETRY_AGE]:
            del RECENT[old]
        before = digest in RECENT
        RECENT[digest] = now
        return before


def named_event(eid, now):
    """The event that the request names, or None when it is over or has an odd camera name."""
    event = frigate("/api/events/" + eid)
    with CLAIM_LOCK:
        CLAIMED[eid] = now   # so a request without a name can't be matched with it
    camera = event.get("camera")
    return event if isinstance(camera, str) and NAME.fullmatch(camera) and event.get("end_time") is None else None


def claim_event(now):
    """The one in-progress person event this early request belongs to, or None if unsure."""
    events = frigate("/api/events?in_progress=1&label=person&limit=50")
    with CLAIM_LOCK:
        for eid in [e for e, at in CLAIMED.items() if at < now - 300]:
            del CLAIMED[eid]
        candidates = []
        for event in events if isinstance(events, list) else []:
            eid, cam, start = event.get("id"), event.get("camera"), event.get("start_time")
            data = event.get("data") or {}
            if not (isinstance(eid, str) and EVENT_ID.fullmatch(eid) and isinstance(cam, str)
                    and NAME.fullmatch(cam) and isinstance(start, (int, float))):
                continue
            if eid in CLAIMED or data.get("description") or not now - CANDIDATE_AGE <= start <= now + 1:
                continue
            candidates.append(event)
        if len(candidates) != 1:
            return None
        CLAIMED[candidates[0]["id"]] = now
        return candidates[0]


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def person_box(data, moment, camera):
    """Where the person was at `moment` as [x, y, w, h] (0..1), or None.

    Frigate stores one box (its best snapshot) plus the path of the person's feet. The box is moved along the path,
    and made smaller or larger with distance where the camera's horizon is known."""
    box = data.get("box")
    if not (isinstance(box, list) and len(box) == 4 and all(finite(v) for v in box) and box[2] > 0 and box[3] > 0):
        return None
    x, y, w, h = box
    path = []
    for point in data.get("path_data") or []:
        try:
            (px, py), at = point
        except (TypeError, ValueError):
            continue
        if finite(px) and finite(py) and finite(at):
            path.append((at, px, py))
    if finite(data.get("snapshot_frame_time")):
        path.append((data["snapshot_frame_time"], x + w / 2, y + h))
    path.sort()
    if not path:
        return None
    fx, fy = path[0][1:] if moment <= path[0][0] else path[-1][1:]
    for (t0, x0, y0), (t1, x1, y1) in zip(path, path[1:]):
        if t0 <= moment <= t1:
            part = (moment - t0) / (t1 - t0) if t1 > t0 else 0
            fx, fy = x0 + (x1 - x0) * part, y0 + (y1 - y0) * part
            break
    horizon, scale = HORIZON.get(camera), 1
    if horizon is not None and y > 0.02:   # a box that touches the top is cut off, so its height says little
        scale = min(max((fy - horizon) / max(0.05, y + h - horizon), 0.3), 1.15)
    w, h = w * scale, h * scale
    return [fx - w / 2, fy - h, w, h]


# --- sharp pictures --------------------------------------------------------------------------------------------------

def sharp_frame(camera):
    stream = urllib.parse.quote(STREAMS.get(camera, camera), safe="")
    return fetch(GO2RTC + "/api/frame.jpeg?src=" + stream, timeout=CAPTURE_TIMEOUT)


def take_pictures(camera, started, now, sleep):
    """[(moment on Frigate's clock, JPEG)] for the pictures that arrived in time, in time order. None when the camera was
    turned off or made private on the way, or when that can't be told: then none of the pictures may be used."""
    taken, lock, stop, private = [], threading.Lock(), threading.Event(), threading.Event()
    cutoff = started + MAX_COLLECT - LAG - 0.2

    def one(offset):
        try:
            wait = started + offset - now()
            if wait > 0:
                sleep(wait)
            if stop.is_set() or now() >= cutoff:
                return
            if not may_look(camera):
                private.set()
                stop.set()
            if stop.is_set() or now() >= cutoff:
                return
            raw = sharp_frame(camera)
            with lock:
                taken.append((now() + LAG, raw))
        except Exception:
            pass   # one picture less

    threads = [threading.Thread(target=one, args=(offset,), daemon=True) for offset in CAPTURE_AT]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0, cutoff - now()))
    stop.set()   # no picture is started after this
    with lock:
        return None if private.is_set() else sorted(taken, key=lambda item: item[0])


def collect_sharp(now=time.time, sleep=time.sleep, eid=None):
    """(sharp, look). sharp: sharp crops of the person in time order as base64 JPEGs, or None to use Frigate's own
    pictures. look: None, or when the person is small a list with one enlarged picture for the check (an empty list
    when there is no sharp one)."""
    started = now()
    private = private_cameras()
    if private is None:
        return None, None
    event = named_event(eid, started) if eid else claim_event(started)
    if event is None or event["camera"] in private:
        return None, None
    camera = event["camera"]
    taken = take_pictures(camera, started, now, sleep)
    if not taken:
        return None, None
    # Frigate needs a moment to catch up with the last picture before its position is known.
    wait = min(taken[-1][0] + 0.2, started + MAX_COLLECT) - now()
    if wait > 0:
        sleep(wait)
    event = frigate("/api/events/" + event["id"])
    if not may_look(camera):   # it may have been turned off in the meantime
        return None, None
    end, data = event.get("end_time"), event.get("data") or {}
    frames, look, heights = [], [], []
    for moment, raw in taken:
        if finite(end) and moment > end + 0.3:
            continue   # the person was already gone
        box = person_box(data, moment, camera)
        if box:
            try:
                frames.append(encode(crop(raw, box, SHARP_MARGIN), SHARP_SIDE, 85))
                heights.append(box[3])
                if not look and box[3] < SMALL:
                    look.append(enlarge(crop(raw, box, LOOK_MARGIN)))
            except Exception:
                continue   # a damaged picture
    if not heights:   # a very short event: only Frigate's own box is known
        box = person_box(data, started, camera)
        heights = [box[3]] if box else [1]
    return frames or None, look if PERSON_CHECK and max(heights) < SMALL else None


# --- the words -------------------------------------------------------------------------------------------------------

# Remarks about what is NOT there, or about the pictures themselves. Only taken out when they match clearly.
ABSENT = r"(?:no|without(?: any)?)(?: other)?(?: clearly)?(?: visible| identifiable)? (?:carried |held )?(?:objects?|items?)(?: (?:is|are) (?:clearly )?visible)?(?: in (?:their|either|the) hands?)?"
TIDY = [re.compile(p, re.I) for p in (
    r"(?:,| and)? (?:with|carrying|holding) " + ABSENT + r"(?=[.,;]|$)",
    r"(?:,| and)? (?:carrying|holding) nothing(?: visible)?(?: in (?:their|either) hands?)?(?=[.,;]|$)",
    r"(?:(?<=[.;])|^) ?" + ABSENT + r"(?: clearly visible)?(?=[.;]|$)[.;]?",
    r"(?:,? and then|,? then|,? and|,) (?:exits|leaves|moves out of|walks out of|goes out of) (?:the )?(?:frame|view|camera view)(?=[.,;]|$)",
    r",? across (?:the|all|multiple|three|two)(?: \w+)? frames(?=[.,; ]|$)")]

# An answer that names nobody means the pictures missed the person (for example behind a car).
SOMEBODY = re.compile(
    r"\b(?:persons?|people|someone|somebody|individuals?|humans?|adults?|child(?:ren)?|bab(?:y|ies)|toddlers?|"
    r"m[ae]n|wom[ae]n|boys?|girls?|kids?|teens?|teenagers?|pedestrians?(?! crossing)|"
    r"drivers?(?!['\u2019]s? (?:\w+ )?(?:doors?|side|seat|window))|couriers?|workers?|figures?|walkers?|runners?|joggers?|"
    r"cyclists?|riders?|visitors?|customers?|delivery ?m[ae]n)\b", re.I)
NOBODY = re.compile(
    r"\b(?:no (?:clearly )?visible (?:persons?|people)|"
    r"(?:no (?:persons?|people|one)|nobody)(?:(?: is| are)? (?:clearly )?(?:visible|present|seen|in sight|in view)"
    r"| can be (?:clearly )?seen|(?: is| are)? in (?:the |this )?(?:picture|image|frame|scene|photo|view)|(?=[.,;!?]|$))|"
    r"there (?:is not|isn['\u2019]t) (?:a |any )?person|there (?:are not|aren['\u2019]t) (?:any )?people|"
    r"(?:persons?|people) (?:(?:is|are) (?:not|no longer)|isn['\u2019]t|aren['\u2019]t) (?:clearly )?(?:visible|seen|in view|in sight)"
    r"|(?:cannot|can['\u2019]t) see (?:anyone|anybody|(?:a |any )?(?:persons?|people)))\b", re.I)


def tidy(text):
    text = " ".join(text.split())
    for pattern in TIDY:
        text = pattern.sub("", text)
    text = re.sub(r"([.;,])(?:\s*[.;,])+", r"\1", text).strip(" ,;")
    if not re.search(r"\w", text):
        raise ValueError("Empty description")
    return text if text[-1] in ".!?" else text + "."


def shows_person(text):
    # Part by part: "A person walks away. Nobody is visible in the last image." does describe somebody.
    return any(SOMEBODY.search(part) and not NOBODY.search(part) for part in re.split(r"[.;!?]|,? but ", text, flags=re.I))


# --- the vision model ------------------------------------------------------------------------------------------------

def post(url, body, headers, timeout):
    request = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **headers})
    with OPENER.open(request, timeout=timeout) as response:
        raw = response.read(1_048_577)
    if len(raw) > 1_048_576:
        raise ValueError("Response too large")
    return json.loads(raw)


def budget(deadline, most):
    left = deadline - time.monotonic()
    if left < 1:
        raise TimeoutError("Out of time")
    return min(most, left)


def ask(images, prompt=SHARP_PROMPT, timeout=VISION_TIMEOUT):
    content = [{"type": "text", "text": prompt}] + [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image}} for image in images]
    body = {"max_tokens": 72, "temperature": 0.1, **VISION_EXTRA, "model": VISION_MODEL, "stream": False,
            "messages": [{"role": "user", "content": content}]}
    result = post(VISION_URL + "/chat/completions", body,
                  {"Authorization": "Bearer " + VISION_KEY} if VISION_KEY else {}, timeout)
    text = result["choices"][0]["message"]["content"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty description")
    # A model may repeat its sentence line after line.
    return tidy(" ".join(dict.fromkeys(line.strip() for line in text.splitlines())))


def nobody_there(images, look, deadline):
    """True only when the model plainly says "no" to two different pictures. Any doubt, error or delay means False."""
    try:
        pictures = list(look)
        for image in images[:1] if look else images:   # the person may have stepped out of sight before the sharp one
            pictures.append(enlarge(read_image(base64.b64decode(image))))
        return len(set(pictures)) == 2 and all(
            re.fullmatch(r"no\.", ask([picture], LOOK_PROMPT, budget(deadline, LOOK_TIMEOUT)), re.I) for picture in pictures)
    except Exception as error:
        log(check_skipped=type(error).__name__)
        return False


def describe(images, sharp=None, look=None, deadline=None):
    """images: Frigate's own pictures. sharp: the sharp crops when there are any. look: see collect_sharp."""
    start = time.monotonic()
    deadline = deadline or start + TOTAL
    if look is not None and nobody_there(images, look, deadline):
        text = UNCLEAR
    else:
        # Frigate's first picture always goes along: the person was certainly in it, and may be out of sight later.
        text = ask(images[:1] + sharp if sharp else images, timeout=budget(deadline, VISION_TIMEOUT))
        if sharp and not shows_person(text):
            text = ask(images, timeout=budget(deadline, VISION_TIMEOUT))   # once more, with Frigate's own pictures
        if not shows_person(text):
            text = UNCLEAR if NOBODY.search(text) else VAGUE
    STATS["described"] += 1
    log(described_in_seconds=round(time.monotonic() - start, 2), sharp_pictures=len(sharp or []),
        nobody_clear=text == UNCLEAR)
    return {"id": "camera-description", "object": "chat.completion", "created": int(time.time()), "model": VISION_MODEL,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}


def keep_answer(eid, text):
    now = time.monotonic()
    with CLAIM_LOCK:
        for old in [e for e, (at, _) in ANSWERS.items() if at < now - KEEP]:
            del ANSWERS[old]
        ANSWERS[eid] = (now, text)


# --- the service Frigate talks to ------------------------------------------------------------------------------------

def read_body(stream, size, deadline, connection):
    """At most `size` bytes. A trickle of data does not renew the time limit."""
    raw = bytearray()
    while len(raw) < size:
        connection.settimeout(min(10, budget(deadline, BODY_TIMEOUT)))
        chunk = stream.read1(min(65536, size - len(raw)))
        if not chunk:
            break
        raw += chunk
    return bytes(raw)


class Handler(BaseHTTPRequestHandler):
    timeout = 10   # seconds for each read or write, so a silent caller can't hold a connection

    def log_message(self, *_):
        pass

    def reply(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        try:
            self.end_headers()
            self.wfile.write(raw)
        except OSError:
            pass

    def allowed(self):
        if not LISTEN_KEY:
            return True
        given = (self.headers.get("Authorization") or "").encode("utf-8", "replace")
        if hmac.compare_digest(given, b"Bearer " + LISTEN_KEY.encode()):
            return True
        self.reply(401, {"error": "key-needed"})
        return False

    def do_GET(self):
        if not self.allowed():
            return
        if self.path == "/v1/models":
            return self.reply(200, {"object": "list", "data": [{"id": VISION_MODEL, "object": "model", "owned_by": "local"}]})
        if self.path == "/health":
            return self.reply(200, {"status": "ready", "counts": dict(STATS)})
        if self.path.startswith("/described/"):
            with CLAIM_LOCK:
                at, text = ANSWERS.get(self.path[11:], (0, None))
            if text and time.monotonic() - at <= KEEP:
                return self.reply(200, {"description": text})
        self.reply(404, {"error": "not-found"})

    def do_POST(self):
        received = time.monotonic()
        if not self.allowed():
            return
        if self.path != "/v1/chat/completions":
            return self.reply(404, {"error": "not-found"})
        # A web page open in a browser on this machine can't send this type without asking first, so it is kept out.
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "json-only"})
        if not BUSY.acquire(blocking=False):
            return self.reply(503, {"error": "busy"})
        try:
            self.describe_event(received)
        except Exception as error:
            STATS["failed"] += 1
            log(failed=type(error).__name__)
            self.reply(502, {"error": "vision-unavailable"})
        finally:
            BUSY.release()

    def describe_event(self, received):
        lengths = self.headers.get_all("Content-Length") or []
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,9}", lengths[0]):
            return self.reply(400, {"error": "invalid-length"})
        length = int(lengths[0])
        if not 0 < length <= 8 * 1024 * 1024:
            return self.reply(413, {"error": "too-large"})
        try:
            raw = read_body(self.rfile, length, received + BODY_TIMEOUT, self.connection)
        except (TimeoutError, socket.timeout):   # two different things before Python 3.10
            return self.reply(408, {"error": "too-slow"})
        self.connection.settimeout(self.timeout)
        if len(raw) != length:
            return self.reply(400, {"error": "incomplete-body"})
        try:
            eid, images = prepare(json.loads(raw))
        except Exception:
            return self.reply(400, {"error": "invalid-description-request"})
        sharp = look = None
        if PICTURES and (eid or not repeated(raw)):
            try:
                sharp, look = collect_sharp(eid=eid)
            except Exception as error:
                log(sharp_pictures_skipped=type(error).__name__)
        STATS["sharp" if sharp else "frigate_pictures"] += 1
        answer = describe(images, sharp, look, received + TOTAL)
        if eid:
            keep_answer(eid, answer["choices"][0]["message"]["content"])
        self.reply(200, answer)


def check_settings():
    """Refuses unsafe settings before anything starts. Returns warnings."""
    if not VISION_URL or not VISION_MODEL:
        common.fail("VISION_URL and VISION_MODEL are needed")
    if not common.is_loopback(HOST) and not LISTEN_KEY:
        common.fail("DESCRIBE_HOST is open to other machines, so DESCRIBE_KEY is needed")
    if LISTEN_KEY and len(LISTEN_KEY) < 24:
        common.fail("DESCRIBE_KEY must be at least 24 characters")
    parsed, warnings = urllib.parse.urlsplit(VISION_URL), []
    if parsed.scheme == "http" and not common.is_loopback(parsed.hostname):
        try:
            public = ipaddress.ip_address(parsed.hostname).is_global
        except ValueError:
            public = False   # a name: can't tell without looking it up, so only warn
        if public:
            common.fail("VISION_URL is a public address, so it must start with https://")
        warnings.append("camera pictures" + (" and VISION_KEY" if VISION_KEY else "")
                        + " go to VISION_URL without encryption; use https:// unless that network is trusted")
    return warnings


def make_server(host, port):
    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
        daemon_threads = True
    return Server((host, port), Handler)


def end_with_parent():
    """Started by alerts.py (see connect.py): when that stops, however it stops, this pipe closes and this program ends too."""
    sys.stdin.buffer.read()
    os._exit(0)


if __name__ == "__main__":
    if os.environ.get("TWOKNOCK_HELPER") == "1":
        threading.Thread(target=end_with_parent, daemon=True).start()
    for warning in check_settings():
        log(warning=warning)
    server = make_server(HOST, PORT)
    log(ready=True, camera_pictures_go_to=urllib.parse.urlsplit(VISION_URL).hostname, sharp_pictures=PICTURES,
        key_needed=bool(LISTEN_KEY))
    server.serve_forever()
