"""Command-line entry point for phone-bridge."""
import argparse
import http.client
import ipaddress
import json
import os
import socket
import sys
import time
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlencode, urljoin, urlsplit

from bridge import (API, LOGIN, LIMIT, TTL, bind, config, digest, good_title, load_sessions,
                    locked, read_item, rotate, save, token)

VERSION = "1.0.4"
SITE = "http://bridge.invalid"  # Stands for our own address when links are resolved.
STATUS_TIMEOUT = 8  # Seconds. A refused localhost target takes about 4 on Windows.
NO_REPLY = ("The service did not confirm the message. It may have been delivered already. "
            "Look at the phone page before sending it again.")
TYPES = {"mp3": "mpeg", "m4a": "mp4", "mp4": "mp4", "wav": "wav", "aac": "aac",
         "ogg": "ogg", "flac": "flac", "webm": "webm"}


class Client:
    def __init__(self, home):
        self.home = home
        self.cfg = config(home)
        addr = ipaddress.ip_address(self.cfg["listen"])
        self.addr = ("127.0.0.1" if addr.version == 4 else "::1") if addr.is_unspecified else str(addr)

    def request(self, path, body=None, mime=None, auth=True, cookie=None, method=None,
                limit=None, timeout=35):
        headers = {}
        if auth:
            headers["Authorization"] = "Bearer " + token(self.home)
        if cookie:
            headers["Cookie"] = cookie
        if mime:
            headers["Content-Type"] = mime
        conn = http.client.HTTPConnection(self.addr, self.cfg["port"], timeout=timeout)
        try:
            try:
                conn.connect()
            except OSError as e:
                e.unsent = True
                raise
            conn.request(method or ("POST" if body is not None else "GET"), path, body, headers)
            with conn.getresponse() as r:
                return r.status, r.headers, r.read(limit)
        finally:
            conn.close()

    def send(self, text=None, file=None, title=""):
        path = API + "send"
        if file:
            kind = TYPES.get(file.suffix[1:].lower())
            if not kind:
                raise ValueError("Unsupported audio type")
            with file.open("rb") as f:
                data = f.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise ValueError("Audio exceeds 20 MB")
            mime = "audio/" + kind
            if title and good_title(title):
                path += "?" + urlencode({"title": title})
        else:
            if not text or len(text) > 2000:
                raise ValueError("Text must contain 1 to 2000 characters")
            data = json.dumps({"text": text}).encode()
            mime = "application/json"
        try:
            code, _, result = self.request(path, data, mime)
        except (OSError, http.client.HTTPException) as e:
            if getattr(e, "unsent", False):
                raise
            raise ValueError(NO_REPLY) from None
        if code != 200:
            raise ValueError(f"Send failed (HTTP {code})")
        return json.loads(result)["id"]

    def status(self):
        print(f"Listen {self.cfg['listen']}:{self.cfg['port']}")
        try:
            token(self.home)
        except ValueError as e:
            print("✗", e)
        try:
            code, _, data = self.request(API + "next?after=-1", timeout=STATUS_TIMEOUT)
            up = code == 200 and "latest" in json.loads(data)
        except (OSError, ValueError, http.client.HTTPException):
            up = False
        print("Service", "running" if up else "unavailable")
        if self.cfg["target"] and up:
            # Don't wait as long as the relay does for a slow page.
            try:
                code = self.request("/", limit=0, timeout=STATUS_TIMEOUT)[0]
                state = {502: "unavailable", 504: "not responding"}.get(code, "reachable")
                print("Target", state, "HTTP", code)
            except socket.timeout:
                print("Target not responding within", STATUS_TIMEOUT, "seconds")
        else:
            print("Target", "unknown" if self.cfg["target"] else "not configured")
        with locked(self.home):
            sessions = load_sessions(self.home)
        items = map(read_item, (self.home / "inbox").glob("*.json"))
        ids = [item["id"] for item in items if item]
        for i, row in enumerate(sessions.values(), 1):
            pending = sum(n > row["fetched"] for n in ids)
            seen = datetime.fromtimestamp(row["seen"]).isoformat(" ", "seconds")
            print("Device", i, "last seen", seen,
                  "pending", pending, "expired" if time.time() >= row["login"] + TTL else "")

    def check(self):
        ok = True

        def report(label, passed):
            nonlocal ok
            print("✓" if passed else "✗", label)
            ok &= bool(passed)
            return passed

        path = API + "next?after="
        report("Anonymous access denied", self.request(path + "-1", auth=False)[0] == 401)
        code, headers, _ = self.request(LOGIN, urlencode({"token": token(self.home)}),
                                        "application/x-www-form-urlencoded", False)
        cookie = headers.get("Set-Cookie", "").split(";")[0]
        if not report("Login", code == 200 and cookie):
            return False

        try:
            self.check_session(cookie, report)
        finally:
            # The login made by this check is not a phone, so don't keep it.
            with locked(self.home):
                sessions = load_sessions(self.home)
                sessions.pop(digest(cookie.partition("=")[2]), None)
                save(self.home / "sessions.json", sessions)
        return ok

    def check_session(self, cookie, report):
        path = API + "next?after="

        def get(url, limit=None):
            return self.request(url, auth=False, cookie=cookie, limit=limit, timeout=130)

        def visit(src, base=SITE + "/", limit=0):
            for _ in range(6):
                try:
                    u = urlsplit(urljoin(base, src))
                except ValueError:
                    return 0, "", b""  # Not a valid address.
                if u.netloc != "bridge.invalid" or u.scheme != "http":
                    return None, "", b""  # Not on this site.
                target = quote(u.path or "/", safe="/%:@!$&'()*+,;=-._~")
                if u.query:
                    target += "?" + quote(u.query, safe="/%?:@!$&'()*+,;=-._~")
                base = SITE + target
                code, h, data = get(target, limit)
                if code not in (301, 302, 303, 307, 308) or not h.get("Location"):
                    return code, base, data
                src = h["Location"]
            return 0, "", b""

        after = json.loads(get(path + "-1")[2])["latest"]
        n = self.send(text="phone-bridge check")
        while True:
            item = json.loads(get(path + str(after))[2])
            after = item["id"]
            if after is None or after >= n:
                break
        report("Test message", after == n and item.get("text") == "phone-bridge check")
        if self.cfg["target"]:
            code, base, body = visit("/", limit=None)
            if report("Target page", code is not None and 200 <= code < 300):
                parser = Assets()
                parser.feed(body.decode("utf8", "replace"))
                try:
                    root = urljoin(base, parser.base or "")
                except ValueError:
                    root = base  # Like browsers, ignore an invalid <base href>.
                for i, src in enumerate(parser.urls, 1):
                    if not src.startswith("data:"):
                        code = visit(src, root)[0]
                        if code is None:
                            print(f"- Asset {i} skipped (not on this site)")
                        else:
                            report(f"Local asset {i}", 200 <= code < 300)
        else:
            print("Target not configured")


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []
        self.base = None

    def handle_starttag(self, tag, attrs):
        if tag == "base" and self.base is None:
            self.base = dict(attrs).get("href")
        src = dict(attrs).get("src")
        if tag in ("img", "script") and src:
            self.urls.append(src)


