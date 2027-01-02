"""Component status and actions: the two operations every component serves (x-component "any" in openapi.json).

    GET  /component/status            (lan)   -> component_status
    POST /component/actions/{action}  (admin) -> component_action_result

Heartbeat is not reported here: whoever asks (the console) measures it -- did status answer, in time, matching the
contract. A component that is down can't say so. What a component reports is `active`, one of three states, each
with a reason (decision 60):

    green   doing what it was told to do -- including "off" when it was told to be off
    yellow  working, but idle or only partly doing its job
    red     told to do something it can't: needs you

Every component accepts `restart` (it answers, then exits; Docker / systemd start it again). Others are its own.

Actions take the admin token, except public's (ACTION_TOKENS): the internet-facing component never holds the
admin token, so its actions take the public token it holds anyway, and whoever runs them (the console, the
publisher's purge, `needlestack status public ...`) sends that one (action_token)."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

import needlestack

STATES = ("green", "yellow", "red")
EXIT_CODE = 3
STATUS_PATH = "/component/status"
ACTIONS_PATH = "/component/actions/"


# the token a component's actions take instead of the admin token: {component name: env var}
ACTION_TOKENS = {"public": "NEEDLESTACK_PUBLIC_TOKEN"}


def action_token(name, admin_token, env=None):
    """The token to send to component `name`'s actions: its own (ACTION_TOKENS), else the admin token."""
    var = ACTION_TOKENS.get(name)
    if var is None:
        return admin_token
    return (os.environ if env is None else env).get(var) or None


class Refused(Exception):
    """An action that can't run now (409), e.g. resetting a screen that isn't plugged in."""


class Action:
    def __init__(self, id, label, run=None, confirm=None, restarts=False):
        """run() -> a message for the person who asked; raise Refused when it can't run now. confirm = the question
        the console asks first (None = no question)."""
        self.id, self.label, self.run, self.confirm, self.restarts = id, label, run, confirm, restarts

    def describe(self):
        return {"id": self.id, "label": self.label, **({"confirm": self.confirm} if self.confirm else {})}


def restart_action(confirm="Restart it? It's unavailable for a few seconds."):
    return Action("restart", "Restart service", confirm=confirm, restarts=True)


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class Component:
    def __init__(self, name, active=None, actions=(), clock=time.time, exit=None, exit_after_s=0.5):
        """active() -> (state, reason) or (state, reason, details): details = [(label, value)] or
        [(label, value, state)]. An exception in it is reported as red, never raised."""
        self.name, self.clock, self.started = name, clock, clock()
        self._active = active or (lambda: ("green", "running"))
        self._exit = exit or _exit
        self.exit_after_s = exit_after_s
        self.actions = {"restart": restart_action()}
        for a in actions:
            self.actions[a.id] = a

    def status(self):
        try:
            got = tuple(self._active())
            state, reason = got[0], str(got[1])
            details = got[2] if len(got) > 2 else []
            if state not in STATES or not reason:
                raise ValueError(f"bad active state {got[:2]!r}")
        except Exception as e:
            state, reason, details = "red", f"status check failed: {type(e).__name__}: {e}", []
        now = self.clock()
        return {"component": self.name, "version": getattr(needlestack, "__version__", "unknown"), "started_at": _iso(self.started),
                "uptime_s": max(0, int(now - self.started)),
                "active": {"state": state, "reason": reason},
                "details": [_detail(d) for d in details],
                "actions": [a.describe() for a in self.actions.values()]}

    def act(self, action_id):
        """-> (http status, body)."""
        a = self.actions.get(action_id)
        if a is None:
            return 404, {"error": f"{self.name} has no action {action_id!r}"}
        if a.restarts:
            threading.Timer(self.exit_after_s, self._exit, (EXIT_CODE,)).start()
            return 202, {"action": a.id, "ok": True, "message": f"{self.name} is restarting", "restarting": True}
        try:
            msg = a.run() or "done"
        except Refused as e:
            return 409, {"error": str(e) or "can't do that now"}
        except Exception as e:
            print(f"component action {a.id}: {type(e).__name__}: {e}", flush=True)
            return 500, {"error": f"{a.id} failed: {e}"}
        return 200, {"action": a.id, "ok": True, "message": str(msg), "restarting": False}

    # ---------- HTTP ----------
    def answer(self, h, token, token_name="admin token"):
        """Answer the request on BaseHTTPRequestHandler `h` if it is for /component/...; -> True if it was."""
        path = urlsplit(h.path).path
        if path == STATUS_PATH:
            if h.command not in ("GET", "HEAD"):
                _send(h, 405, {"error": "use GET"})
            else:
                _send(h, 200, self.status())
            return True
        if not path.startswith(ACTIONS_PATH):
            return False
        aid = unquote(path[len(ACTIONS_PATH):])
        if h.command != "POST" or "/" in aid or not aid:
            _send(h, 405 if aid and "/" not in aid else 404, {"error": "use POST /component/actions/{action}"})
            return True
        from needlestack import httpio
        from needlestack.httpio import read_body
        read_body(h, 4096)                               # no body expected; one left unread closes the connection
        auth = h.headers.get("Authorization") or ""
        if not httpio.bearer_ok(auth, token):
            _send(h, 401, {"error": f"{token_name} required"})
            return True
        _send(h, *self.act(aid))
        return True


