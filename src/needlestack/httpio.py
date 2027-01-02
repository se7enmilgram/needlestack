"""HTTP/1.1 rules every component's server shares (stdlib http.server).

- A request's line and headers must all arrive within REQUEST_S (the handler's `timeout`) of the first byte being
  waited for, however they are dribbled, and its body within REQUEST_S plus its length at BODY_RATE (a deadline for
  the whole, checked on every read, not a timeout per read): a client that opens connections and dribbles
  (slowloris) can't hold a thread for long. A long response (SSE, MP3) calls streaming(h) once it is sure to
  stream: a stream writer may wait longer on a slow reader than a request may take to arrive. HEAD on a stream is
  head_only(h): headers, never a body.
- Server(..., max_connections=N): at most N connections at once (a thread each); past that, a connection gets a bare
  503 and is closed. The public component uses it.
- A body is read with read_body / json_body only. A Content-Length that isn't a plain non-negative integer is 400,
  one above the limit 413, a Transfer-Encoding 411, one that doesn't arrive in time 408.
- Any response sent while the body is still unread (those errors, a 401 or 404 before the body was wanted) says
  Connection: close and closes: the unread bytes would otherwise be parsed as the next request (desync).
- client_ip: the address behind trusted proxies, walking X-Forwarded-For from the right (the left is whatever the
  client wrote). net_key: the network a rate limit counts (an IPv6 /64: one subscriber's, however many addresses).
- Cross-site writes (cross_site): a LAN component refuses a POST/PUT/PATCH/DELETE that a browser sent from another
  site - an Origin that isn't this server's own (an address literal or localhost at this port) - and a body a page
  could send cross-site without asking first (form, multipart, text/plain, or no Content-Type). Components call each
  other server-side (no Origin, application/json), so only a browser tricked by another page is refused. The public
  component (its own CORS rules) and the console (its own session and same-origin checks) turn it off.
- DNS rebinding (host_ok): a page elsewhere can point its own name at a LAN address and then READ what answers
  there, Origin or not; the browser still says Host: that name. So a LAN component answers only a Host that no
  outsider can point at it: an address literal, localhost, a single-label name (Compose service names, a LAN
  host's short name), a name under a suffix kept for private use (LOCAL_SUFFIXES), or one in ALLOWED_HOSTS
  (load_config: [http] allowed_hosts plus the hosts [urls] and [console] components name). Anything else is 403.
  No Host at all (not a browser) passes. public turns it off (it answers the internet by name by design); the
  console runs host_ok itself, after its allow list, so a refused name gets a page saying what to add."""
from __future__ import annotations

import hmac
import io
import ipaddress
import json
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

REQUEST_S = 15
STREAM_S = 120
BODY_RATE = 64 * 1024     # bytes/s: the slowest a body may arrive on average (past the REQUEST_S every body gets)
LENGTH = re.compile(r"^[0-9]{1,12}$")


# names no outside DNS can point at a LAN address: mDNS, RFC 6761/8375 and ICANN's private-use .internal, and the
# customary (undelegated) .lan
LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".home.arpa", ".lan")
HOSTNAME = re.compile(r"^[a-z0-9_-]+(\.[a-z0-9_-]+)*$")
ALLOWED_HOSTS = ()        # set_allowed_hosts (contracts.load_config): names this install uses; "*.x.org" = under it
WRITES = ("POST", "PUT", "PATCH", "DELETE")
# the bodies a page may send to any site without a CORS preflight (the fetch spec's CORS-safelisted types)
SIMPLE_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data", "text/plain", "")


def own_origin(origin, port):
    """A page this server could have served: http(s)://<address literal or localhost>:<port>. A name is never own:
    DNS rebinding points an attacker's name at a LAN address, and the browser then says Origin: that name."""
    try:
        u = urlsplit(origin or "")
        p = u.port or {"http": 80, "https": 443}.get(u.scheme)
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or p != port or not u.hostname:
        return False
    return u.hostname == "localhost" or _addr(u.hostname) is not None