def main():
    parser = argparse.ArgumentParser(prog="phone_bridge.py")
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("token").add_argument("--new", action="store_true")
    send = commands.add_parser("send")
    choice = send.add_mutually_exclusive_group(required=True)
    choice.add_argument("--text")
    choice.add_argument("--file", type=Path)
    send.add_argument("--title", default="")
    for name in ("serve", "status", "check", "logout-all"):
        commands.add_parser(name)
    args = parser.parse_args()
    home = Path(os.environ.get("PHONE_BRIDGE_HOME", "~/.phone-bridge")).expanduser()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.cmd == "token":
        print("Token file:", rotate(home, args.new))
    elif args.cmd == "logout-all":
        with locked(home):
            save(home / "sessions.json", {})
        print("Sessions cleared")
    elif args.cmd == "serve":
        with bind(home) as server:
            print("Listening on", *server.server_address[:2], flush=True)
            server.serve_forever()
    else:
        client = Client(home)
        if args.cmd == "send":
            print(client.send(args.text, args.file, args.title))
        elif args.cmd == "status":
            client.status()
        elif not client.check():
            return 1
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf8")
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
    except ConnectionRefusedError:
        print("✗ Service not running or connection refused.", file=sys.stderr)
        sys.exit(1)
    except (OSError, http.client.HTTPException) as exc:
        print("✗ Connection or file error. Check service and paths.", type(exc).__name__, file=sys.stderr)
        sys.exit(1)
    except (ValueError, KeyError, TypeError) as exc:
        print("✗", str(exc) if type(exc) is ValueError else "Invalid response or configuration",
              file=sys.stderr)
        sys.exit(1)
