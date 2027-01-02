"""Tests of the launcher page and of what its choices do to the alerts. Fake Frigate and Pushover; nothing leaves this machine."""
import base64
import http.client
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_alerts import ROOT, World, load
import common
import launcher


def chosen(**levels):
    return {"wait": 20, "levels": {"driveway": levels} if levels else {}}


class WhatIsLoud(unittest.TestCase):
    def go(self, choices, text_at=None, until=400, **settings):
        w = World(**settings); w.item("a"); w.text = lambda s, e: "A person walks." if text_at and s >= text_at else None
        with open(Path(w.dir) / "choices.json", "w") as f:
            json.dump(choices, f)
        return [("loud" if p >= 0 else "silent", "AI" if ai else "plain") for _, p, ai in w.run(until)], w

    def test_every_combination(self):
        s, l, ai, plain = "silent", "loud", "AI", "plain"
        for first, second, on_time, late, never in (
                (s, l, [(s, plain), (l, ai)], [(s, plain), (l, plain), (s, ai)], [(s, plain), (l, plain)]),
                (s, s, [(s, plain), (s, ai)], [(s, plain), (s, ai)], [(s, plain)]),
                (s, "off", [(s, plain)], [(s, plain)], [(s, plain)]),
                (l, l, [(l, plain), (l, ai)], [(l, plain), (l, ai)], [(l, plain)]),
                (l, s, [(l, plain), (s, ai)], [(l, plain), (s, ai)], [(l, plain)]),
                (l, "off", [(l, plain)], [(l, plain)], [(l, plain)]),
                ("off", l, [(l, ai)], [(l, plain), (s, ai)], [(l, plain)]),
                ("off", s, [(s, ai)], [(s, plain), (s, ai)], [(s, plain)]),
                ("off", "off", [], [], [])):
            for at, want in ((8, on_time), (60, late), (None, never)):
                self.assertEqual(self.go(chosen(first=first, ai=second), at)[0], want, (first, second, at))

    def test_all_cameras_and_one_of_its_own(self):
        both = {"levels": {"*": {"first": "off", "ai": "off"}, "driveway": {"ai": "loud"}}}
        self.assertEqual(self.go(both, 8)[0], [("loud", "AI")])

    def test_the_wait_comes_from_the_page(self):
        _, w = self.go(chosen()); self.assertTrue(20 <= w.sent[1][0] <= 22, w.sent)

    def test_quiet_hours_from_the_page_win(self):   # the clock starts at 08:00 UTC
        self.assertEqual(self.go({"quiet": "07:00-09:00"}, 8)[0], [("silent", "plain"), ("silent", "AI")])
        self.assertEqual(self.go({"quiet": ""}, 8, ALERT_QUIET_HOURS="07:00-09:00")[0], [("silent", "plain"), ("loud", "AI")])

    def test_without_ai(self):
        for choice, want in (({}, ["loud"]), ({"first": "silent"}, ["silent"]), ({"first": "off"}, []), ({"first": "off", "ai": "loud"}, [])):
            self.assertEqual([p for p, _ in self.go(chosen(**choice), ALERT_AI="0")[0]], want)

    def test_damaged_choices_mean_normal(self):
        for bad in ([], "x", {"wait": True, "quiet": "9-10", "levels": {"driveway": {"first": ["off"], "ai": "x"}, "*": 4}}):
            self.assertEqual(self.go(bad, 8)[0], [("silent", "plain"), ("loud", "AI")])


