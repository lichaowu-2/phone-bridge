import concurrent.futures
import errno
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import bridge
import forwarding
from bridge import API, LOGIN, ROOT, bind, rotate, token
from phone_bridge import Client


class Website(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.last = dict(self.headers)
        body = b"asset"
        code = 200
        origin = "http://localhost:%s" % self.server.server_port
        if self.path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"data: one\n\n")
            self.server.release.wait(8)
            return
        if self.path == "/slow":
            time.sleep(1.5)
        if self.path == "/":
            body = ('<img src="/image"><script src="%s/js"></script>' % origin).encode()
            body += getattr(self.server, "extra", b"")
        elif self.path == "/error":
            code, body = 500, b"details"
        elif self.path == "/jump":
            code = 302
        elif self.path == "/big":
            body = b"a" * 65560 + origin.encode() + b"/ok"
        elif self.path == "/range" and self.headers.get("Range") == "bytes=1-2":
            code, body = 206, b"ss"
        elif self.path not in ("/image", "/js", "/slow"):
            code = 404
        self.send_response(code)
        if code == 302:
            self.send_header("Location", origin + "/page")
        if code == 206:
            self.send_header("Content-Range", "bytes 1-2/5")
        self.send_header("Set-Cookie", "phone_bridge_8770=evil")
        self.send_header("Set-Cookie", "other=ok")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "text/html" if self.path in ("/", "/big") else "text/plain")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_HEAD = do_GET

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(201)
        self.end_headers()
        self.wfile.write(body + self.headers.get("Origin", "").encode())


def start(server):
    thread = threading.Thread(target=server.serve_forever, args=(0.03,), daemon=True)
    thread.start()
    return server


