"""Both programs run for real, as separate processes, against fake Frigate, camera, vision and Pushover servers on
127.0.0.1. Nothing leaves this machine. Run from the main folder: python3 -B -m unittest discover -s tests -v"""
import base64
import importlib.util
import io
import json
import os
import signal
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def picture(w, h):
    buf = io.BytesIO(); Image.new("RGB", (w, h), (80, 90, 100)).save(buf, "JPEG"); return buf.getvalue()


class Fakes:
    """One server that plays Frigate, go2rtc, the vision model and Pushover. Like Frigate's own web server it repeats an
    answer for 5 seconds, unless the request asks it not to."""
    def __init__(self):
        fakes, self.pushes, self.questions, self.kept = self, [], [], {}
        self.text, self.status, self.redirect, self.start = None, 200, None, time.time()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def out(self, body, status=200):
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                if status == 302: self.send_header("Location", fakes.redirect)
                self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def do_GET(self):
                if self.path.startswith("/api/") and "jp" not in self.path and not self.headers.get("X-Cache-Bypass"):
                    at, raw = fakes.kept.get(self.path, (0, None))
                    if time.time() - at < 5: return self.out(raw)
                    real = self.out
                    def keep(body, status=200): fakes.kept[self.path] = (time.time(), body); real(body, status)
                    self.out = keep
                self.answer()

            def answer(self):
                if self.path == "/elsewhere": fakes.questions.append(("elsewhere", self.headers.get("Authorization"))); return self.out({})
                event = {"id": f"{fakes.start:.1f}-abc", "camera": "driveway", "label": "person", "start_time": fakes.start, "end_time": None,
                         "zones": [], "data": {"description": fakes.text, "box": [0.4, 0.3, 0.1, 0.4], "snapshot_frame_time": fakes.start, "path_data": []}}
                if "/snapshot.jpg" in self.path or self.path.startswith("/api/frame.jpeg"): return self.out(picture(1280, 720))
                if self.path == "/api/config": return self.out({"cameras": {"driveway": {"enabled": True, "zones": {}}}})
                if self.path == "/api/stats": return self.out({"cameras": {"driveway": {"camera_fps": 5}}})
                if self.path.startswith("/api/review"):
                    return self.out([{"id": "r1", "camera": "driveway", "severity": "alert", "start_time": fakes.start, "end_time": None,
                                      "data": {"objects": ["person"], "detections": [event["id"]]}}])
                if self.path.startswith("/api/events?"): return self.out([event])
                if self.path.startswith("/api/events/"): return self.out(event)
                self.out({}, 404)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/pushover": fakes.pushes.append(raw); return self.out({"status": 1})
                if self.path != "/v1/chat/completions": fakes.questions.append(("elsewhere", None)); return self.out({}, 404)
                fakes.questions.append((self.headers.get("Authorization"), json.loads(raw)))
                self.out({"choices": [{"message": {"content": "A person walks."}}]}, fakes.status)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self): self.server.shutdown(); self.server.server_close()


def free_port():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


def wait(until, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if until(): return True
        time.sleep(0.05)
    return False


def load_describe():
    settings = {"PATH": os.environ.get("PATH", ""), "VISION_URL": "http://127.0.0.1:9/v1", "VISION_MODEL": "test-model"}
    with mock.patch.dict(os.environ, settings, clear=True), mock.patch.object(sys, "path", [str(ROOT), *sys.path]):
        spec = importlib.util.spec_from_file_location("describe_loopback", ROOT / "describe.py")
        d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)
    d.log = lambda **k: None
    return d


