"""Tests of connecting an AI on the launcher page. The AI programs and Frigate are pretend ones on 127.0.0.1; describe.py runs for real."""
import base64
import json
import os
import stat
import sys
import threading
import time
import unittest
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_alerts import load
from test_launcher import Page
from test_loopback import picture
import connect


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


def seen(body):
    """The colour of the test picture in a request."""
    url = body["messages"][0]["content"][1]["image_url"]["url"]; raw = base64.b64decode(url.partition(",")[2])
    if not raw.startswith(b"\x89PNG"): return None
    at = raw.index(b"IDAT"); size = int.from_bytes(raw[at - 4:at], "big"); dot = tuple(zlib.decompress(raw[at + 4:at + 4 + size])[1:4])
    return next(name for name, c in connect.COLOURS.items() if c == dot)


class Pretend:
    """A pretend AI program and, on the same port, a pretend Frigate."""
    def __init__(self, test):
        me = self; self.asked, self.mode, self.key, self.names = [], "sees", "", ["tiny-vl", "tiny-text", "nomic-embed-text"]
        self.more, self.config, self.calls, self.probe = {}, {"cameras": {"porch": {}}, "genai": {}, "objects": {"genai": {"enabled": False}}}, [], True
        self.hold = threading.Event(); self.hold.set()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def out(self, body, status=200, **headers):
                raw = json.dumps(body).encode(); self.send_response(status); self.send_header("Content-Length", str(len(raw)))
                for k, v in headers.items(): self.send_header(k, v)
                self.end_headers(); self.wfile.write(raw)
            def do_GET(self):
                if self.path == "/api/config": return self.out(me.config)
                if me.key and self.headers.get("Authorization") != "Bearer " + me.key: return self.out({}, 401)
                if self.path in me.more: return self.out(me.more[self.path])
                if self.path == "/v1/models":
                    if me.mode == "moved": return self.out({}, 302, Location="http://127.0.0.1:1/v1/models")
                    return self.out({"data": [{"id": n} for n in me.names]})
                self.out({}, 404)
            def do_PUT(self): self.do_POST()
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.startswith("/api/") and self.path != "/api/show":
                    me.calls.append((self.command, self.path, body))
                    if self.path == "/api/genai/probe": return self.out({"success": me.probe})
                    if self.path == "/api/config/set" and me.mode == "refuses": return self.out({"success": False}, 400)
                    return self.out({"success": True})
                if self.path in me.more: return self.out(me.more[self.path](body))
                if self.path != "/v1/chat/completions": return self.out({}, 404)
                me.asked.append(body); me.hold.wait(20); colour, say = seen(body), lambda t: self.out({"choices": [{"message": {"content": t}}]})
                if me.mode == "text": return self.out({"error": "image input is not supported - hint: you may need to provide the mmproj"}, 500)
                if me.mode == "broken": return self.out({"error": "out of memory"}, 500)
                if me.mode == "guesses": return say("Red.")
                if me.mode == "lists": return say("red, green, blue or yellow")
                if me.mode == "thinks" and body.get("chat_template_kwargs") != {"enable_thinking": False}:
                    return self.out({}, 400) if "reasoning_effort" in body else say("")
                if me.mode == "always thinks": return say("")
                say(f"{colour.title()}." if colour else "A person in a red top walks up the driveway.")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler); self.server.daemon_threads = True
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start(); test.addCleanup(self.server.server_close); test.addCleanup(self.server.shutdown)


def until(what, lasts=15):
    end = time.monotonic() + lasts
    while time.monotonic() < end:
        if what(): return True
        time.sleep(.05)
    return False


