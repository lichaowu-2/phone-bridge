"""phone-bridge 1.0.4 — local storage and HTTP service."""
import errno
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
import unicodedata
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from forwarding import forward, target_url

ROOT = Path(__file__).resolve().parent
API = "/_phone/api/"
LOGIN = "/_phone/login"
TTL = 30 * 86400
LIMIT = 20 * 1024 * 1024
AUDIO = {"audio/mpeg", "audio/mp4", "audio/x-m4a", "audio/wav", "audio/x-wav",
         "audio/aac", "audio/ogg", "audio/flac", "audio/webm", "audio/mp3"}
NO_TOKEN = "No token yet. Run phone_bridge.py token."
BAD_TOKEN = ("The token in token.txt is too short or damaged. Run phone_bridge.py token --new. "
             "Every phone must then sign in again.")
LOOPBACK = ["127.0.0.1", "localhost", "[::1]"]
DRAIN_LIMIT = 64 * 1024 * 1024
BUSY = (errno.EADDRINUSE, 10048, 10013)  # 10013: held exclusively or reserved.
MAX_TIME = 32503680000  # Year 3000. Windows cannot display much later times.
ITEM_ID = "[1-9][0-9]{0,15}"  # As push() names files. Other names in inbox/ are not messages.
LOCK = threading.RLock()


def config(home):
    c = json.loads((ROOT / "config.example.json").read_text("utf8"))
    path = home / "config.json"
    if path.exists():
        try:
            user = json.loads(path.read_text("utf-8-sig"))
        except UnicodeDecodeError as e:
            line = e.object[:e.start].count(b"\n") + 1
            raise ValueError(f"config.json line {line}: not UTF-8 (save as UTF-8)") from None
        except json.JSONDecodeError as e:
            raise ValueError(f"config.json line {e.lineno}: {e.msg} (save as UTF-8)") from None
        if not isinstance(user, dict):
            raise ValueError("config.json must contain one JSON object.")
        unknown = sorted(set(user) - set(c))
        if unknown:
            raise ValueError("Unknown key in config.json: " + ", ".join(unknown))
        c.update(user)
    elif (home / "config.json.txt").exists():
        raise ValueError("Found config.json.txt but no config.json. Rename it to config.json.")
    address = ipaddress.ip_address(c["listen"])
    c["listen"] = str(address)  # One spelling, because Host headers are compared as text.
    if address.is_unspecified and not c["allowed_hosts"]:
        raise ValueError("Wildcard listen requires allowed_hosts.")
    if (type(c["port"]) is not int or not 1 <= c["port"] <= 65535
            or type(c["retain"]) is not int or c["retain"] < 1
            or type(c["allow_submit"]) is not bool or type(c["https"]) is not bool
            or not isinstance(c["allowed_hosts"], list)
            or not all(isinstance(x, str) for x in c["allowed_hosts"])):
        raise ValueError("Invalid configuration.")
    if c["target"] is not None:
        target_url(c["target"])
    return c


def save(path, data, private=False):
    tmp = path.with_suffix(".tmp")
    try:
        with open(tmp, "wb", opener=lambda p, f: os.open(p, f, 0o600)) as f:
            f.write(data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode())
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
        if private and os.name != "nt":
            path.chmod(0o600)
    finally:
        tmp.unlink(missing_ok=True)


def load(path, fallback):
    return json.loads(path.read_text("utf8")) if path.exists() else fallback


def load_sessions(home):
    """Read sessions.json while holding locked(). Set a damaged file aside and start empty."""
    path = home / "sessions.json"
    try:
        rows = load(path, {})
        for row in rows.values():
            for name in ("login", "seen", "fetched"):
                if type(row[name]) not in (int, float):
                    raise ValueError()
            if not all(0 <= row[name] < MAX_TIME for name in ("login", "seen")):
                raise ValueError()
        return rows
    except (ValueError, KeyError, TypeError, AttributeError):
        # An unreadable disk raises OSError instead and is not treated as damage.
        kept = path.with_name(f"sessions.damaged-{time.time_ns()}.json")
        path.replace(kept)
        State.write_log(home, f"Damaged sessions.json kept as {kept.name}. Everyone must sign in again")
        return {}


