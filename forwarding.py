"""Single-origin loopback HTTP relay."""
import http.client
import re
import socket
from urllib.parse import urlsplit

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
       "te", "trailer", "transfer-encoding", "upgrade", "proxy-connection"}
TARGET_TIMEOUT = 120  # Seconds to wait for the site to answer or send more.
REACHED = {}  # Last loopback address that worked for each target.


def target_url(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?/?", value):
        raise ValueError("Target must be a loopback HTTP origin.")
    u = urlsplit(value)
    if u.port == 0:
        raise ValueError("Invalid target port")
    return u


def connect(u):
    port = u.port or 80
    # Pin localhost to loopback even if local name resolution is misconfigured.
    hosts = {"localhost": ["127.0.0.1", "::1"], "::1": ["::1"]}.get(u.hostname, ["127.0.0.1"])
    # A refused loopback connect takes about 2 s on Windows, so try the last good one first.
    hosts.sort(key=lambda host: host != REACHED.get((u.hostname, port)))
    for host in hosts:
        conn = http.client.HTTPConnection(host, port, timeout=TARGET_TIMEOUT)
        try:
            conn.connect()
        except OSError:
            conn.close()
            if host == hosts[-1]:
                raise
        else:
            REACHED[u.hostname, port] = host
            return conn


def blocked(headers):
    return HOP | {v.strip().lower() for line in headers.get_all("Connection", [])
                  for v in line.split(",")}


def clean_cookies(lines):
    return "; ".join(part.strip() for line in lines for part in line.split(";")
                     if not part.strip().lower().startswith("phone_bridge_"))


def rewrite_pattern(port):
    suffix = rb"(?::80)?" if port == 80 else b":" + str(port).encode()
    return re.compile(rb"http://(?:localhost|127\.0\.0\.1|\[::1\])" + suffix +
                      rb"(?=[/?#\s'\"<>)]|$)", re.I)


def relative(match):
    # Avoid a scheme-relative redirect for a double slash path.
    rest = match.string[match.end():match.end() + 2]
    if rest.startswith(b"//"):
        return b"/."
    return b"" if rest.startswith(b"/") else b"/"


def stream(response, output, pattern):
    pending = b""
    while True:
        chunk = response.read1(65536)  # Pass on what has arrived.
        if not chunk:
            if pending:
                output.write(pattern.sub(relative, pending))
            return
        if not pattern:
            output.write(chunk)
            continue
        data = pending + chunk
        cut = max(0, len(data) - 64)
        for m in pattern.finditer(data, max(0, cut - 64)):
            if m.start() < cut <= m.end() + 1:
                cut = m.start()
                break
        output.write(pattern.sub(relative, data[:cut]))
        pending = data[cut:]


def forward(handler, cfg):
    h = handler.headers
    if ("Upgrade" in h or h.get("Sec-Fetch-Dest", "").lower() == "serviceworker"
            or "Service-Worker" in h or handler.command in ("CONNECT", "TRACE")):
        return handler.reply(403, "Unsupported request")
    u = target_url(cfg["target"])
    skip = blocked(h) | {"host", "authorization", "cookie", "accept-encoding",
                         "origin", "content-length", "expect"}
    headers = {k: v for k, v in h.items() if k.lower() not in skip}
    headers.update({"Host": u.netloc, "Accept-Encoding": "identity", "Connection": "close"})
    if handler.site_auth:
        headers["Authorization"] = handler.site_auth[0]
    cookies = clean_cookies(h.get_all("Cookie", []))
    if cookies:
        headers["Cookie"] = cookies
    if "Origin" in h:
        headers["Origin"] = "http://" + u.netloc
    size = int(h.get("Content-Length", "0"))
    if size < 0:
        return handler.reply(400)
    if "Content-Length" in h:
        headers["Content-Length"] = str(size)
    started = False
    conn = None
    try:
        try:
            conn = connect(u)
        except OSError:
            return handler.page("offline", 502)
        conn.request(handler.command, handler.path, headers=headers)
        while size:
            block = handler.rfile.read(min(65536, size))
            if not block:
                return
            handler.unread -= len(block)
            conn.send(block)
            size -= len(block)
        with conn.getresponse() as response:
            pattern = rewrite_pattern(u.port or 80)
            html = (response.headers.get_content_type() == "text/html"
                    and response.status != 206
                    and response.getheader("Content-Encoding", "identity") == "identity")
            skip = blocked(response.headers) | {"service-worker-allowed"}
            if html:
                skip.update(("content-length", "etag", "content-md5"))
            started = True
            handler.send_response_only(response.status)
            for name, value in response.getheaders():
                lower = name.lower()
                if lower in skip or "\r" in value or "\n" in value:
                    continue
                if lower == "set-cookie" and value.lstrip().lower().startswith("phone_bridge_"):
                    continue
                if lower == "location":
                    value = pattern.sub(relative, value.encode("latin1"), count=1).decode("latin1")
                handler.send_header(name, value)
            handler.send_header("Connection", "close")
            handler.end_headers()
            if handler.command != "HEAD":
                stream(response, handler.wfile, pattern if html else None)
    except (BrokenPipeError, ConnectionResetError):
        if not started:
            handler.page("offline", 502)
    except socket.timeout:
        if not started:
            handler.page("slow", 504)
    except (OSError, http.client.HTTPException):
        if not started:
            handler.page("offline", 502)
    finally:
        if conn:
            conn.close()