def _detail(d):
    out = {"label": str(d[0]), "value": "" if d[1] is None else str(d[1])}
    if len(d) > 2 and d[2] in STATES:
        out["state"] = d[2]
    return out


def _send(h, code, body):
    data = json.dumps(body, ensure_ascii=False).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(data)))
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    if h.command != "HEAD":
        h.wfile.write(data)


def _exit(code):
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def serve(comp, listen, token=None, token_name="admin token"):
    """A server answering only the component operations (for a component with no HTTP API of its own: the panel).
    Its actions take `token` (token_name says which, in a 401)."""
    from http.server import ThreadingHTTPServer
    from needlestack.httpio import Handler

    class H(Handler):
        server_version = f"needlestack-{comp.name}/0"

        def log_message(self, fmt, *args):
            pass

        def _dispatch(self):
            if not comp.answer(self, token, token_name):
                _send(self, 404, {"error": "no such operation"})

        do_GET = do_HEAD = do_POST = _dispatch

    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), H)
    srv.daemon_threads = True
    return srv


# ---------- asking (the console, `needlestack status`) ----------

def stay_off(name, reason, listen, token=None, log=None, serve_fn=None):
    """A component its config switches off: it says why, then keeps answering its status (green, off by choice), so a
    supervisor (a systemd unit, a Compose restart policy) sees it running instead of restarting it in a loop. A
    restart action brings it back with a changed config. No listen address: it just exits 0."""
    (log or (lambda *x: print(*x, file=sys.stderr, flush=True)))(f"{name}: {reason}")
    if not listen:
        return 0
    (serve_fn or serve)(Component(name, lambda: ("green", reason)), listen, token).serve_forever()
    return 0


def configured(cfg):
    """{name: base URL} of the components this install has (decision 111): [console] components if set, else the
    [urls] entries written in needlestack.toml (not the defaults: a default address is no sign a component exists),
    the stream excepted (it is an audio URL, not a component). The console shows only these, and `needlestack status`
    asks only these."""
    named = (cfg.get("console") or {}).get("components") or {}
    if named:
        return dict(named)
    given = (cfg.get("_given") or {}).get("urls") or {}
    return {k.replace("_", "-"): cfg["urls"][k] for k in given if k != "stream"}


def probe(base, timeout=3.0, opener=None, clock=time.monotonic):
    """One component's status as its caller sees it: {"heartbeat": bool, "ms": int, "status": dict|None, "error": str|None}.
    Heartbeat = it answered 200 in time with a body matching the contract (tolerantly)."""
    import urllib.request
    import needlestack.contracts as vc
    t0 = clock()
    try:
        with (opener or urllib.request.urlopen)(base.rstrip("/") + STATUS_PATH, timeout=timeout) as r:
            body = json.loads(r.read(256 * 1024) or b"null")
        errs = vc.errors("api#/$defs/component_status", body, mode="tolerant")
        if errs:
            return {"heartbeat": False, "ms": int((clock() - t0) * 1000), "status": None,
                    "error": f"answer doesn't match the contract: {errs[0]}"}
        return {"heartbeat": True, "ms": int((clock() - t0) * 1000), "status": body, "error": None}
    except Exception as e:
        msg = getattr(e, "reason", None) or e
        return {"heartbeat": False, "ms": int((clock() - t0) * 1000), "status": None, "error": f"{type(e).__name__}: {msg}"}


def probe_all(targets, timeout=3.0, opener=None):
    """{name: probe} for {name: base url}, in parallel (one slow component doesn't hold up the rest)."""
    from concurrent.futures import ThreadPoolExecutor
    if not targets:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as ex:
        futs = {n: ex.submit(probe, u, timeout, opener) for n, u in targets.items()}
        return {n: f.result() for n, f in futs.items()}


def run(base, action, token, timeout=10.0):
    """POST an action -> (http status, body)."""
    from needlestack import cli
    from urllib.parse import quote
    return cli.call(base, "POST", ACTIONS_PATH + quote(action, safe=""), None, token, timeout=timeout)