def stop(server):
    server.shutdown()
    server.server_close()


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.web = start(ThreadingHTTPServer(("127.0.0.1", 0), Website))
        self.addCleanup(stop, self.web)
        self.target = f"http://127.0.0.1:{self.web.server_port}"
        self.open_bridge()

    def open_bridge(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.host = f"127.0.0.1:{self.port}"
        self.configure(port=self.port, target=self.target)
        rotate(self.home)
        self.server = start(bind(self.home))
        self.addCleanup(stop, self.server)
        self.s = self.server.state
        self.client = Client(self.home)
        self.auth = {"Authorization": "Bearer " + token(self.home)}

    def configure(self, **kwargs):
        (self.home / "config.json").write_text(json.dumps(kwargs), "utf8")

    def req(self, path, body=None, headers=None, method=None, length=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=32)
        try:
            conn.request(method or ("POST" if body is not None else "GET"), path, body,
                         self.auth if headers is None else headers)
            with conn.getresponse() as r:
                return r.status, r.headers, r.read(length)
        finally:
            conn.close()

    def login(self):
        code, headers, _ = self.req(LOGIN, "token=" + token(self.home), {})
        self.assertEqual(code, 200)
        raw = headers["Set-Cookie"]
        for part in ("HttpOnly", "SameSite=Strict", "Max-Age=2592000", str(self.port)):
            self.assertTrue(part in raw)
        self.assertFalse(token(self.home) in raw)
        return {"Cookie": raw.split(";")[0]}

    def cli(self, *args, success=True):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "phone_bridge.py"), *args],
                                env=dict(os.environ, PHONE_BRIDGE_HOME=str(self.home)),
                                capture_output=True, timeout=12)
        data = result.stdout + result.stderr
        self.assertFalse(self.auth["Authorization"][7:].encode() in data)
        self.assertFalse(token(self.home).encode() in data)
        self.assertEqual(result.returncode == 0, success)
        return data

    def next_item(self, after, headers=None):
        code, h, data = self.req(API + "next?after=" + str(after), headers=headers)
        self.assertEqual(code, 200)
        self.assertEqual(h["Cache-Control"], "no-store")
        return json.loads(data, parse_constant=self.fail)  # Browsers reject NaN and Infinity.

    def test_01_token_and_config(self):
        self.assertEqual(self.s.cfg["listen"], "127.0.0.1")
        self.assertEqual(self.s.cfg["retain"], 60)
        p = self.home / "token.txt"
        p.unlink()
        for val in (None, "", "  ", "x" * 15):
            if val is not None:
                p.write_text(val, "utf8")
            with self.assertRaisesRegex(ValueError, "token"):
                bind(self.home)
        rotate(self.home, True)
        self.configure(listen="0.0.0.0")
        with self.assertRaisesRegex(ValueError, "allowed_hosts"):
            bind(self.home)

    def test_02_auth(self):
        self.assertEqual(self.req(LOGIN, headers={})[0], 200)
        for path in ("/", "/image", "/_phone/", API + "audio/1", API + "next?after=-1", "/missing"):
            self.assertEqual(self.req(path, headers={})[0], 401)
        cookie = self.login()
        for i in range(5):
            self.assertEqual(self.req(LOGIN, "token=x", {"X-Forwarded-For": str(i)})[0], 401)
        self.assertEqual(self.req(LOGIN, "token=x", {})[0], 429)
        self.assertEqual(self.s.login("127.0.0.2", token(self.home))[0], 200)
        self.assertEqual(self.req("/_phone/", headers=cookie)[0], 200)
        start_time = time.monotonic()
        self.assertEqual(self.req("/", headers={"Authorization": "Bearer bad"})[0], 401)
        self.assertGreaterEqual(time.monotonic() - start_time, .98)
        self.assertTrue(self.client.send("ok"))

    def test_03_logout(self):
        cookie = self.login()
        self.assertFalse(cookie["Cookie"].split("=")[1] in self.s.sessions.read_text("utf8"))
        self.cli("logout-all")
        self.assertEqual(self.req("/", headers=cookie)[0], 401)
        cookie = self.login()
        self.cli("token", "--new")
        self.assertEqual(self.req("/", headers=cookie)[0], 401)
        self.assertTrue(self.client.send("new"))

    def test_04_headers(self):
        self.assertEqual(self.req("/", headers=dict(self.auth, Host="other"))[0], 403)
        self.assertEqual(self.req(LOGIN, "token=x", {"Origin": "http://other"})[0], 403)
        self.assertEqual(self.req(API + "send", b"", dict(self.auth, Origin="null"))[0], 403)

    def test_05_send(self):
        self.assertEqual(self.req(API + "send", "{}", self.login())[0], 401)
        self.assertTrue(self.client.send("ok"))
        self.assertEqual(self.req(API + "send", json.dumps({"text": "a"*2001}),
                                  dict(self.auth, **{"Content-Type": "application/json"}))[0], 413)

    def test_06_concurrent(self):
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            ids = list(pool.map(lambda i: int(self.cli("send", "--text", str(i))), range(10)))
        self.assertEqual(len(set(ids)), 10)
        previous = 0
        for n in sorted(ids):
            item = self.next_item(previous)
            self.assertEqual((item["id"], item["text"]), (n, str(ids.index(n))))
            previous = n

    def test_07_poll(self):
        self.assertEqual(self.next_item(-1), {"id": None, "latest": 0})
        n = self.client.send("past")
        self.assertEqual(self.next_item(-1), {"id": None, "latest": n})
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.next_item, n)
            time.sleep(.2)
            new = self.client.send("future")
            self.assertEqual(future.result(timeout=3)["id"], new)
        before = time.monotonic()
        self.assertEqual(self.next_item(new), {"id": None, "missed": False})
        self.assertTrue(24.8 <= time.monotonic() - before < 30)

    def test_08_retention(self):
        ids = [self.s.push(text=str(i)) for i in range(62)]
        self.assertTrue(self.next_item(ids[0])["missed"])
        self.assertFalse(self.next_item(ids[1])["missed"])
        self.assertEqual(len(list(self.s.inbox.glob("*.json"))), 60)
        stop(self.server)
        for p in self.s.inbox.glob("*.json"):
            p.unlink()
        server = start(bind(self.home))
        self.addCleanup(stop, server)
        self.assertGreater(self.client.send("again"), ids[-1])
        self.assertTrue(self.next_item(ids[-2])["missed"])

    def upload(self, title):
        code, _, data = self.req(API + "send?title=" + quote(title), b"0123456789",
                                 dict(self.auth, **{"Content-Type": "audio/mpeg"}))
        self.assertEqual(code, 200)
        return json.loads(data)["id"]

    def test_09_unicode(self):
        text = "中文测试 👋"
        n = self.client.send(text)
        self.assertEqual(self.next_item(0)["text"], text)
        m = self.upload(text)
        self.assertEqual(self.next_item(n)["title"], text)
        self.upload("x\r\nX-Test: evil")
        item = self.next_item(m)
        self.assertEqual(item["title"], "")
        self.assertNotIn("X-Test", self.req(item["url"])[1])

    def test_10_relay(self):
        self.assertIn(b'src="/js"', self.req("/")[2])
        for url in ("/js", "/image"):
            self.assertEqual(self.req(url)[2], b"asset")
        self.assertEqual(self.req("/jump")[1]["Location"], "/page")
        self.assertEqual(self.req("/big")[2], b"a"*65560 + b"/ok")
        self.assertEqual(self.req("/", "x")[0], 403)
        self.s.cfg["allow_submit"] = True
        headers = dict(self.auth, Origin="http://" + self.host)
        code, _, body = self.req("/", "x", headers)
        self.assertEqual((code, body), (201, b"x" + self.target.encode()))
        self.assertEqual(self.req("/", "x", dict(headers, Origin="http://other"))[0], 403)
        code, h, data = self.req("/range", headers=dict(self.auth, Range="bytes=1-2"))
        self.assertEqual((code, h["Content-Range"], data), (206, "bytes 1-2/5", b"ss"))

    def test_11_isolation(self):
        cookie = self.login()["Cookie"] + "; phone_bridge_9999=test; site=yes"
        code, h, _ = self.req("/", headers=dict(self.auth, Cookie=cookie))
        self.assertEqual(code, 200)
        self.assertEqual(h.get_all("Set-Cookie"), ["other=ok"])
        self.assertFalse("Authorization" in self.web.last)
        self.assertTrue(self.web.last.get("Cookie") == "site=yes")
        self.assertEqual(self.web.last["Accept-Encoding"], "identity")
        self.assertEqual(self.web.last["Host"], self.target[7:])
        self.assertEqual(self.req("/js", headers=dict(self.auth, **{"Service-Worker": "script"}))[0], 403)
        for url in ("http://example.invalid", "http://localhost@host", "http://127.0.0.1.evil"):
            self.configure(target=url)
            with self.assertRaisesRegex(ValueError, "loopback"):
                bind(self.home)

    def test_12_errors(self):
        code, _, data = self.req("/error")
        self.assertEqual((code, data), (500, b"details"))
        stop(self.web)
        self.assertEqual(self.req("/")[0], 502)
        self.assertEqual(self.req("/_phone/")[0], 200)
        self.s.cfg["target"] = None
        self.assertEqual(self.req("/")[1]["Location"], "/_phone/")

    def test_13_commands(self):
        self.cli("token")
        self.cli("send", "--text", "hello")
        self.cli("check")
        self.login()
        self.assertIn(b"pending", self.cli("status"))
        self.assertFalse(token(self.home) in (self.home / "bridge.log").read_text("utf8"))
        with patch.object(Path, "open", autospec=True, side_effect=OSError):
            self.s.log("test")
        stop(self.server)
        self.cli("send", "--text", "offline", success=False)

    def test_14_range_and_port(self):
        self.upload("a")
        url = self.next_item(0)["url"]
        code, h, data = self.req(url, headers=dict(self.auth, Range="bytes=0-1"))
        self.assertEqual((code, h["Content-Range"], data), (206, "bytes 0-1/10", b"01"))
        self.assertEqual(self.req(url, headers=dict(self.auth, Range="bytes=-3"))[2], b"789")
        self.assertEqual(self.req(url, headers=dict(self.auth, Range="bytes=10-"))[0], 416)
        self.assertEqual(self.req(API + "send", "data")[0], 415)
        headers = {"Content-Type": "audio/mpeg", "Content-Length": str(bridge.LIMIT+1)}
        self.assertEqual(self.req(API + "send", b"", dict(self.auth, **headers))[0], 413)
        self.assertIn(str(self.port).encode(), self.cli("serve", success=False))

    def test_15_two_ports(self):
        old = self.port
        first = self.login()["Cookie"]
        self.home = self.home / "second"
        self.home.mkdir()
        self.open_bridge()
        second = self.login()["Cookie"]
        for port in (self.port, old):
            self.port = port
            self.assertEqual(self.req("/_phone/", headers={"Cookie": first+"; "+second})[0], 200)

    def test_16_retry_deadline(self):
        stop(self.server)  # The Windows port probe needs the port to be free.
        with patch.object(bridge.Server, "__init__", side_effect=OSError(errno.EADDRNOTAVAIL, "wait")), \
                patch("bridge.time.monotonic", side_effect=[0, 1, 2, 901]), \
                patch("bridge.time.sleep") as sleep, patch("builtins.print") as screen:
            with self.assertRaises(OSError):
                bind(self.home)
            screen.assert_called_once()
            sleep.assert_called_once_with(5)
        self.assertIn("Waiting for", (self.home / "bridge.log").read_text("utf8"))

    def test_17_secure_and_expiry(self):
        self.s.cfg.update(https=True, allowed_hosts=["example.invalid"])
        headers = {"Host": "example.invalid", "Origin": "https://example.invalid"}
        code, h, _ = self.req(LOGIN, "token=" + token(self.home), headers)
        self.assertEqual(code, 200)
        self.assertTrue("Secure" in h["Set-Cookie"])
        headers["Cookie"] = h["Set-Cookie"].split(";")[0]
        self.assertEqual(self.req("/_phone/", headers=headers)[0], 200)
        sessions = bridge.load(self.s.sessions, {})
        for row in sessions.values():
            row["login"] -= bridge.TTL + 1
        bridge.save(self.s.sessions, sessions)
        self.assertEqual(self.req("/_phone/", headers=headers)[0], 401)

    def test_18_log_failure(self):
        (self.home / "bridge.log").mkdir()
        n = self.client.send("still stored")
        self.assertEqual(self.next_item(0)["id"], n)

    def test_19_stray_cookies(self):
        ours = self.login()["Cookie"]
        for extra in ('prefs={"a": 1}', "k[0]=1", "x=a b", "flag", "a@b=1"):
            for value in (extra + "; " + ours, ours + "; " + extra):
                with self.subTest(cookie=value.replace(ours, "OURS")):
                    self.assertEqual(self.req("/_phone/", headers={"Cookie": value})[0], 200)

    def test_20_localhost_target_on_ipv6_only(self):
        class V6(ThreadingHTTPServer):
            address_family = socket.AF_INET6

        try:
            web = start(V6(("::1", 0), Website))
        except OSError:
            self.skipTest("No IPv6 loopback")
        self.addCleanup(stop, web)
        self.s.cfg["target"] = f"http://localhost:{web.server_port}"
        for _ in range(2):
            self.assertEqual(self.req("/js")[2], b"asset")

    @unittest.skipUnless(os.name == "nt", "Windows port sharing")
    def test_21_port_held_on_wildcard(self):
        stop(self.server)
        with socket.socket() as other:
            other.bind(("0.0.0.0", self.port))
            with self.assertRaisesRegex(ValueError, str(self.port)):
                bind(self.home).server_close()

    def test_22_restart_at_once(self):
        self.assertEqual(self.req("/_phone/")[0], 200)
        held = socket.create_connection(("127.0.0.1", self.port))
        self.addCleanup(held.close)
        held.sendall(f"GET /_phone/ HTTP/1.1\r\nHost: {self.host}\r\n\r\n".encode())
        self.assertTrue(held.recv(100))  # The server closes first.
        stop(self.server)
        server = start(bind(self.home))
        self.addCleanup(stop, server)
        self.assertEqual(self.req("/_phone/")[0], 200)

    def test_23_site_authorization(self):
        cookie = dict(self.login(), Authorization="Basic abc")
        before = time.monotonic()
        self.assertEqual(self.req("/js", headers=cookie)[0], 200)
        self.assertLess(time.monotonic() - before, .9)
        self.assertEqual(self.web.last["Authorization"], "Basic abc")
        self.assertEqual(self.req("/_phone/", headers=cookie)[0], 200)
        self.assertEqual(self.req(API + "send", "{}", cookie)[0], 401)
        self.assertEqual(self.req("/js", headers={"Authorization": "Basic abc"})[0], 401)
        both = dict(cookie, Authorization=self.auth["Authorization"])
        self.assertEqual(self.req("/js", headers=both)[0], 200)
        self.assertNotIn("Authorization", self.web.last)

    def test_24_stream_and_slow_target(self):
        self.web.release = threading.Event()
        self.addCleanup(self.web.release.set)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        self.addCleanup(conn.close)
        conn.request("GET", "/events", headers=self.auth)
        with conn.getresponse() as r:
            self.assertEqual(r.read(11), b"data: one\n\n")
        self.web.release.set()
        self.web.handle_error = lambda *args: None  # The relay hangs up on /slow.
        with patch.object(forwarding, "TARGET_TIMEOUT", .4, create=True):
            self.assertEqual(self.req("/slow")[0], 504)

    def test_25_rewrite_across_chunks(self):
        class Pieces:
            def __init__(self, data, size):
                self.data, self.size = BytesIO(data), size

            def read(self, amount):
                return self.data.read(min(self.size, amount))

            read1 = read

        pattern = forwarding.rewrite_pattern(8000)
        url = b"http://localhost:8000"
        data = (b"x" * 90 + url + b"/a " + url + b" " + b"y" * 90 + b"'" + url + b"'"
                + url + b"//b " + b"z" * 90 + url + b"1/other-port")
        want = pattern.sub(forwarding.relative, data)
        for size in range(1, len(data) + 1):
            out = BytesIO()
            forwarding.stream(Pieces(data, size), out, pattern)
            self.assertEqual(out.getvalue(), want, size)

    def test_26_large_rejected_bodies(self):
        big = b"x" * (8 * 1024 * 1024)
        self.assertEqual(self.req("/", big)[0], 403)
        self.assertEqual(self.req("/", big, {})[0], 401)
        headers = dict(self.auth, **{"Content-Type": "audio/mpeg"})
        self.assertEqual(self.req(API + "send", b"x" * (bridge.LIMIT + 1024 * 1024), headers)[0], 413)

    def test_27_check_skips_external_and_leaves_no_session(self):
        self.web.extra = (b'<script src="https://cdn.example.invalid/a.js"></script>'
                          b'<img src="//cdn.example.invalid/b.png">')
        out = self.cli("check")
        self.assertEqual(out.count(b"skipped"), 2)
        self.assertEqual(bridge.load(self.s.sessions, {}), {})

    def test_28_token_typing(self):
        rotate(self.home, True)
        value = token(self.home)
        self.assertEqual(len(value), 24)
        for typed in (value + " ", " " + value + "\n"):
            self.assertEqual(self.req(LOGIN, "token=" + quote(typed), {})[0], 200)
        (self.home / "token.txt").write_text(value, "utf-8-sig")
        self.assertEqual(token(self.home), value)
        (self.home / "token.txt").write_text(value, "utf-16")
        with self.assertRaisesRegex(ValueError, "token"):
            token(self.home)

    def test_29_config_messages(self):
        path = self.home / "config.json"
        good = path.read_text("utf8")
        cases = (('{\n "port": 8770,\n}', "utf8", b"config.json line "),
                 (good, "utf-16", b"UTF-8"),
                 ('{"allow_sumbit": true}', "utf8", b"allow_sumbit"),
                 ("[]", "utf8", b"config.json"))
        for text, encoding, expected in cases:
            with self.subTest(expected=expected):
                path.write_text(text, encoding)
                out = self.cli("status", success=False)
                self.assertIn(expected, out)
                self.assertNotIn(b"Invalid response", out)

    def test_30_bad_stored_files(self):
        n = self.client.send("good")
        stop(self.server)
        for name, text in (("999.json", ""), ("998.json", "{}"), ("997.json", "[1]")):
            (self.s.inbox / name).write_text(text, "utf8")
        self.s.index.write_text("", "utf8")
        server = start(bind(self.home))
        self.addCleanup(stop, server)
        self.assertEqual(self.next_item(0)["id"], n)
        self.assertIn("Skipped unreadable 999.json", (self.home / "bridge.log").read_text("utf8"))

    def test_31_session_cleanup_and_status_time(self):
        self.login()
        sessions = bridge.load(self.s.sessions, {})
        for row in sessions.values():
            row["login"] -= bridge.TTL + 1
        bridge.save(self.s.sessions, sessions)
        self.login()
        self.assertEqual(len(bridge.load(self.s.sessions, {})), 1)
        out = self.cli("status")
        self.assertRegex(out, rb"last seen \d{4}-\d\d-\d\d \d\d:\d\d:\d\d pending")

    def test_32_save_reaches_disk(self):
        with patch("bridge.os.fsync", wraps=os.fsync) as fsync:
            bridge.save(self.home / "probe.json", {})
        fsync.assert_called_once()

    @unittest.skipUnless(os.name == "nt" and socket.has_ipv6, "Windows with IPv6")
    def test_33_port_held_on_ipv6(self):
        stop(self.server)
        for only in (0, 1):
            with socket.socket(socket.AF_INET6) as other:
                other.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, only)
                other.bind(("::", self.port))
                with self.assertRaisesRegex(ValueError, f"{self.port} in use .*IPv6"):
                    bind(self.home).server_close()
        real = socket.socket

        def no_ipv6(family=socket.AF_INET, *args, **kwargs):
            if family == socket.AF_INET6:
                raise OSError(10047, "Address family not supported")
            return real(family, *args, **kwargs)

        with patch("bridge.socket.socket", no_ipv6):
            bridge.probe_port(bridge.ipaddress.ip_address("127.0.0.1"), self.port)

    def test_34_damaged_sessions(self):
        for i, text in enumerate(("", "[]", '{"x": 1}', '{"x": {"login": 1}}', "?" * 40), 1):
            with self.subTest(text=text):
                cookie = self.login()
                self.s.sessions.write_text(text, "utf8")
                self.assertEqual(self.req("/_phone/", headers=cookie)[0], 401)
                kept = sorted(self.home.glob("sessions.damaged-*.json"))
                self.assertEqual(len(kept), i)
                self.assertEqual(kept[-1].read_text("utf8"), text)
                self.assertEqual(self.req("/_phone/", headers=self.login())[0], 200)
        self.s.sessions.write_text("", "utf8")
        self.assertIn(b"Service running", self.cli("status"))
        self.s.sessions.write_text("", "utf8")
        self.cli("check")
        self.assertEqual((self.home / "bridge.log").read_text("utf8").count("Damaged sessions.json"), 7)
        with patch("bridge.load", side_effect=PermissionError()), self.assertRaises(OSError):
            bridge.load_sessions(self.home)
        self.assertEqual(len(list(self.home.glob("sessions.damaged-*.json"))), 7)

    def test_35_status_does_not_wait_for_a_silent_target(self):
        with socket.socket() as silent:
            silent.bind(("127.0.0.1", 0))
            silent.listen()
            self.s.cfg["target"] = f"http://127.0.0.1:{silent.getsockname()[1]}"
            out = StringIO()
            began = time.monotonic()
            with patch("phone_bridge.STATUS_TIMEOUT", 1), redirect_stdout(out):
                self.client.status()
            self.assertLess(time.monotonic() - began, 6)
        self.assertIn("Target not responding within 1 seconds", out.getvalue())
        self.assertGreaterEqual(forwarding.TARGET_TIMEOUT, 120)

    def test_36_wildcard_listen(self):
        # Really bound to 127.0.0.1. Only the settings say wildcard.
        local = ["127.0.0.1", "localhost", "[::1]"]
        local += [f"{name}:{self.port}" for name in local]
        foreign = ["other", f"other:{self.port}", f"127.0.0.1:{self.port + 1}", "127.0.0.1.evil", "127.0.0.2"]

        def codes(hosts):
            return {self.req("/_phone/", headers=dict(self.auth, Host=h))[0] for h in hosts}

        def arrive_from(source):
            def finish(server, request, address):
                server.RequestHandlerClass(request, (source, 50000), server)
            return patch.object(bridge.Server, "finish_request", finish)

        self.assertEqual(codes(["localhost", f"localhost:{self.port}", "[::1]"]), {403})
        for listen in ("0.0.0.0", "::"):
            with self.subTest(listen=listen):
                self.s.cfg.update(listen=listen, allowed_hosts=["192.168.1.5"])
                self.assertEqual(codes(local + ["192.168.1.5"]), {200})
                self.assertEqual(codes(foreign), {403})
                self.assertEqual(self.req("/_phone/", headers={"Host": self.host})[0], 401)
                self.assertEqual(self.s.cfg["allowed_hosts"], ["192.168.1.5"])
                for source in ("192.168.1.9", "fe80::1", "::ffff:192.168.1.9"):
                    with arrive_from(source):
                        self.assertEqual(codes(local), {403})
                        self.assertEqual(codes(["192.168.1.5"]), {200})
                for source in ("::1", "::ffff:127.0.0.1"):
                    with arrive_from(source):
                        self.assertEqual(codes(local), {200})
        self.s.cfg["listen"] = "0.0.0.0"
        self.configure(port=self.port, target=self.target, listen="0.0.0.0", allowed_hosts=["192.168.1.5"])
        self.cli("send", "--text", "hello")
        self.assertIn(b"Service running", self.cli("status"))
        self.cli("check")

    def test_37_titles(self):
        audio = self.home / "a.mp3"
        audio.write_bytes(b"123")
        family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
        cases = [(t, t) for t in ("晚饭\u3000好了", "一家 " + family, "a\u00a0b", "x" * 200)]
        cases += [(t, "") for t in ("a\nb", "a\x00b", "a\x7fb", "a\x85b", "x" * 201)]
        for title, want in cases:
            with self.subTest(title=ascii(title)):
                for send in (self.upload, lambda t: self.client.send(file=audio, title=t)):
                    n = send(title)
                    self.assertEqual(self.next_item(n - 1)["title"], want)
        n = self.client.send(file=audio, title="a\udce9")  # Undecodable argument on Linux.
        self.assertEqual(self.next_item(n - 1)["title"], "")

    def test_38_token_messages(self):
        path = self.home / "token.txt"

        def status():
            out = StringIO()
            with redirect_stdout(out):
                self.client.status()
            return out.getvalue()

        self.assertNotIn("token", status())
        path.write_text("short", "utf8")
        self.assertIn("token --new", status())
        path.unlink()
        self.assertIn("No token yet. Run phone_bridge.py token.", status())
        with self.assertRaises(ValueError) as caught:
            token(self.home)
        self.assertNotIn("--new", str(caught.exception))

    def test_39_config_saved_as_txt(self):
        path = self.home / "config.json"
        extra = self.home / "config.json.txt"
        extra.write_text("{}", "utf8")
        self.assertIn(b"Service running", self.cli("status"))
        path.unlink()
        self.assertIn(b"config.json.txt", self.cli("status", success=False))
        with self.assertRaisesRegex(ValueError, "config.json.txt"):
            bind(self.home)

    def restart(self):
        self.server = start(bind(self.home))
        self.addCleanup(stop, self.server)
        self.s = self.server.state

    def serve(self):
        process = subprocess.Popen([sys.executable, "-B", str(ROOT / "phone_bridge.py"), "serve"],
                                   env=dict(os.environ, PHONE_BRIDGE_HOME=str(self.home)),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def end():
            process.kill()
            process.wait(10)
            process.stdout.close()
            process.stderr.close()

        self.addCleanup(end)
        return process, end

    def test_40_one_service_per_directory(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            other = sock.getsockname()[1]
        self.configure(port=other)
        with self.assertRaisesRegex(ValueError, "already using"):
            bind(self.home).server_close()
        out = self.cli("serve", success=False)
        self.assertIn(b"already using", out)
        self.assertIn(b"PHONE_BRIDGE_HOME", out)
        ids = [self.s.push(text=str(i)) for i in range(3)]
        stop(self.server)
        # A service that was killed must not keep the next one from starting.
        for _ in range(3):
            process, end = self.serve()
            self.assertIn(b"Listening", process.stdout.readline())
            with self.assertRaisesRegex(ValueError, "use"):
                bind(self.home).server_close()
            end()
        self.assertTrue((self.home / "server.lock").exists())
        self.restart()
        self.assertEqual([i["id"] for i in self.s.items], ids)

    def test_41_stored_message_is_not_reported_as_failed(self):
        old = self.client.send("old")
        self.s.cfg["retain"] = 1
        unlink, save = Path.unlink, bridge.save

        def no_unlink(path, *args, **kwargs):
            if path.name == f"{old}.json":
                raise PermissionError(13, "in use")
            return unlink(path, *args, **kwargs)

        def no_index(path, *args):
            if path.name == "sequence.json":
                raise OSError(28, "disk full")
            return save(path, *args)

        with patch.object(Path, "unlink", no_unlink):
            new = self.client.send("new")
        self.assertEqual(self.next_item(old)["id"], new)
        self.assertIn("will retry", (self.home / "bridge.log").read_text("utf8"))
        with patch("bridge.save", no_index):
            third = self.client.send("third")
        self.assertEqual(self.next_item(new)["id"], third)
        last = self.client.send("last")  # Catches up with what was left over.
        self.assertEqual([p.name for p in self.s.inbox.iterdir()], [f"{last}.json"])
        self.assertEqual(bridge.load(self.s.index, None), [last, third])

        # The other way round: after a real failure there is nothing to receive.
        def no_record(path, *args):
            if path.name.endswith(".json") and path.parent.name == "inbox":
                raise OSError(28, "disk full")
            return save(path, *args)

        with patch("bridge.save", no_record), self.assertRaisesRegex(ValueError, "HTTP 500"):
            self.client.send("not stored")
        self.assertEqual(self.next_item(-1)["latest"], last)
        stop(self.server)
        self.restart()
        self.assertEqual(self.next_item(-1)["latest"], last)

    def test_42_lost_reply_is_reported_as_unknown(self):
        def drop(handler, *args, **kwargs):
            handler.close_connection = True

        with patch.object(bridge.Handler, "reply", drop):
            self.assertIn(b"may have been delivered", self.cli("send", "--text", "once", success=False))
        self.assertEqual(self.next_item(0)["text"], "once")
        stop(self.server)
        self.assertNotIn(b"may have been", self.cli("send", "--text", "offline", success=False))

    def test_43_undeliverable_records_do_not_block(self):
        good = dict(kind="text", title="", text="x")
        audio = dict(kind="audio", title="", mime="audio/mpeg")
        cases = (lambda n: dict(good, id=n, text="\ud800"), lambda n: dict(good, id=n, text=5),
                 lambda n: dict(good, id=n + 1), lambda n: dict(audio, id=n),
                 lambda n: dict(audio, id=n, url=API + f"audio/{n}", title="\udfff"), lambda n: [n],
                 lambda n: dict(good, id=n, title=float("inf")),
                 lambda n: dict(audio, id=n, url=API + f"audio/{n}", length=[float("nan")]))
        for case in cases:
            with self.subTest(record=ascii(case(1))):
                before, bad, after = [self.client.send(t) for t in ("before", "bad", "after")]
                stop(self.server)
                (self.s.inbox / f"{bad}.json").write_text(json.dumps(case(bad)), "utf8")
                self.restart()
                item = self.next_item(before)
                self.assertEqual((item["id"], item["text"], item["missed"]), (after, "after", True))
                self.assertFalse(self.next_item(before - 1)["missed"])
                self.assertFalse(self.next_item(bad)["missed"])
        self.assertIn(f"Skipped unreadable {bad}.json", (self.home / "bridge.log").read_text("utf8"))

    @unittest.skipUnless(socket.has_ipv6, "No IPv6")
    def test_44_long_ipv6_address(self):
        stop(self.server)
        self.configure(port=self.port, listen="0:0:0:0:0:0:0:1")
        try:
            self.restart()
        except OSError:
            self.skipTest("No IPv6 loopback")
        self.assertIn(b"Service running", self.cli("status"))
        self.cli("send", "--text", "hello")
        self.cli("check")

    def test_45_impossible_session_times(self):
        for value in (10 ** 30, -1, float("nan")):
            row = dict(login=time.time(), seen=value, fetched=0)
            self.s.sessions.write_text(json.dumps({"x": row}), "utf8")
            self.assertIn(b"Service running", self.cli("status"))
        self.assertEqual(len(list(self.home.glob("sessions.damaged-*.json"))), 3)

    def test_46_leftover_audio(self):
        self.upload("kept")
        stop(self.server)
        kept = [p.name for p in self.s.inbox.iterdir()]
        for name in ("5.bin", "6.tmp", "mine.bin", "7.json", "7.bin"):
            (self.s.inbox / name).write_bytes(b"x")
        self.restart()
        self.assertEqual(sorted(p.name for p in self.s.inbox.iterdir()),
                         sorted(kept + ["7.bin", "7.json", "mine.bin"]))

    def test_47_check_follows_base(self):
        self.web.extra = b'<base href="/missing/"><base href="/"><img src="image">'
        self.assertIn("\u2717 Local asset 3".encode(), self.cli("check", success=False))
        self.web.extra = b'<base href="/missing/../"><img src="image">'
        self.cli("check")
        self.web.extra = b'<base href="https://cdn.example.invalid/"><img src="image">'
        self.assertEqual(self.cli("check").count(b"skipped"), 3)

    def test_48_stray_files_are_not_missed_messages(self):
        ids = [self.client.send(t) for t in ("one", "two", "three")]
        stop(self.server)
        strays = [f"0{ids[1]}.json", f"0{ids[1]}.bin", f"{ids[1]} (1).json", "0.json"]
        for name in strays:
            (self.s.inbox / name).write_text("{}", "utf8")
        self.restart()
        for before, n in zip([0] + ids, ids):
            item = self.next_item(before)
            self.assertEqual((item["id"], item["missed"]), (n, False))
        for name in strays:
            self.assertTrue((self.s.inbox / name).exists(), name)

    def test_49_check_survives_invalid_addresses(self):
        self.web.extra = b'<base href="http://["><img src="image">'
        self.assertIn("\u2713 Local asset 3".encode(), self.cli("check"))
        self.web.extra = b'<img src="http://["><img src="/image">'
        out = self.cli("check", success=False)
        self.assertIn("\u2717 Local asset 3".encode(), out)
        self.assertIn("\u2713 Local asset 4".encode(), out)
