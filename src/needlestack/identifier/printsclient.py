"""The identifier's side of the fingerprint store (docs/prints.md, docs/api.md#prints).

``HttpPrints`` calls a store over HTTP; ``LocalPrints`` calls a ``PrintsService`` in-process (tests, a single-host
install). Both raise ``Unavailable`` when the store can't answer now (unreachable, 5xx: try later) and ``Rejected``
for a 4xx. ``Building`` is one play being stored: prints go out in numbered batches from a sender thread (so a slow
store never holds up the audio), retried until stored; a batch already stored is acknowledged, never added twice.
``StagingBuilding`` keeps a play's recent prints for lookups and stores nothing (``[identifier] mode = "staging"``).
"""
from __future__ import annotations

import collections
import json
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BATCH = 2000          # prints per addPrints call
QUERY_HORIZON_S = 15  # recent prints kept for lookups


class Unavailable(Exception):
    pass


class Rejected(Exception):
    def __init__(self, code, msg):
        super().__init__(f"{code}: {msg}")
        self.code = code


class HttpPrints:
    def __init__(self, base, token=None, timeout=20, opener=None):
        self.base, self.token, self.timeout = base.rstrip("/"), token, timeout
        self.opener = opener or urllib.request.urlopen

    def _call(self, method, path, body=None, timeout=None):
        h = {"Content-Type": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.base + path, method=method, headers=h,
                                     data=None if body is None else json.dumps(body).encode())
        try:
            with self.opener(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error") or e.reason
            except Exception:
                msg = e.reason
            if e.code >= 500:
                raise Unavailable(f"prints answered {e.code}: {msg}") from None
            raise Rejected(e.code, msg) from None
        except OSError as e:
            raise Unavailable(f"prints unreachable: {e}") from None

    def open_play(self, key, started, engine):
        return self._call("POST", "/plays", {"key": key, "started": started, "engine": engine})

    def add_prints(self, play_id, seq, prints):
        return self._call("POST", f"/plays/{play_id}/prints", {"seq": seq, "prints": prints})

    def close_play(self, play_id, body):
        return self._call("POST", f"/plays/{play_id}/close", body, timeout=120)

    def split_play(self, play_id, at_s):
        return self._call("POST", f"/plays/{play_id}/split", {"at_s": at_s}, timeout=120)

    def join_plays(self, play_id, plays, record_id=None, side=None):
        body = {"plays": list(plays), **({"record_id": record_id} if record_id else {}), **({"side": side} if side else {})}
        return self._call("POST", f"/plays/{play_id}/join", body, timeout=120)

    def query(self, prints, record_id=None, exclude_play=None, learn=True, min_rare=None):
        body = {"prints": prints[-5000:]}
        if record_id:
            body["record_id"] = record_id
        if exclude_play:
            body["exclude_play"] = exclude_play
        if not learn:
            body["learn"] = False
        if min_rare:
            body["min_rare"] = int(min_rare)
        return self._call("POST", "/query", body, timeout=30)

    def sides(self, record_id):
        return self._call("GET", "/sides?" + urllib.parse.urlencode({"record_id": record_id}))

    def log(self, entries):
        return self._call("POST", "/log", {"entries": entries[:500]})

    def labelled(self):
        return len(self._call("GET", "/plays?status=labelled").get("plays") or [])


class LocalPrints:
    """The same calls against a PrintsService in this process."""

    def __init__(self, svc):
        self.svc = svc

    @staticmethod
    def _out(res):
        code, body = res
        if code >= 500:
            raise Unavailable(f"prints answered {code}: {body}")
        if code >= 400:
            raise Rejected(code, (body or {}).get("error"))
        return body

    def open_play(self, key, started, engine):
        return self._out(self.svc.openPlay({"key": key, "started": started, "engine": engine}))

    def add_prints(self, play_id, seq, prints):
        return self._out(self.svc.addPrints(play_id, {"seq": seq, "prints": prints}))

    def close_play(self, play_id, body):
        return self._out(self.svc.closePlay(play_id, body))

    def split_play(self, play_id, at_s):
        return self._out(self.svc.splitPlay(play_id, {"at_s": at_s}))

    def join_plays(self, play_id, plays, record_id=None, side=None):
        body = {"plays": list(plays), **({"record_id": record_id} if record_id else {}), **({"side": side} if side else {})}
        return self._out(self.svc.joinPlays(play_id, body))

    def query(self, prints, record_id=None, exclude_play=None, learn=True, min_rare=None):
        body = {"prints": prints[-5000:]}
        if record_id:
            body["record_id"] = record_id
        if exclude_play:
            body["exclude_play"] = exclude_play
        if not learn:
            body["learn"] = False
        if min_rare:
            body["min_rare"] = int(min_rare)
        return self._out(self.svc.queryPrints(body))

    def sides(self, record_id):
        return self._out(self.svc.listSides(record_id))

    def log(self, entries):
        return self._out(self.svc.logIdentifications({"entries": entries[:500]}))

    def labelled(self):
        return len(self._out(self.svc.listPlays("labelled")).get("plays") or [])


class Building:
    """A play being stored. add() every chunk's prints (any thread may read recent()); flush(wait) pushes what's
    queued; the sender retries a batch until the store takes it (a store restart loses nothing)."""

    def __init__(self, client, play_id, step_s, next_seq=0, sync=False, log=print, retry_s=5.0):
        self.client, self.id, self.step_s, self.log = client, play_id, step_s, log
        self.seq, self.pending, self.count = next_seq, [], 0
        self.ring = collections.deque()
        self.lock = threading.Lock()
        self.sync, self.retry_s = sync, retry_s
        self.q = None if sync else queue.Queue()
        self.failed = None            # the last delivery error (shown in status)
        if not sync:
            threading.Thread(target=self._sender, daemon=True, name=f"prints-{play_id}").start()

    def add(self, raws, t_s):
        with self.lock:
            self.ring.extend(raws)
            lo = (t_s - QUERY_HORIZON_S) / self.step_s
            while self.ring and self.ring[0][0] < lo:
                self.ring.popleft()
        self.pending += raws
        self.count += len(raws)
        if len(self.pending) >= BATCH:
            self._queue()

    def recent(self, secs, t_s):
        lo = (t_s - secs) / self.step_s
        with self.lock:
            return [r for r in self.ring if r[0] >= lo]

    def _queue(self):
        while self.pending:
            batch, self.pending = self.pending[:BATCH], self.pending[BATCH:]
            item = (self.seq, batch)
            self.seq += 1
            if self.sync:
                self._send(item)
            else:
                self.q.put(item)

    def _send(self, item):
        seq, batch = item
        while True:
            try:
                self.client.add_prints(self.id, seq, batch)
                self.failed = None
                return True
            except Unavailable as e:
                self.failed = str(e)
                if self.sync:
                    raise
                time.sleep(self.retry_s)
            except Rejected as e:                       # 404/409: the play is gone or closed: nothing to retry
                self.failed = str(e)
                self.log(f"identifier: play {self.id}: batch {seq} refused ({e}); dropped")
                return False

    def _sender(self):
        while True:
            item = self.q.get()
            if item is None:
                self.q.task_done()
                return
            try:
                self._send(item)
            finally:
                self.q.task_done()

    def flush(self, wait=True):
        self._queue()
        if wait and self.q is not None:
            self.q.join()

    def stop(self):
        self.flush(wait=True)
        if self.q is not None:
            self.q.put(None)


class StagingBuilding(Building):
    """Staging mode: lookups only; nothing is stored."""

    def __init__(self, play_id, step_s, log=print):
        super().__init__(None, play_id, step_s, sync=True, log=log)

    def _queue(self):
        self.pending = []

    def flush(self, wait=True):
        self.pending = []

    def stop(self):
        self.pending = []