class Connect(Page):
    """The page and its helper, for real."""
    def setUp(self, **settings):
        self.ai = Pretend(self); self.port_of_describe = free_port()
        self.env = {"ALERT_AI": "0", "FRIGATE_URL": self.ai.address, "DESCRIBE_PORT": str(self.port_of_describe), "ALERT_CONTROL_URL": "", "PICTURE_COUNT": "0", **settings}
        self.env.pop("ALERT_DESCRIBE_URL", None)
        m = mock.patch.dict(os.environ, {"DESCRIBE_PORT": self.env["DESCRIBE_PORT"], "FRIGATE_URL": self.ai.address, "PICTURE_COUNT": "0", "PUSHOVER_TOKEN": "very-secret", "ALERT_PAGE_KEY_FILE": "x"})
        m.start(); self.addCleanup(m.stop)
        for name, value in (("TICK", .1), ("PLACES", (("Ollama", self.ai.server.server_port), ("LM Studio", 1)))):
            p = mock.patch.object(connect, name, value); p.start(); self.addCleanup(p.stop)
        super().setUp(ALERT_DESCRIBE_URL=f"http://127.0.0.1:{self.port_of_describe}", **self.env)
        self.setup = self.server.setup; self.addCleanup(self.setup.close); self.n.get = lambda path, timeout=10: self.ai.config

    test_choose_and_keep = test_odd_changes_change_nothing = test_page_and_unknown_paths = test_frigate_down = test_full_disk = test_busy_port_does_not_stop_alerts = None

    def go(self, step, want=200, **d):
        code, said = self.call("POST", "/ai/" + step, d); self.assertEqual(code, want, said); return said
    def see(self): return self.call(path="/ai")[1]
    def connect(self, model="tiny-vl", key=""):
        self.go("connect", address=self.ai.address, key=key, model=model); self.assertTrue(until(lambda: not self.setup.trying)); return self.see()

    def describe(self):
        """What Frigate sends for one event."""
        import urllib.request
        body = {"messages": [{"role": "user", "content": [{"type": "text", "text": "twoknock event 1800000000.0-abc"}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(picture(320, 320)).decode()}}]}]}
        r = urllib.request.Request(f"http://127.0.0.1:{self.port_of_describe}/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
        return json.loads(connect.OPENER.open(r, timeout=20).read())["choices"][0]["message"]["content"]

    def test_from_nothing_to_descriptions(self):
        self.assertEqual(self.see(), {"by": "none"})
        found = self.go("find")["found"]; self.assertEqual([f["name"] for f in found], ["Ollama"]); self.assertEqual([m["id"] for m in found[0]["models"]], ["tiny-vl", "tiny-text"])
        d = self.connect(); self.assertEqual((d["by"], d["model"], d["last"]["fine"]), ("page", "tiny-vl", True))
        self.assertEqual(len({seen(b) for b in self.ai.asked}), 2)
        self.assertTrue(until(lambda: self.setup.up)); self.assertEqual(self.see()["frigate"], "empty")
        self.assertFalse(self.n.AI); self.assertEqual(self.n.level("porch", "first"), "loud")   # nothing got quieter yet
        self.go("frigate"); calls = self.ai.calls
        self.assertEqual([c[:2] for c in calls], [("POST", "/api/genai/probe"), ("PUT", "/api/config/set"), ("POST", "/api/restart")])
        given = calls[1][2]["config_data"]; self.assertEqual(self.see()["frigate"], "restarting")
        self.ai.config = {"genai": given["genai"], "objects": given["objects"], "cameras": {"porch": {"objects": given["objects"]}}}
        self.assertEqual(self.see()["frigate"], "ready"); self.assertFalse(self.n.AI)
        self.assertEqual(self.describe(), "A person in a red top walks up the driveway.")
        self.assertTrue(until(lambda: self.n.AI)); self.assertEqual((self.n.level("porch", "first"), self.n.level("porch", "ai")), ("silent", "loud")); self.assertTrue(self.see()["works"])
        # After a restart it goes on by itself.
        self.setup.close(); self.assertFalse(self.n.AI)
        again = connect.Setup(self.n); again.start(); self.addCleanup(again.close); self.assertTrue(until(lambda: self.n.AI))

    def test_the_same_settings_as_the_example_file(self):
        text = (Path(connect.__file__).parent / "examples" / "frigate.yml").read_text()
        self.assertIn(f'prompt: "{connect.PROMPT}"', text); self.assertIn("tracked_object_end: false", text); self.assertIn("after_significant_updates: 4 ", text)

    def test_disconnect(self):
        self.connect(); self.assertTrue(until(lambda: self.setup.up)); child = self.setup.child
        self.assertEqual(self.go("forget"), {"by": "none"}); self.assertIsNotNone(child.poll()); self.assertFalse(self.setup.file.exists()); self.assertFalse(self.n.AI)

    def test_helper_comes_back_and_ends_with_its_parent(self):
        self.connect(); self.assertTrue(until(lambda: self.setup.up)); first = self.setup.child; first.kill()
        self.assertTrue(until(lambda: self.setup.child is not first and self.setup.up)); self.setup.closing = True; second = self.setup.child; second.stdin.close(); self.assertEqual(second.wait(5), 0)

    def test_the_file_and_the_helper_keep_secrets(self):
        self.ai.key = "a-model-key"; self.connect(key="a-model-key"); self.assertEqual(stat.S_IMODE(self.setup.file.stat().st_mode), 0o600)
        self.assertNotIn("a-model-key", json.dumps(self.call()[1]) + json.dumps(self.see()))
        env = self.setup.environment(); self.assertEqual(env["VISION_KEY"], "a-model-key"); self.assertFalse([k for k in env if k.startswith(("PUSHOVER", "ALERT_PAGE_KEY"))])

    def test_models_that_will_not_do(self):
        for mode, words in (("text", "can’t look at pictures"), ("guesses", "did not see"), ("lists", "did not see"), ("always thinks", "thinks too long"), ("broken", "too big")):
            self.ai.mode = mode; d = self.connect(); self.assertEqual(d["by"], "none"); self.assertIn(words, d["last"]["words"], mode); self.assertFalse(self.setup.file.exists())

    def test_thinking_is_switched_off(self):
        self.ai.mode = "thinks"; self.assertTrue(self.connect()["last"]["fine"])
        self.assertEqual(json.loads(self.setup.environment()["VISION_EXTRA_BODY"]), {"chat_template_kwargs": {"enable_thinking": False}})

    def test_a_failed_try_keeps_the_old_one(self):
        self.connect(); self.ai.mode = "text"; d = self.connect("tiny-text"); self.assertEqual((d["by"], d["model"], d["last"]["fine"]), ("page", "tiny-vl", False))

    def test_cancel(self):
        self.ai.hold.clear(); self.go("connect", address=self.ai.address, key="", model="tiny-vl"); self.assertEqual(self.see()["trying"], "tiny-vl")
        self.assertIn("error", self.go("connect", 409, address=self.ai.address, key="", model="tiny-vl"))
        self.assertTrue(until(lambda: self.ai.asked)); self.go("cancel"); self.assertTrue(until(lambda: not self.setup.trying, 3)); self.ai.hold.set(); self.assertEqual(self.see(), {"by": "none"})

    def test_which_models_see(self):
        self.ai.more["/api/show"] = lambda body: {"capabilities": ["completion", "vision"] if "vl" in body["model"] else ["completion"]}
        self.assertEqual([m["sees"] for m in self.go("find")["found"][0]["models"]], [True, False])
        self.ai.more = {"/api/v0/models": {"data": [{"id": "tiny-vl", "type": "vlm"}, {"id": "tiny-text", "type": "llm"}]}}
        self.assertEqual([m["sees"] for m in self.go("find")["found"][0]["models"]], [True, False])
        self.ai.more = {"/api/v0/models": {"data": [None]}}; self.assertEqual([m["sees"] for m in self.go("find")["found"][0]["models"]], [None, None])

    def test_addresses(self):
        for bad in ("", "ftp://127.0.0.1", "http://me:secret@127.0.0.1", "http://127.0.0.1:x", "http://127.0.0.1/?a=1", "http://[", "http://8.8.8.8:11434", "http://169.254.169.254", "http://0.0.0.0:1", "http://127.0.0.1:1", "x" * 301):
            self.assertIn("error", self.go("look", 409, address=bad, key=""), bad)
        self.assertEqual(self.go("look", address=self.ai.address.removeprefix("http://") + "/v1/", key="")["found"][0]["address"], self.ai.address)
        self.ai.mode = "moved"; self.assertIn("error", self.go("look", 409, address=self.ai.address, key=""))
        self.ai.mode, self.ai.key = "sees", "k"; self.assertIn("wants a key", self.go("look", 409, address=self.ai.address, key="")["error"])
        for address, fine in (("127.0.0.1", 1), ("192.168.1.4", 1), ("100.100.1.1", 1), ("::1", 1), ("fd00::1", 1), ("::ffff:8.8.8.8", 0), ("1.1.1.1", 0), ("2606:4700::1", 0), ("fe80::1%eth0", 0)): self.assertEqual(connect.at_home(address), bool(fine), address)

    def test_odd_requests(self):
        for path, body in (("/ai/find", {"a": 1}), ("/ai/find", []), ("/ai/look", {"address": 1, "key": ""}), ("/ai/look", {"address": "x"}), ("/ai/connect", {}), ("/ai/nothing", {}), ("/ai", {})): self.assertEqual(self.call("POST", path, body)[0], 400, path)
        for path in ("/ai/find", "/ai/frigate", "/ai/forget"): self.assertEqual(self.call("POST", path, {}, Origin="http://evil.example")[0], 403)

    def test_frigate_is_left_alone(self):
        self.go("frigate", 409); self.connect(); self.assertTrue(until(lambda: self.setup.up)); start = self.ai.config
        own = {"base_url": "http://x:1/v1", "roles": ["descriptions"]}
        for config in ({**start, "genai": {"mine": own}}, {**start, "objects": {"genai": {"enabled": True, "prompt": "Mine"}}}, {**start, "cameras": {"porch": {"objects": {"genai": {"enabled": True}}}}}, {**start, "genai": {"twoknock": {"roles": []}}}):
            self.ai.config = config; self.assertEqual(self.see()["frigate"], "other"); self.go("frigate", 409)
        self.assertEqual(self.ai.calls, []); self.ai.config = {**start, "genai": {"chat": {"roles": ["chat"]}}}; self.assertEqual(self.see()["frigate"], "empty")
        self.ai.probe = False; self.assertIn("can’t reach", self.go("frigate", 409)["error"]); self.assertEqual(len(self.ai.calls), 1)
        self.ai.probe, self.ai.mode = True, "refuses"; self.assertIn("did not accept", self.go("frigate", 409)["error"]); self.assertEqual([c[1] for c in self.ai.calls[1:]], ["/api/genai/probe", "/api/config/set"])

    def test_no_pillow(self):
        with mock.patch.object(connect.importlib.util, "find_spec", lambda name: None): self.assertIn("Pillow", self.go("connect", 409, address=self.ai.address, key="", model="tiny-vl")["error"])

    def test_damaged_file(self):
        for bad in ("{", "[]", '{"address": "http://8.8.8.8", "key": ""}', '{"address": "http://[", "key": "", "model": "x", "extra": {}}'):
            self.setup.file.write_text(bad); again = connect.Setup(self.n); again.start(); self.addCleanup(again.close); self.assertIsNone(again.kept)

    def test_full_disk(self):
        with mock.patch.object(connect.os, "replace", side_effect=OSError(28, "full")): self.assertIn("could not be saved", self.connect()["last"]["words"])
        self.assertEqual(self.see()["by"], "none")


class SettingsWin(unittest.TestCase):
    def test_settings_file_decides(self):
        for settings in ({"ALERT_AI": "1", "ALERT_DESCRIBE_URL": "http://127.0.0.1:1"}, {"ALERT_AI": "0"}):   # the second has no ALERT_DESCRIBE_URL
            n, _ = load(ALERT_PAGE="1", **settings); s = connect.Setup(n); s.start(); self.assertEqual(s.shown({}), {"by": "file"}); self.assertIsNone(s.child)
            with self.assertRaises(connect.Failed): s.connect("http://127.0.0.1", "", "x")


if __name__ == "__main__":
    unittest.main()
