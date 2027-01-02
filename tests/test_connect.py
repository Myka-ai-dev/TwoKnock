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
import common
import connect
import network


# What a real Frigate 0.18.4 wrote after the button was pressed.
SAVED = """genai:
  twoknock:
    provider: openai
    base_url: %s
    api_key: none
    model: twoknock
    roles:
      - descriptions
objects:
  genai:
    enabled: true
    objects:
      - person
    prompt: twoknock event {id}
    send_triggers:
      tracked_object_end: false
      after_significant_updates: 4
"""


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
        self.raw, self.more, self.config, self.calls, self.probe = "mqtt:\n  enabled: false\n# genai: later\n", {}, {"cameras": {"porch": {}}, "genai": {}, "objects": {"genai": {"enabled": False}}}, [], True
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
                    if self.path == "/api/config/set": me.raw += SAVED % body["config_data"]["genai"]["twoknock"]["base_url"]
                    if me.mode == "answer lost": return self.close_connection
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
        self.setup = self.server.setup; self.addCleanup(self.setup.close); self.n.get = lambda path, timeout=10: self.ai.raw if path.endswith("/raw") else self.ai.config

    test_choose_and_keep = test_odd_changes_change_nothing = test_page_and_unknown_paths = test_frigate_down = test_full_disk = test_busy_port_does_not_stop_alerts = None

    def go(self, step, want=200, **d):
        code, said = self.call("POST", "/ai/" + step, d); self.assertEqual(code, want, said); return said
    def see(self): return self.call(path="/ai")[1]
    def connect(self, model="tiny-vl", key=""):
        self.number = self.go("connect", address=self.ai.address, key=key, model=model)["attempt"]; self.assertTrue(until(lambda: not self.setup.trying)); return self.see()

    def describe(self):
        """What Frigate sends for one event."""
        import urllib.request
        body = {"messages": [{"role": "user", "content": [{"type": "text", "text": "twoknock event 1800000000.0-abc"}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(picture(320, 320)).decode()}}]}]}
        r = urllib.request.Request(f"http://127.0.0.1:{self.port_of_describe}/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
        return json.loads(network.OPENER.open(r, timeout=20).read())["choices"][0]["message"]["content"]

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
        self.assertTrue(until(lambda: self.ai.asked)); self.go("cancel", id="999"); self.assertEqual(self.see()["trying"], "tiny-vl")
        self.assertEqual(self.go("cancel", id="1"), {"by": "none"}); self.ai.hold.set(); time.sleep(.5); self.assertEqual(self.see(), {"by": "none"}); self.assertFalse(self.setup.file.exists())
        self.connect(); self.assertEqual(self.see()["last"]["id"], "2"); self.assertEqual(self.go("cancel", id="2")["model"], "tiny-vl")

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
        for address, fine in (("127.0.0.1", 1), ("192.168.1.4", 1), ("100.100.1.1", 1), ("::1", 1), ("fd00::1", 1), ("::ffff:8.8.8.8", 0), ("1.1.1.1", 0), ("2606:4700::1", 0), ("fe80::1%eth0", 0)): self.assertEqual(network.at_home(address), bool(fine), address)

    def test_odd_requests(self):
        for path, body in (("/ai/find", {"a": 1}), ("/ai/find", []), ("/ai/look", {"address": 1, "key": ""}), ("/ai/look", {"address": "x"}), ("/ai/connect", {}), ("/ai/cancel", {}), ("/ai/nothing", {}), ("/ai", {})): self.assertEqual(self.call("POST", path, body)[0], 400, path)
        for path in ("/ai/find", "/ai/frigate", "/ai/forget"): self.assertEqual(self.call("POST", path, {}, Origin="http://evil.example")[0], 403)

    def test_frigate_is_left_alone(self):
        self.go("frigate", 409); self.connect(); self.assertTrue(until(lambda: self.setup.up)); start = self.ai.config
        own = {"base_url": "http://x:1/v1", "roles": ["descriptions"]}
        for config in ({**start, "genai": {"mine": own}}, {**start, "objects": {"genai": {"enabled": True, "prompt": "Mine"}}}, {**start, "cameras": {"porch": {"objects": {"genai": {"enabled": True}}}}}, {**start, "genai": {"twoknock": {"roles": []}}}):
            self.ai.config = config; self.assertEqual(self.see()["frigate"], "other"); self.go("frigate", 409)
        self.assertEqual({c[1] for c in self.ai.calls}, {"/api/genai/probe"}); self.ai.config = {**start, "genai": {"chat": {"roles": ["chat"]}}}; self.assertEqual(self.see()["frigate"], "other")
        self.ai.config, plain = start, self.ai.raw
        for more in ("objects:\n  genai:\n    enabled: false\n    prompt: Mine\n", "review: {genai: {enabled: true}}\n", "x:\n  # prompt: twoknock event {id}\n  genai:\n"):
            self.ai.raw = plain + more; self.assertEqual(self.see()["frigate"], "other"); self.go("frigate", 409)
        self.ai.raw = ""; self.assertEqual(self.see()["frigate"], "down"); self.go("frigate", 409); self.assertEqual({c[1] for c in self.ai.calls}, {"/api/genai/probe"})
        self.ai.raw = plain; self.ai.calls.clear(); self.assertEqual(self.see()["frigate"], "empty")
        self.ai.probe = False; self.assertIn("can’t reach", self.go("frigate", 409)["error"]); self.assertEqual(len(self.ai.calls), 1)
        self.ai.probe, self.ai.mode = True, "refuses"; self.assertIn("did not accept", self.go("frigate", 409)["error"]); self.assertEqual([c[1] for c in self.ai.calls[1:]], ["/api/genai/probe", "/api/config/set"])

    def test_frigate_saved_it_but_its_answer_got_lost(self):
        self.connect(); self.assertTrue(until(lambda: self.setup.up)); self.ai.mode = "answer lost"
        with mock.patch.object(self.setup, "tell_frigate", side_effect=lambda m, path, body, real=self.setup.tell_frigate: True if "probe" in path else real(m, path, body)): self.go("frigate")
        self.assertEqual(self.see()["frigate"], "restarting"); self.setup.restarted = 0; self.assertEqual(self.see()["frigate"], "saved"); self.ai.mode = "sees"; self.ai.calls.clear()
        self.go("frigate"); self.assertEqual([c[1] for c in self.ai.calls], ["/api/genai/probe", "/api/restart"])

    def test_a_helper_that_is_down_makes_alerts_louder(self):
        self.ai.config["cameras"]["garage"] = {}; self.connect(); self.assertTrue(until(lambda: self.setup.up)); self.call("POST", body={"camera": "porch", "kind": "first", "level": "off"}); self.describe(); self.assertTrue(until(lambda: self.n.AI))
        self.assertEqual(self.n.sounds("porch"), ("off", "off", True)); self.assertEqual(self.n.sounds("garage"), ("silent", "loud", True))   # a camera that was off stays off
        self.call("POST", body={"camera": "garage", "kind": "first", "level": "off"}); self.assertEqual(self.n.sounds("garage"), ("off", "loud", True))
        with mock.patch.object(self.setup, "health", lambda: None): self.assertTrue(until(lambda: self.n.AI_DOWN)); self.assertEqual(self.n.sounds("garage"), ("loud", "loud", False)); self.assertEqual(self.n.sounds("porch"), ("off", "off", False))
        self.assertTrue(until(lambda: self.n.AI)); self.go("forget"); self.assertEqual((self.n.sounds("garage"), self.n.sounds("porch")), (("loud", "loud", False), ("off", "off", False)))

    def test_other_changes_keep_the_choices_of_a_pair(self):
        pair = {"pair": True, "levels": {"porch": {"first": "off", "ai": "loud"}}}; self.n.CHOICES["now"] = pair; self.call("POST", body={"quiet": "22:00-07:00"}); self.assertEqual(self.n.CHOICES["now"], {**pair, "quiet": "22:00-07:00"})

    def test_names_that_lead_elsewhere(self):
        import network, urllib.request
        with mock.patch.object(network, "at_home", lambda ip: False):
            self.assertIn("on the internet", self.go("look", 409, address=self.ai.address, key="")["error"])
            with self.assertRaises(OSError): network.HOME_OPENER.open(self.ai.address + "/v1/models", timeout=3)
        self.ai.mode = "moved"
        with self.assertRaises(OSError): network.OPENER.open(self.ai.address + "/v1/models", timeout=3)

    def test_no_pillow(self):
        with mock.patch.object(connect.importlib.util, "find_spec", lambda name: None): self.assertIn("Pillow", self.go("connect", 409, address=self.ai.address, key="", model="tiny-vl")["error"])

    def test_damaged_file(self):
        for bad in ("{", "[]", '{"address": "http://8.8.8.8", "key": ""}', '{"address": "http://[", "key": "", "model": "x", "extra": {}}'):
            self.setup.file.write_text(bad); again = connect.Setup(self.n); again.start(); self.addCleanup(again.close); self.assertIsNone(again.kept)

    def test_full_disk(self):
        with mock.patch.object(connect.os, "replace", side_effect=OSError(28, "full")): self.assertIn("could not be saved", self.connect()["last"]["words"])
        self.assertEqual(self.see()["by"], "none")


class SettingsWin(unittest.TestCase):
    def test_settings_that_do_not_fit_together(self):
        for more, fine in (({}, 1), ({"DESCRIBE_HOST": "0.0.0.0", "DESCRIBE_KEY": "k" * 24}, 1), ({"DESCRIBE_HOST": "0.0.0.0"}, 0), ({"DESCRIBE_HOST": "192.168.1.5", "DESCRIBE_KEY": "k" * 24}, 0), ({"DESCRIBE_KEY": "short"}, 0), ({"DESCRIBE_PORT": "7"}, 0),
                           ({"DESCRIBE_HOST": "192.168.1.5", "DESCRIBE_KEY": "k" * 24, "ALERT_DESCRIBE_URL": "http://192.168.1.5:11436"}, 1)):
            n, _ = load(**{"ALERT_PAGE": "1", "ALERT_AI": "0", "ALERT_DESCRIBE_URL": "http://127.0.0.1:11436", **more})
            with mock.patch.dict(os.environ, more): self.assertEqual(not connect.Setup(n).trouble(), bool(fine), more)

    def test_what_counts_as_set_up(self):
        n, _ = load(ALERT_PAGE="1", ALERT_AI="0", ALERT_DESCRIBE_URL="http://127.0.0.1:11436"); s, good = connect.Setup(n), SAVED % "http://127.0.0.1:11436/v1"
        self.assertTrue(s.has_ours("mqtt:\n  enabled: false\n" + good + "version: 1\n"))
        for a, b in (("enabled: true", "enabled: false"), ("- person", "- car"), ("    prompt", "    # prompt"), ("11436", "1"), ("- descriptions", "- chat"), ("objects:\n  genai", "other:\n  genai")): self.assertFalse(s.has_ours(good.replace(a, b, 1)), b)
        self.assertFalse(s.has_ours(""))

    def test_settings_file_decides(self):
        for settings in ({"ALERT_AI": "1", "ALERT_DESCRIBE_URL": "http://127.0.0.1:1"}, {"ALERT_AI": "0"}):   # the second has no ALERT_DESCRIBE_URL
            n, _ = load(ALERT_PAGE="1", **settings); s = connect.Setup(n); s.start(); self.assertEqual(s.shown({}), {"by": "file"}); self.assertIsNone(s.child)
            before = n.AI
            for step in (lambda: s.connect("http://127.0.0.1", "", "x"), s.forget, lambda: s.cancel("1"), s.set_frigate): self.assertRaises(connect.Failed, step)
            self.assertEqual(n.AI, before)

    def test_a_bad_describe_key_only_matters_to_the_ai(self):
        n, _ = load(ALERT_PAGE="1", ALERT_AI="0", ALERT_DESCRIBE_URL="http://127.0.0.1:1", DESCRIBE_KEY_FILE="/nowhere"); s = connect.Setup(n)
        with self.assertRaisesRegex(connect.Failed, "DESCRIBE_KEY_FILE"): s.connect("http://127.0.0.1", "", "x")
        with self.assertRaises(SystemExit): load(ALERT_AI="1", ALERT_DESCRIBE_URL="http://127.0.0.1:1", DESCRIBE_KEY_FILE="/nowhere")


class Sounds(unittest.TestCase):
    """What comes out of the phone when the AI comes and goes during an alert."""
    def go(self, choices, change, at=5, down=False, text=None):
        from test_alerts import World
        w = World(ALERT_AI="0"); w.item("a"); w.text = lambda s, e: text
        (Path(w.dir) / "choices.json").write_text(json.dumps({"pair": True, "levels": choices})); n = w.n; n.MANAGED = n.AI = True
        real = n.process_followups
        def step(*a):
            if w.s() >= at: n.AI, n.AI_DOWN = change, down
            return real(*a)
        n.process_followups = step; return [("loud" if p >= 0 else "silent", ai) for _, p, ai in w.run(400)]

    def test_it_goes_away_during_an_alert(self):
        for choices, want in (({}, ["silent", "loud"]), ({"*": {"first": "off"}}, ["loud"]), ({"*": {"first": "off", "ai": "off"}}, []), ({"*": {"first": "silent", "ai": "silent"}}, ["silent"])):
            self.assertEqual([p for p, _ in self.go(choices, False, down=True)], want, choices)

    def test_the_sound_moves_to_the_other_notice(self):
        from test_alerts import World
        w = World(); w.item("a"); (Path(w.dir) / "choices.json").write_text(json.dumps({"levels": {"*": {"first": "off", "ai": "loud"}}})); real = w.n.process_followups
        def step(*a):
            if w.s() >= 5: w.n.CHOICES["now"] = {"levels": {"*": {"first": "loud", "ai": "off"}}}
            return real(*a)
        w.n.process_followups = step; self.assertEqual([p >= 0 for _, p, _ in w.run(400)], [True])

    def test_the_sound_moves_after_the_silent_notice(self):
        from test_alerts import World
        for second in ("off", "silent"):
            w = World(); w.item("a"); real = w.n.process_followups
            def step(*a):
                if w.s() >= 5: w.n.CHOICES["now"] = {"levels": {"*": {"first": "loud", "ai": second}}}
                return real(*a)
            w.n.process_followups = step; self.assertEqual([p >= 0 for _, p, _ in w.run(400)], [False, True], second)

    def test_choices_for_a_pair_without_the_ai(self):
        """Also when the page is off by now, or what was connected can't be read."""
        from test_alerts import World
        for levels, want in (({"first": "silent", "ai": "loud"}, ["loud"]), ({"first": "off"}, ["loud"]), ({"first": "silent", "ai": "silent"}, ["silent"]), ({"first": "off", "ai": "off"}, [])):
            w = World(ALERT_AI="0"); w.item("a"); (Path(w.dir) / "choices.json").write_text(json.dumps({"pair": True, "levels": {"*": levels}})); self.assertEqual(["loud" if p >= 0 else "silent" for _, p, _ in w.run(400)], want)

    def test_old_choices_when_the_ai_starts(self):
        n, _ = load(ALERT_AI="0"); n.CHOICES["now"] = {"levels": {"a": {"first": "loud", "ai": "off"}, "b": {"first": "silent"}, "c": {"first": "off"}, "d": {"ai": "off"}}}; n.MANAGED = n.AI = True
        self.assertEqual([n.sounds(c)[:2] for c in "abcd"], [("silent", "loud"), ("silent", "silent"), ("off", "off"), ("silent", "loud")])
        n.AI, n.AI_DOWN = False, False; self.assertEqual([n.sounds(c)[0] for c in "abcd"], ["loud", "silent", "off", "loud"])

    def test_begins_and_ends(self):
        for first in common.LEVELS:
            rows = common.for_pair({"*": {"first": first, "offline": "off"}, "porch": {"online": "off"}}); self.assertEqual(rows["*"]["ai"], first); self.assertEqual(rows["*"]["offline"], "off")
            self.assertEqual(common.for_one(rows)["*"], {"first": first, "offline": "off"})
        self.assertEqual(common.for_one({"*": {"first": "off"}, "porch": {"ai": "silent"}, "gate": {"online": "off"}}), {"*": {"first": "loud"}, "porch": {"first": "silent"}, "gate": {"online": "off"}})


if __name__ == "__main__":
    unittest.main()