@contextmanager
def locked(home):
    # Serialize session updates with independent token/logout CLI processes.
    with LOCK, open(home / "sessions.lock", "a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        yield


def claim(home):
    """Hold the data directory for one service. The system lets go when the process ends."""
    f = open(home / "server.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        f.close()
        if e.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        raise ValueError(f"Another phone-bridge service is already using {home}. Stop it first, "
                         "or set PHONE_BRIDGE_HOME to a separate directory for this one.") from None
    return f


def token(home):
    path = home / "token.txt"
    try:
        value = path.read_text("utf-8-sig").strip()
    except FileNotFoundError:
        raise ValueError(NO_TOKEN) from None
    except UnicodeError:
        value = ""
    if len(value) < 16 or not value.isascii() or not value.isprintable():
        raise ValueError(BAD_TOKEN)
    return value


def rotate(home, new=False):
    path = home / "token.txt"
    with locked(home):
        if new or not path.exists():
            save(home / "sessions.json", {})
            save(path, secrets.token_urlsafe(18).encode(), True)
    return path


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def good_title(title):
    # Control characters, and text that was not valid Unicode to begin with.
    return len(title) <= 200 and "\ufffd" not in title and not any(
        unicodedata.category(c) in ("Cc", "Cs") for c in title)


def from_this_computer(source):
    address = ipaddress.ip_address(source)
    # A dual-stack socket reports IPv4 clients as ::ffff:127.0.0.1.
    return (getattr(address, "ipv4_mapped", None) or address).is_loopback


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_item(path):
    """Return one stored inbox record, or None if it is unreadable or cannot be delivered."""
    try:
        item = load(path, None)
        # Fails on what a browser cannot read: invalid Unicode, NaN and Infinity.
        json.dumps(item, ensure_ascii=False, allow_nan=False).encode()
        if type(item["id"]) is not int or str(item["id"]) != path.stem:
            return None
        if item["kind"] == "text" and isinstance(item["text"], str):
            return item
        if (item["kind"] == "audio" and isinstance(item["title"], str) and item["mime"] in AUDIO
                and item["url"] == API + "audio/" + path.stem):
            return item
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


class State:
    def __init__(self, home):
        self.home = home
        self.cfg = config(home)
        token(home)
        self.cookie = "phone_bridge_" + str(self.cfg["port"])
        self.sessions = home / "sessions.json"
        self.bad = {}
        self.cv = threading.Condition()
        self.inbox = home / "inbox"
        self.inbox.mkdir(exist_ok=True)
        self.index = home / "sequence.json"
        self.claimed = claim(home)
        try:
            self.read_inbox()
        except BaseException:
            self.close()
            raise

    def close(self):
        with self.cv:
            self.claimed.close()

    def read_inbox(self):
        try:
            latest, removed = load(self.index, [0, 0])
            if type(latest) is not int or type(removed) is not int:
                raise ValueError()
        except (OSError, ValueError, TypeError):
            self.log("Skipped unreadable " + self.index.name)
            latest, removed = 0, 0
        items = []
        self.lost = []  # IDs that were issued, but whose record cannot be delivered.
        for p in self.inbox.glob("*.json"):
            item = read_item(p)
            if item:
                items.append(item)
            else:
                self.log("Skipped unreadable " + p.name)
                # No ID is ahead of both the counter and the clock, so others are stray files.
                if re.fullmatch(ITEM_ID, p.stem) and int(p.stem) <= max(latest, time.time()):
                    self.lost.append(int(p.stem))
        self.items = deque(sorted(items, key=lambda x: x["id"]))
        self.latest = max([latest, *self.lost, *(i["id"] for i in items)])
        self.removed = max(removed, latest if not self.items else 0)
        self.trim()
        # Left over from a crash or a failed deletion. No record means nobody can fetch them.
        for p in self.inbox.iterdir():
            if re.fullmatch(ITEM_ID + r"\.(bin|tmp)", p.name) and not p.with_suffix(".json").exists():
                try:
                    p.unlink()
                except OSError:
                    self.log("Could not remove " + p.name)

    def log(self, msg):
        self.write_log(self.home, msg)

    @staticmethod
    def write_log(home, msg):
        try:
            with LOCK:
                p = home / "bridge.log"
                with p.open("ab") as f:
                    if f.tell() > 1024 * 1024:
                        f.truncate(0)
                        f.seek(0)
                    f.write((stamp() + " " + msg + "\n").encode())
        except OSError:
            pass

    def trim(self):
        # Runs after a message is stored, so a failure must not look like a failed send.
        # What is left over is removed on a later send or start.
        try:
            while len(self.items) > self.cfg["retain"]:
                n = self.items[0]["id"]
                save(self.index, [self.latest, n])
                (self.inbox / f"{n}.json").unlink(missing_ok=True)
                self.removed = n
                self.items.popleft()
                (self.inbox / f"{n}.bin").unlink(missing_ok=True)
            save(self.index, [self.latest, self.removed])
        except OSError as e:
            self.log(f"Could not tidy up old messages, will retry ({type(e).__name__})")

    def push(self, text=None, data=None, mime=None, title=""):
        with self.cv:
            if self.claimed.closed:
                raise OSError("Service stopped")
            n = max(self.latest + 1, int(time.time()))
            item = dict(id=n, title=title)
            if data is None:
                item.update(kind="text", text=text)
            else:
                save(self.inbox / f"{n}.bin", data)
                item.update(kind="audio", mime=mime, url=API + "audio/" + str(n))
            save(self.inbox / f"{n}.json", item)
            self.latest = n
            self.items.append(item)
            self.trim()
            self.cv.notify_all()
        self.log(f"Stored {n}")
        return n

    def poll(self, after):
        with self.cv:
            if after == -1:
                return dict(id=None, latest=self.latest)
            self.cv.wait_for(lambda: self.items and self.items[-1]["id"] > after, timeout=25)
            item = next((i.copy() for i in self.items if i["id"] > after), {"id": None})
            item.pop("mime", None)
            end = self.latest if item["id"] is None else item["id"]
            item["missed"] = after < self.removed or any(after < n <= end for n in self.lost)
            return item

    def login(self, source, value):
        with locked(self.home):
            now = time.time()
            count, until = self.bad.get(source, (0, 0))
            if count >= 5:
                if until > now:
                    return 429, ""
                count = 0
            if not hmac.compare_digest(value.encode(), token(self.home).encode()):
                self.bad[source] = count + 1, now + 600
                return 401, ""
            self.bad.pop(source, None)
            raw = secrets.token_urlsafe(32)
            sessions = {k: v for k, v in load_sessions(self.home).items() if now < v["login"] + TTL}
            sessions[digest(raw)] = dict(login=now, seen=now, fetched=0)
            save(self.sessions, sessions)
            return 200, raw

    def touch(self, key, fetched=None):
        with locked(self.home):
            sessions = load_sessions(self.home)
            row = sessions.get(key)
            if not row or time.time() >= row["login"] + TTL:
                return False
            row["seen"] = time.time()
            if fetched is not None:
                row["fetched"] = max(row["fetched"], fetched)
            save(self.sessions, sessions)
            return True


def probe_port(address, port):
    """Windows lets a specific address share a port that someone holds on a wildcard."""
    with socket.socket(socket.AF_INET6 if address.version == 6 else socket.AF_INET) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind(("::" if address.version == 6 else "0.0.0.0", port))
    if address.version == 6:
        return
    # A dual-stack program on [::] (the default of Node.js) also takes IPv4 connections.
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("::", port))
    except OSError as e:
        if e.errno in BUSY:
            raise ValueError(f"Port {port} in use by another program on an IPv6 address "
                             "such as [::].") from None
        # Anything else means that IPv6 is not available here.


class Server(ThreadingHTTPServer):
    allow_reuse_address = False
    allow_reuse_port = False

    def handle_error(self, request, client_address):
        self.state.log("Request failed")

    def server_close(self):
        super().server_close()
        if hasattr(self, "state"):
            self.state.close()


def bind(home):
    c = config(home)
    address = ipaddress.ip_address(c["listen"])
    if address.is_unspecified:
        print("WARNING: listening on all interfaces.", flush=True)
    token(home)
    deadline = time.monotonic() + 900

    class Listener(Server):
        address_family = socket.AF_INET6 if address.version == 6 else socket.AF_INET

    while True:
        try:
            if os.name == "nt":
                probe_port(address, c["port"])
            server = Listener((c["listen"], c["port"]), Handler)
            break
        except OSError as e:
            if e.errno in BUSY:
                raise ValueError(f"Port {c['port']} in use or unavailable.") from None
            if e.errno not in (errno.EADDRNOTAVAIL, 10049) or time.monotonic() >= deadline:
                raise
            msg = f"Waiting for {address}"
            print(msg, flush=True)
            State.write_log(home, msg)
            time.sleep(min(5, max(0, deadline - time.monotonic())))
    try:
        server.state = State(home)
        return server
    except Exception:
        server.server_close()
        raise


class Handler(BaseHTTPRequestHandler):
    timeout = 40
    unread = 0  # Request body bytes not consumed yet.
    site_auth = ()  # Authorization headers that belong to the relayed site.

    def log_message(self, *args):
        pass

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self.dispatch
        raise AttributeError(name)

    def drain(self):
        # Closing with unread input resets the connection and the client loses the reply.
        if not 0 < self.unread <= DRAIN_LIMIT:
            return
        left, self.unread = self.unread, 0
        deadline = time.monotonic() + 60
        try:
            self.connection.settimeout(5)
            while left and time.monotonic() < deadline:
                block = self.rfile.read1(min(65536, left))
                if not block:
                    break
                left -= len(block)
        except OSError:
            pass
        finally:
            self.connection.settimeout(self.timeout)

    def reply(self, status, data=b"", mime="text/plain; charset=utf-8", **headers):
        self.drain()
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False).encode()
            mime = "application/json"
        if isinstance(data, str):
            data = data.encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def page(self, name, status=200):
        page = (ROOT / "phone.html").read_text("utf8").replace("@MODE@", name)
        self.reply(status, page, "text/html; charset=utf-8", X_Frame_Options="DENY")

    def body(self, limit):
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0:
            raise ValueError()
        if length > limit:
            self.reply(413, "Payload too large")
            return None
        data = self.rfile.read(length)
        self.unread = 0
        if len(data) != length:
            raise ValueError()
        return data

    def dispatch(self):
        try:
            self.unread = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.unread = 0
        try:
            self.route()
        except (ValueError, TypeError, KeyError, UnicodeError):
            self.reply(400, "Bad request")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except OSError:
            self.server.state.log("Storage or connection error")
            self.reply(500, "I/O error")

    def route(self):
        s = self.server.state
        c = s.cfg
        h = self.headers
        read = self.command in ("GET", "HEAD")
        scheme = "https" if c["https"] else "http"
        host = h.get("Host", "").lower()
        allowed = set()
        names = [c["listen"]] + c["allowed_hosts"]
        if (ipaddress.ip_address(c["listen"]).is_unspecified
                and from_this_computer(self.client_address[0])):
            names += LOOPBACK  # The command line connects this way.
        for name in names:
            name = name.lower()
            if ":" in name and not name.startswith("["):
                name = "[" + name + "]"
            allowed.update((name, name + ":" + str(c["port"])))
        if len(h.get_all("Host", [])) != 1 or host not in allowed:
            return self.reply(403, "Invalid Host")
        if not read and "Origin" in h and (len(h.get_all("Origin")) != 1 or
                                          h["Origin"].lower() != scheme + "://" + host):
            return self.reply(403, "Invalid Origin")
        if ("Transfer-Encoding" in h or len(h.get_all("Content-Length", [])) > 1
                or not self.path.startswith("/") or "#" in self.path):
            return self.reply(400)
        path, _, query = self.path.partition("?")
        params = parse_qs(query)
        source = self.client_address[0]
        if path == LOGIN:
            if read:
                return self.page("login")
            if self.command == "POST":
                body = self.body(4096)
                if body is None:
                    return
                value = parse_qs(body.decode()).get("token", [""])[0].strip()
                code, raw = s.login(source, value)
                if code != 200:
                    return self.reply(code)
                cookie = f"{s.cookie}={raw}; Path=/; HttpOnly; SameSite=Strict; Max-Age={TTL}"
                return self.reply(200, Set_Cookie=cookie + ("; Secure" if c["https"] else ""))
        key = None
        auths = h.get_all("Authorization", [])
        secret = token(s.home) if auths else None
        if not any(hmac.compare_digest(a.encode(), ("Bearer " + secret).encode()) for a in auths):
            # Not our token: fall back to the cookie. Parse it by hand, because cookies of
            # other local sites arrive too and SimpleCookie gives up on ones it dislikes.
            for part in ";".join(h.get_all("Cookie", [])).split(";"):
                name, sep, val = part.strip().partition("=")
                if sep and name == s.cookie:
                    key = digest(val)
            self.site_auth = [a for a in auths if secret not in a]
            if path == API + "send" or not key or not s.touch(key):
                if auths:
                    s.log("Invalid authorization from " + source)
                    time.sleep(1)
                elif read and not path.startswith(API):
                    return self.page("login", 401)
                return self.reply(401)
        if path in ("/_phone", "/_phone/") and read:
            return self.page("inbox")
        if path == API + "send" and self.command == "POST":
            return self.push(s, params)
        if path == API + "next" and self.command == "GET":
            after = int(params["after"][0])
            if after < -1:
                return self.reply(400)
            item = s.poll(after)
            if key and not s.touch(key):
                return self.reply(401)
            self.reply(200, item)
            if key:
                s.touch(key, item.get("latest", item["id"]))
            return
        if path.startswith(API + "audio/") and read:
            return self.audio(s, path)
        if path.startswith("/_phone/"):
            return self.reply(404)
        if not read and not c["allow_submit"]:
            return self.page("readonly", 403)
        if not c["target"]:
            return self.reply(302, Location="/_phone/") if path == "/" else self.reply(404)
        forward(self, c)

    def push(self, s, params):
        mime = self.headers.get_content_type()
        if mime == "application/json":
            data = self.body(65536)
            if data is None:
                return
            value = json.loads(data.decode())["text"]
            if not isinstance(value, str) or not value:
                return self.reply(400)
            if len(value) > 2000:
                return self.reply(413, "Text exceeds 2000 characters")
            value.encode()
            n = s.push(text=value)
        elif mime in AUDIO:
            data = self.body(LIMIT)
            if data is None:
                return
            title = params.get("title", [""])[0]
            if not good_title(title):
                title = ""
            n = s.push(data=data, mime=mime, title=title)
        else:
            return self.reply(415, "Unsupported audio type")
        self.reply(200, {"id": n})

    def audio(self, s, path):
        with s.cv:
            item = next((i for i in s.items if i.get("url") == path), None)
            if item:
                data = (s.inbox / (str(item["id"]) + ".bin")).read_bytes()
        if not item:
            return self.reply(404)
        length = len(data)
        headers = {"Accept_Ranges": "bytes"}
        if "Range" in self.headers:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers["Range"])
            if not match or not any(match.groups()):
                return self.reply(416, Content_Range=f"bytes */{length}")
            a, b = match.groups()
            start = int(a) if a else max(0, length - int(b))
            end = min(int(b), length - 1) if a and b else length - 1
            if start > end:
                return self.reply(416, Content_Range=f"bytes */{length}")
            headers["Content_Range"] = f"bytes {start}-{end}/{length}"
            return self.reply(206, data[start:end + 1], item["mime"], **headers)
        self.reply(200, data, item["mime"], **headers)
