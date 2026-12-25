"""執行:python -m unittest discover -s tools/lan"""
import http.client
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote

import lan_share as ls
import wifi_check as wc


class ShareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "share"
        self.root.mkdir()
        (Path(self.tmp.name) / "secret.txt").write_text("secret")
        self.srv = ls.Server(("127.0.0.1", 0), self.root, "123456")
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.cookie = {"Cookie": "lanshare=" + self.srv.token}

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        self.addCleanup(c.close)
        c.request(method, path, body, self.cookie if headers is None else headers)
        r = c.getresponse()
        return r.status, r.read(), r.headers

    def test_requires_login(self):
        (self.root / "a.txt").write_text("x")
        for path in ("/files/a.txt", "/api/files", "/speed"):
            self.assertEqual(self.req("GET", path, headers={})[0], 401)
        self.assertEqual(self.req("PUT", "/upload?name=b", b"x", {})[0], 401)
        self.assertFalse((self.root / "b").exists())

    def test_login_and_lockout(self):
        status, _, h = self.req("POST", "/login", "pin=123456", {})
        self.assertEqual(status, 303)
        self.assertIn(self.srv.token, h["Set-Cookie"])
        for _ in range(5):
            self.assertEqual(self.req("POST", "/login", "pin=0", {})[0], 401)
        self.assertEqual(self.req("POST", "/login", "pin=123456", {})[0], 429)

    def test_roundtrip_unicode_no_overwrite(self):
        a, b = os.urandom(3_000_001), b"second"
        url = "/upload?name=" + quote("照片 1.jpg")
        self.assertEqual(self.req("PUT", url, a)[0], 201)
        self.assertEqual(self.req("PUT", url, b)[0], 201)
        self.assertEqual(self.req("GET", "/files/" + quote("照片 1.jpg"))[1], a)
        self.assertEqual(self.req("GET", "/files/" + quote("照片 1 (1).jpg"))[1], b)

    def test_traversal(self):
        for p in ("..%2Fsecret.txt", "../secret.txt", "..%5Csecret.txt", "", ".."):
            self.assertEqual(self.req("GET", "/files/" + p)[0], 404)
        self.req("PUT", "/upload?name=..%2F..%2Fevil", b"x")
        self.assertEqual([p.name for p in self.root.iterdir()], ["evil"])

    def test_range(self):
        (self.root / "v").write_bytes(b"0123456789")
        status, body, h = self.req("GET", "/files/v", headers={**self.cookie, "Range": "bytes=2-4"})
        self.assertEqual((status, body, h["Content-Range"]), (206, b"234", "bytes 2-4/10"))
        self.assertEqual(self.req("GET", "/files/v", headers={**self.cookie, "Range": "bytes=50-"})[0], 416)

    def test_interrupted_upload_leaves_nothing(self):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port)
        c.putrequest("PUT", "/upload?name=x")
        c.putheader("Cookie", self.cookie["Cookie"])
        c.putheader("Content-Length", "100")
        c.endheaders(b"short")
        c.close()
        time.sleep(0.5)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_safe_name(self):
        for bad in ("", "..", "CON", "a:b", "x" * 500, "." + "長" * 300):
            n = ls.safe_name(bad)
            self.assertTrue(n and len(n.encode()) <= 200 and ":" not in n and n.upper() != "CON")


class WifiTest(unittest.TestCase):
    def test_windows(self):
        for ch, rx, tx in (("Channel", "Receive rate (Mbps)", "Transmit rate (Mbps)"),
                           ("通道", "接收速率 (Mbps)", "傳輸速率 (Mbps)")):
            got = wc.parse_windows(f"  SSID : Home\n  BSSID : aa:bb:cc:dd:ee:ff\n  X : 802.11n\n"
                                   f"  {ch} : 3\n  {rx} : 144.4\n  {tx} : 72\n  S : 45%\n")
            self.assertEqual(got, {"ssid": "Home", "phy": "802.11n", "channel": 3,
                                   "rate": 72.0, "signal": 45})

    def test_macos(self):
        got = wc.parse_macos("Current Network Information:\n  Home:\n    PHY Mode: 802.11ax\n"
                             "    Channel: 149 (5GHz, 80MHz)\n    Signal / Noise: -60 dBm / -90 dBm\n"
                             "    Transmit Rate: 866\nOther Local Wi-Fi Networks:\n  B:\n Channel: 1\n")
        self.assertEqual(got, {"ssid": "Home", "phy": "802.11ax", "channel": 149, "band": "5",
                               "width": 80, "signal": 80, "rate": 866.0})

    def test_linux(self):
        got = wc.parse_linux("no:1:2412 MHz:54 Mbit/s:30:X\nyes:36:5180 MHz:540 Mbit/s:82:Home")
        self.assertEqual((got["band"], got["channel"], got["rate"]), ("5", 36, 540.0))

    def test_ping_ignores_summary(self):
        self.assertEqual(wc.parse_ping("Reply from 1.1.1.1: bytes=32 time=4ms TTL=57\n"
                                       "回覆自 1.1.1.1: 位元組=32 時間<1ms TTL=57\n"
                                       "Minimum = 1ms, Maximum = 4ms"), [4.0, 1.0])

    def test_advice(self):
        tips = "".join(wc.advise({"band": "2.4", "channel": 3, "signal": 40}, [1, 1, 6], None, None, None))
        self.assertIn("5 GHz", tips)
        self.assertIn("干擾最少的頻道是 11", tips)


if __name__ == "__main__":
    unittest.main()
