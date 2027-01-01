"""HTTP/1.1 rules every component's server shares (stdlib http.server).

- A request must arrive within REQUEST_S (the handler's socket timeout): a client that opens connections and
  dribbles (slowloris) can't hold a thread each forever. A long response (SSE, MP3) calls streaming(h) once it is
  sure to stream: a stream writer may wait longer on a slow reader than a request may take to arrive. HEAD on a
  stream is head_only(h): headers, never a body.
- A body is read with read_body / json_body only. A Content-Length that isn't a plain non-negative integer is 400,
  one above the limit 413, a Transfer-Encoding 411.
- Any response sent while the body is still unread (those errors, a 401 or 404 before the body was wanted) says
  Connection: close and closes: the unread bytes would otherwise be parsed as the next request (desync).
- client_ip: the address behind trusted proxies, walking X-Forwarded-For from the right (the left is whatever the
  client wrote). net_key: the network a rate limit counts (an IPv6 /64: one subscriber's, however many addresses)."""
from __future__ import annotations

import hmac
import ipaddress
import json
import re
from http.server import BaseHTTPRequestHandler

REQUEST_S = 15
STREAM_S = 120
LENGTH = re.compile(r"^[0-9]{1,12}$")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_S
    _unread = False

    def parse_request(self):
        self._unread = False
        ok = super().parse_request()
        if ok:
            self._unread = bool(self.headers.get("Transfer-Encoding")) or \
                (self.headers.get("Content-Length") or "0").strip() not in ("", "0")
        return ok

    def handle_expect_100(self):
        self._unread, unread = False, self._unread       # "100 Continue" asks for the body: no close on it
        ok = super().handle_expect_100()
        self._unread = unread
        return ok

    def end_headers(self):
        if self._unread:                  # answering before the body was read: never parse it as a request
            self._unread = False
            self.send_header("Connection", "close")      # also sets close_connection
        super().end_headers()


def read_body(h, limit):
    """-> (bytes, None), or (None, (status, message)) for an error to answer (the connection then closes)."""
    if h.headers.get("Transfer-Encoding"):
        return None, (411, "send a Content-Length")
    raw = (h.headers.get("Content-Length") or "0").strip()
    if not LENGTH.match(raw):
        return None, (400, "bad Content-Length")
    n = int(raw)
    if n > limit:
        return None, (413, "body too large")
    data = h.rfile.read(n) if n else b""
    if len(data) < n:
        h.close_connection = True
        return None, (400, "body cut short")
    h._unread = False
    return data, None


def json_body(h, limit):
    """-> (parsed JSON (None for no body), None), or (None, (status, message))."""
    data, err = read_body(h, limit)
    if err:
        return None, err
    try:
        return json.loads(data or b"null"), None
    except ValueError:
        return None, (400, "body is not JSON")


def streaming(h):
    """This response streams (SSE, audio): it ends when either side closes, and may wait on a slow reader."""
    h.close_connection = True
    try:
        h.connection.settimeout(STREAM_S)
    except (AttributeError, OSError):
        pass


def head_only(h, ctype, extra=()):
    """HEAD on a stream (SSE, audio): the headers a GET would get, then done. -> True when answered (a GET: False, go
    on and stream). A HEAD never opens the stream, takes a reader's place or waits for data."""
    if h.command != "HEAD":
        return False
    h.send_response(200)
    h.send_header("Content-Type", ctype)
    h.send_header("Cache-Control", "no-store")
    for k, v in extra:
        h.send_header(k, v)
    h.end_headers()
    return True


def _addr(s):
    try:
        a = ipaddress.ip_address(s.strip())
    except (ValueError, AttributeError):
        return None
    return a.ipv4_mapped if a.version == 6 and a.ipv4_mapped else a


def client_ip(peer, forwarded, proxies, trust_peer=False):
    """The client's address. X-Forwarded-For counts only from a trusted peer (in `proxies`, or `trust_peer`), and
    then from the right: each trusted hop appended what it saw, so the first address not in `proxies` is the
    client; anything left of it the client may have written itself."""
    p = _addr(peer)
    if not forwarded or not (trust_peer or (p is not None and any(p in n for n in proxies if n.version == p.version))):
        return peer
    last = peer
    for hop in reversed(forwarded.split(",")):
        a = _addr(hop)
        if a is None:                     # not an address: stop at the hop that passed it on
            return last
        last = str(a)
        if not any(a in n for n in proxies if n.version == a.version):
            return last
    return last


def net_key(ip):
    """A rate limit's key: an IPv6 address's /64, an IPv4 address as is (anything else as given)."""
    a = _addr(ip or "")
    if a is None:
        return ip
    return str(ipaddress.ip_network(f"{a}/64", strict=False)) if a.version == 6 else str(a)


def bearer_ok(auth, token):
    """Whether an Authorization header carries `token`. Compared as bytes: compare_digest raises on a non-ASCII str,
    and a header is whatever the client sent."""
    if not token:
        return False
    return hmac.compare_digest((auth or "").encode("utf-8", "surrogateescape"), f"Bearer {token}".encode())