def cross_site(h, origins=()):
    """A write a browser sent from another site. -> None, or (status, message) to refuse it with."""
    if h.command not in WRITES:
        return None
    o = h.headers.get("Origin")
    if o is not None and o not in origins and not own_origin(o, h.server.server_address[1]):
        return 403, "cross-site request refused (LAN APIs take no browser requests from other sites)"
    has_body = bool(h.headers.get("Transfer-Encoding")) or (h.headers.get("Content-Length") or "0").strip() not in ("", "0")
    ctype = (h.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if has_body and ctype in SIMPLE_TYPES:
        return 415, "send the body as Content-Type: application/json"
    return None


def set_allowed_hosts(names):
    """The names, besides the built-in rule, that host_ok lets through (lower case, no trailing dot)."""
    global ALLOWED_HOSTS
    ALLOWED_HOSTS = tuple(sorted({n.strip().lower().rstrip(".") for n in names if n and n.strip()}))


def host_ok(host, allowed=None):
    """Whether a LAN component answers a request with this Host header (see the module's DNS rebinding rule)."""
    if host is None or not host.strip():
        return True                                   # not a browser: it always says which host it asked
    h = host.strip().lower()
    if h.startswith("["):                             # [v6]:port
        name, _, rest = h[1:].partition("]")
        return (not rest or re.fullmatch(r":[0-9]{1,5}", rest) is not None) and _addr(name) is not None
    name, sep, port = h.rpartition(":")
    if not sep:
        name = h
    elif not port.isdigit():
        return False
    name = name.rstrip(".")
    if _addr(name) is not None:
        return True
    if not HOSTNAME.match(name):
        return False
    if "." not in name or name == "localhost" or name.endswith(LOCAL_SUFFIXES):
        return True
    for a in ALLOWED_HOSTS if allowed is None else allowed:
        if name == a or (a.startswith("*.") and name.endswith(a[1:])):
            return True
    return False


class _DeadlineReader(io.RawIOBase):
    """The connection's reads, each given only what is left of the handler's deadline (none: its plain timeout)."""

    def __init__(self, sock, h):
        self.sock, self.h = sock, h

    def readable(self):
        return True

    def readinto(self, b):
        d = self.h._deadline
        if d is None:
            return self.sock.recv_into(b)
        left = d - time.monotonic()
        if left <= 0:
            raise TimeoutError("the request took too long to arrive")
        self.sock.settimeout(min(left, self.h.timeout or left))
        try:
            return self.sock.recv_into(b)
        finally:
            self.sock.settimeout(self.h.timeout)      # writes keep the plain timeout


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_S
    _unread = False
    _deadline = None
    cross_site_check = True           # refuse cross-site browser writes (cross_site); public and console: their own
    host_check = True                 # answer only a Host no outsider can point here (host_ok); public and console: off

    def setup(self):
        super().setup()
        self.rfile.close()                             # the plain makefile (the socket stays open)
        self.rfile = io.BufferedReader(_DeadlineReader(self.connection, self))

    def handle_one_request(self):
        self._deadline = time.monotonic() + (self.timeout or REQUEST_S)     # the line and headers, all of them
        super().handle_one_request()

    def parse_request(self):
        self._unread = False
        ok = super().parse_request()
        self._deadline = None                          # read_body sets the body's own
        if ok:
            self._unread = bool(self.headers.get("Transfer-Encoding")) or \
                (self.headers.get("Content-Length") or "0").strip() not in ("", "0")
            bad = cross_site(self) if self.cross_site_check else None
            if not bad and self.host_check and not host_ok(self.headers.get("Host")):
                bad = 403, ("this component doesn't answer to that name (DNS rebinding guard): use its address, or "
                            "add the name to [http] allowed_hosts")
            if bad:
                self._refuse(*bad)
                return False
        return ok

    def _refuse(self, code, message):
        data = json.dumps({"error": message}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()                # the body is unread: Connection: close
        self.wfile.write(data)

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
    h._deadline = time.monotonic() + (getattr(h, "timeout", None) or REQUEST_S) + n / BODY_RATE
    try:
        data = h.rfile.read(n) if n else b""
    except (TimeoutError, socket.timeout):
        h.close_connection = True
        return None, (408, "the body took too long to arrive")
    finally:
        h._deadline = None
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
    h._deadline = None
    h.timeout = STREAM_S
    try:
        h.connection.settimeout(STREAM_S)
    except (AttributeError, OSError):
        pass


BUSY = b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\nRetry-After: 10\r\n\r\n"


class Server(ThreadingHTTPServer):
    """ThreadingHTTPServer with daemon threads and, with max_connections, at most that many connections at once."""
    daemon_threads = True

    def __init__(self, address, handler, max_connections=None):
        self._slots = threading.BoundedSemaphore(max_connections) if max_connections else None
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if self._slots is not None and not self._slots.acquire(blocking=False):
            try:                                       # a fresh socket's buffer takes these bytes at once
                request.settimeout(1)
                request.sendall(BUSY)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            if self._slots is not None:
                self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            if self._slots is not None:
                self._slots.release()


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


def in_networks(ip, nets):
    """Whether address `ip` (a str; IPv4-mapped IPv6 as IPv4) is in one of `nets`."""
    a = _addr(ip or "")
    return a is not None and any(a in n for n in nets if n.version == a.version)


def default_gateway(route="/proc/net/route"):
    """This host's (this container's) IPv4 default gateway, from the kernel's routing table; None if there isn't one.
    Under Docker it is the bridge's address, where docker-proxy's connections come from."""
    try:
        with open(route) as f:
            for line in f.readlines()[1:]:
                x = line.split()
                if len(x) > 3 and x[1] == "00000000" and int(x[3], 16) & 2:       # destination 0/0, RTF_GATEWAY
                    return str(ipaddress.IPv4Address(bytes.fromhex(x[2])[::-1]))
    except (OSError, ValueError):
        pass
    return None


def client_ip(peer, forwarded, proxies, trust_peer=False):
    """The client's address. X-Forwarded-For counts only from a trusted peer (in `proxies`, or `trust_peer`), and
    then from the right: each trusted hop appended what it saw, so the first address not in `proxies` is the
    client; anything left of it the client may have written itself."""
    if not forwarded or not (trust_peer or in_networks(peer, proxies)):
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