class Page(unittest.TestCase):
    def setUp(self, **settings):
        self.n, self.dir = load(ALERT_PAGE="1", ALERT_PAGE_PORT="1", **settings)
        self.n.PAGE_PORT, self.n.MUTED = 0, {"garage"}
        self.frigate = True
        def get(path, timeout=10):
            if not self.frigate:
                raise OSError("down")
            return {"cameras": {"porch": {}, "garage": {}}}
        self.n.get = get
        self.server = launcher.start(self.n); self.port = self.server.server_port
        self.addCleanup(self.server.server_close); self.addCleanup(self.server.shutdown)

    def call(self, method="GET", path="/choices", body=None, host=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5); host = host or f"127.0.0.1:{self.port}"
        base = {"Host": host}
        if method == "POST":
            base.update({"Origin": "http://" + host, "Content-Type": "application/json"}); body = body if isinstance(body, bytes) else json.dumps(body).encode()
        base.update({k.replace("_", "-"): v for k, v in headers.items()})
        c.request(method, path, body, {k: v for k, v in base.items() if v is not None}); r = c.getresponse(); data = r.read(); c.close()
        return r.status, json.loads(data) if r.getheader("Content-Type") == "application/json" else data

    def test_choose_and_keep(self):
        code, d = self.call("POST", body={"camera": "porch", "kind": "first", "level": "loud"}); self.assertEqual(code, 200)
        self.assertEqual({c["id"]: c["levels"]["first"] for c in d["cameras"]}, {"porch": "loud", "garage": "silent"})
        self.assertEqual(self.call("POST", body={"wait": 30})[1]["wait"], 30); self.assertEqual(self.call("POST", body={"quiet": "22:00-07:00"})[1]["quiet"], "22:00-07:00")
        again, _ = load(self.dir); again.load_choices()
        self.assertEqual((again.level("porch", "first"), again.level("garage", "first"), again.ai_wait()), ("loud", "silent", 30))
        code, d = self.call("POST", body={"camera": "*", "kind": "first", "level": "off"})
        self.assertEqual({c["levels"]["first"] for c in d["cameras"]}, {"off"}); self.assertEqual(self.n.level("added_later", "first"), "off")

    def test_odd_changes_change_nothing(self):
        for bad in ([], {}, None, {"wait": 5}, {"wait": True}, {"wait": "30"}, {"quiet": "9-10"}, {"quiet": "07:00-07:00"}, {"quiet": None}, {"wait": 30, "quiet": ""}, {"levels": {}},
                    {"camera": "porch", "kind": "first", "level": "blast"}, {"camera": "porch", "kind": [], "level": "loud"}, {"camera": "nowhere", "kind": "first", "level": "loud"},
                    {"camera": ["porch"], "kind": "first", "level": "loud"}, b"{", b"[" * 1000):
            self.assertEqual(self.call("POST", body=bad)[0], 400, bad)
        self.assertEqual(self.call("POST", body=b" " * 2000)[0], 400)
        self.assertFalse(os.path.exists(Path(self.dir) / "choices.json"))

    def test_other_websites_cannot_use_it(self):
        good = {"camera": "*", "kind": "first", "level": "off"}
        for headers in ({"Origin": "http://evil.example"}, {"Origin": None}, {"Origin": "null"}, {"Sec_Fetch_Site": "cross-site"}):
            self.assertEqual(self.call("POST", body=good, **headers)[0], 403, headers)
        self.assertEqual(self.call("POST", body=good, Content_Type="text/plain")[0], 400)
        self.assertEqual(self.call(host=f"evil.example:{self.port}")[0], 403); self.assertEqual(self.call("POST", body=good, host="evil.example")[0], 403)
        self.assertEqual(self.call(host=f"localhost:{self.port}")[0], 200)

    def test_page_and_unknown_paths(self):
        code, html = self.call(path="/"); self.assertEqual(code, 200); self.assertIn(b"TwoKnock", html)
        for path in ("/common.py", "/../settings.env", "/choices.json"):
            self.assertEqual(self.call(path=path)[0], 404)

    def test_frigate_down(self):
        self.frigate = False; self.assertFalse(self.call()[1]["frigate"])
        self.assertEqual(self.call("POST", body={"camera": "porch", "kind": "ai", "level": "off"})[0], 503)
        self.assertEqual(self.call("POST", body={"camera": "*", "kind": "ai", "level": "off"})[0], 200)

    def test_full_disk(self):
        real = os.replace
        def full(a, b): raise OSError(28, "full")
        os.replace = full
        try: self.assertEqual(self.call("POST", body={"wait": 30})[0], 500)
        finally: os.replace = real
        self.assertEqual(self.n.ai_wait(), 90)

    def test_busy_port_does_not_stop_alerts(self):
        self.n.PAGE_PORT = self.port; self.assertIsNone(launcher.start(self.n))


class PageWithKey(Page):
    KEY = "a-long-password"
    def setUp(self): super().setUp(ALERT_PAGE_KEY=self.KEY)

    def call(self, *a, key=KEY, **headers):
        if key: headers["Authorization"] = "Basic " + base64.b64encode(f"me:{key}".encode()).decode()
        return super().call(*a, **headers)

    def test_other_websites_cannot_use_it(self):   # other names are fine with a key: it has to be typed in for each
        self.assertEqual(self.call("POST", body={"wait": 30}, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.call(host="alerts.example")[0], 200)

    def test_key(self):
        for key in (None, "wrong", self.KEY + "x", "ü"): self.assertEqual(self.call(key=key)[0], 401)
        self.assertEqual(super().call(Authorization="Basic ???")[0], 401); self.assertEqual(super().call(Authorization="Bearer " + self.KEY)[0], 401)


class Settings(unittest.TestCase):
    def test_no_open_page_without_a_key(self):
        for bad in ({"ALERT_PAGE_HOST": "0.0.0.0"}, {"ALERT_PAGE_KEY": "short"}):
            with self.assertRaises(SystemExit): load(ALERT_PAGE="1", **bad)
        load(ALERT_PAGE="1", ALERT_PAGE_HOST="0.0.0.0", ALERT_PAGE_KEY="a-long-password")


if __name__ == "__main__":
    unittest.main()