class SlowServer(unittest.TestCase):
    """A server that sends a little now and then must not stretch a time limit, with and without encryption."""
    def trickle(self, start, context=None):
        listener = socket.create_server(("127.0.0.1", 0)); self.addCleanup(listener.close); done = threading.Event(); self.addCleanup(done.set)
        def serve():
            try:
                s = listener.accept()[0]
                with (context.wrap_socket(s, server_side=True) if context else s) as s:
                    s.recv(65536); s.sendall(start)
                    while not done.wait(0.2): s.sendall(b"a")
            except OSError: pass
        threading.Thread(target=serve, daemon=True).start(); return listener.getsockname()[1]

    def check(self, scheme, context=None, d=None):
        d = d or load_describe()
        for start in (b"HTTP/1.1 200 OK\r\nX-Slow: ", b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n"):   # slow headers, slow body
            port, since = self.trickle(start, context), time.time()
            with self.assertRaises(OSError): d.fetch(f"{scheme}://127.0.0.1:{port}/", timeout=1)
            self.assertLess(time.time() - since, 2)

    def test_plain(self): self.check("http")

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl for a throwaway certificate")
    def test_encrypted(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = Path(tmp, "cert"), Path(tmp, "key")
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=test", "-addext",
                            "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert], check=True, capture_output=True)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.load_cert_chain(cert, key); d = load_describe()
            with self.assertRaises(OSError): d.fetch(f"https://127.0.0.1:{self.trickle(b'', context)}/", timeout=1)   # not trusted
            d.TLS.load_verify_locations(cert); self.check("https", context, d)


class Real(unittest.TestCase):
    def setUp(self):
        self.fakes = Fakes(); self.addCleanup(self.fakes.close)
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)

    def start(self, code, **settings):
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1", "STATE_DIRECTORY": self.tmp.name, "FRIGATE_URL": self.fakes.url, **settings}
        p = subprocess.Popen([sys.executable, *code], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        def stop():
            if p.poll() is None: p.send_signal(signal.SIGKILL)
            self.output = p.communicate()[0]
        self.stop = stop; self.addCleanup(lambda: p.poll() is None and stop() or p.stdout.close())
        return p

    def alerts(self, **settings):
        # The Pushover address is fixed in the program on purpose, so the test swaps it before starting the loop.
        code = f"import alerts; alerts.PUSHOVER_URL = {self.fakes.url + '/pushover'!r}; alerts.run()"
        return self.start(["-c", code], PUSHOVER_TOKEN="test-token", PUSHOVER_USER="test-user", ALERT_POLL_SECONDS="1", **settings)

    def describer(self, **settings):
        self.port = free_port()
        p = self.start(["describe.py"], DESCRIBE_PORT=str(self.port), GO2RTC_URL=self.fakes.url, VISION_URL=self.fakes.url + "/v1",
                       VISION_MODEL="test-model", PICTURE_COUNT="1", **settings)
        def up():
            try: socket.create_connection(("127.0.0.1", self.port), 0.2).close(); return True
            except OSError: return p.poll() is not None
        self.assertTrue(wait(up)); return p

    def call(self, path="/v1/chat/completions", body=None, key=None, kind="application/json", prompt="x"):
        if body is None and path.endswith("completions"):
            url = "data:image/jpeg;base64," + base64.b64encode(picture(300, 300)).decode()
            body = {"messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": url}}]}]}
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": kind, **({"Authorization": "Bearer " + key} if key else {})})
        try:
            with OPENER.open(req, timeout=20) as r: return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e: return e.code, json.loads(e.read())

    def test_both_steps_and_no_secrets_in_the_log(self):
        self.alerts(ALERT_AI="1"); self.assertTrue(wait(lambda: len(self.fakes.pushes) == 1))
        self.fakes.text = "A person walks."; self.assertTrue(wait(lambda: len(self.fakes.pushes) == 2)); self.stop()
        first, second = self.fakes.pushes
        self.assertIn(b'name="priority"\r\n\r\n-1\r\n', first); self.assertIn(b'name="priority"\r\n\r\n0\r\n', second)
        self.assertIn(b"A person walks.", second); self.assertIn(b"image/jpeg", second)
        for hidden in ("test-token", "test-user", "A person walks"): self.assertNotIn(hidden, self.output)

    def test_an_old_repeated_answer_does_not_delay_the_text(self):
        self.alerts(ALERT_AI="1"); self.assertTrue(wait(lambda: len(self.fakes.pushes) == 1)); time.sleep(1.5)
        self.fakes.text, since = "A person walks.", time.time()
        self.assertTrue(wait(lambda: len(self.fakes.pushes) == 2)); self.assertLess(time.time() - since, 2.5)

    def test_a_text_that_frigate_lost_still_arrives(self):
        key = "k" * 30; self.describer(DESCRIBE_KEY=key); eid = f"{self.fakes.start:.1f}-abc"
        self.assertEqual(self.call("/described/" + eid, key=key)[0], 404)
        self.alerts(ALERT_AI="1", DESCRIBE_PORT=str(self.port), DESCRIBE_KEY=key); self.assertTrue(wait(lambda: len(self.fakes.pushes) == 1))
        self.assertEqual(self.call(key=key, prompt="twoknock event " + eid)[0], 200)   # the fake Frigate never shows the text
        self.assertTrue(wait(lambda: len(self.fakes.pushes) == 2)); self.assertIn(b"A person walks.", self.fakes.pushes[1])
        self.assertEqual(self.call("/described/" + eid)[0], 401)

    def test_a_missing_key_is_logged_once(self):
        self.describer(DESCRIBE_KEY="k" * 30); self.alerts(ALERT_AI="1", DESCRIBE_PORT=str(self.port)); self.assertTrue(wait(lambda: self.fakes.pushes))
        time.sleep(3.5); self.stop(); self.assertEqual(self.output.count("wants its key"), 1)

    def test_ai_off(self):
        self.alerts(ALERT_AI="0"); self.assertTrue(wait(lambda: self.fakes.pushes)); time.sleep(2.5)
        self.assertEqual(len(self.fakes.pushes), 1); self.assertIn(b'name="priority"\r\n\r\n0\r\n', self.fakes.pushes[0])

    def test_alerts_need_pushover_keys(self):
        p = self.start(["alerts.py"]); self.assertEqual(p.wait(10), 1)

    def test_a_description_with_a_sharp_picture(self):
        self.describer(VISION_KEY="vision-test-key"); status, out = self.call()
        self.assertEqual((status, out["choices"][0]["message"]["content"]), (200, "A person walks."))
        key, question = self.fakes.questions[0]
        self.assertEqual((key, question["model"], len(question["messages"][0]["content"])), ("Bearer vision-test-key", "test-model", 3))
        self.assertEqual(self.call("/health")[1]["counts"]["sharp"], 1); self.stop()
        for hidden in ("vision-test-key", "A person walks"): self.assertNotIn(hidden, self.output)

    def test_a_repeated_request_gets_no_other_events_pictures(self):
        self.describer(); self.assertEqual(self.call()[0], 200); self.fakes.start += 1   # Frigate now reports another event
        self.assertEqual(self.call()[0], 200); counts = self.call("/health")[1]["counts"]
        self.assertEqual((counts["sharp"], counts["frigate_pictures"]), (1, 1))

    def test_an_unfinished_request_is_dropped(self):
        d = load_describe(); d.BODY_TIMEOUT = 2.5; server = d.make_server("127.0.0.1", 0); self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start(); self.addCleanup(server.shutdown); start = time.time()
        with socket.create_connection(server.server_address, 10) as s:
            s.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n")
            s.settimeout(0.3); got = b""
            while not got and time.time() - start < 8:   # a trickle that never ends
                s.sendall(b" ")
                try: got = s.recv(100)
                except TimeoutError: pass
        self.assertIn(b" 408 ", got); self.assertLess(time.time() - start, 4)

    def test_vision_server_failing_gives_an_error_not_a_text(self):
        self.describer(); self.fakes.status = 500; self.assertEqual(self.call()[0], 502)

    def test_a_redirect_is_not_followed(self):
        self.describer(VISION_KEY="vision-test-key"); self.fakes.status, self.fakes.redirect = 302, self.fakes.url + "/elsewhere"
        self.assertEqual(self.call()[0], 502); self.assertEqual(len(self.fakes.questions), 1)

    def test_bad_requests(self):
        self.describer()
        self.assertEqual(self.call(body={})[0], 400); self.assertEqual(self.call(body=[1])[0], 400)
        self.assertEqual(self.call(kind="text/plain")[0], 415); self.assertEqual(self.call("/other")[0], 404); self.assertEqual(self.fakes.questions, [])

    def test_the_key_is_checked_for_everything(self):
        key = "k" * 30; self.describer(DESCRIBE_KEY=key)
        for path in ("/v1/chat/completions", "/v1/models", "/health"):
            self.assertEqual((self.call(path)[0], self.call(path, key="wrong" * 6)[0], self.call(path, key=key)[0]), (401, 401, 200), path)

    def test_an_open_listener_without_a_key_does_not_start(self):
        p = self.describer(DESCRIBE_HOST="0.0.0.0"); self.assertEqual(p.wait(10), 1); self.stop(); self.assertIn("DESCRIBE_KEY is needed", self.output)


if __name__ == "__main__":
    unittest.main()
