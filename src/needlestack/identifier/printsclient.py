"""The identifier's side of the fingerprint store (docs/prints.md, docs/api.md#prints).

``HttpPrints`` calls a store over HTTP; ``LocalPrints`` calls a ``PrintsService`` in-process (tests, a single-host
install). Both raise ``Unavailable`` when the store can't answer now (unreachable, 5xx: try later) and ``Rejected``
for a 4xx. ``Building`` is one play being stored: prints go out in numbered batches from a sender thread (so a slow
store never holds up the audio), retried until stored; a batch already stored is acknowledged, never added twice.
``stop(timeout)`` gives up after ``timeout`` and hands back what the store never took (``left()``), for the caller
to keep (the identifier's spool, or its resume file) and send later with ``requeue``.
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
    """A play being stored. add() every chunk's prints (any thread may read recent()); flush(wait, timeout) pushes
    what's queued; the sender retries a batch until the store takes it (a store restart loses nothing) or until
    stop() gives up; what was never taken is left()."""

    def __init__(self, client, play_id, step_s, next_seq=0, sync=False, log=print, retry_s=5.0):
        self.client, self.id, self.step_s, self.log = client, play_id, step_s, log
        self.seq, self.pending, self.count = next_seq, [], 0
        self.ring = collections.deque()
        self.lock = threading.Lock()
        self.sync, self.retry_s = sync, retry_s
        self.q = None if sync else queue.Queue()
        self.failed = None            # the last delivery error (shown in status)
        self.unsent = {}              # seq -> batch queued and not yet taken by the store
        self._ulock = threading.Lock()
        self._quit = threading.Event()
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
            with self._ulock:
                self.unsent[self.seq] = batch
            self.seq += 1
            if not self.sync:
                self.q.put(item)
        if self.sync:                   # everything the store hasn't taken, oldest first: it refuses a batch out of
            for item in self.left():    # order, so one it missed goes again before the next (Unavailable: kept)
                self._send(item)

    def _send(self, item):
        seq, batch = item
        while not self._quit.is_set():
            try:
                self.client.add_prints(self.id, seq, batch)
                self.failed = None
                self._taken(seq)
                return True
            except Unavailable as e:
                self.failed = str(e)
                if self.sync:
                    raise
                self._quit.wait(self.retry_s)
            except Rejected as e:                       # 404/409: the play is gone or closed: nothing to retry
                self.failed = str(e)
                self.log(f"identifier: play {self.id}: batch {seq} refused ({e}); dropped")
                self._taken(seq)
                return False
        return False                                    # stop() gave up: it stays in unsent

    def _taken(self, seq):
        with self._ulock:
            self.unsent.pop(seq, None)

    def left(self):
        """-> [(seq, batch)] queued and never taken by the store, in order."""
        with self._ulock:
            return sorted(self.unsent.items())

    def requeue(self, items):
        """Batches a previous run never got stored (its resume file), sent before anything new."""
        for seq, batch in items:
            with self._ulock:
                self.unsent[seq] = batch
            self.seq = max(self.seq, seq + 1)
            if not self.sync:
                self.q.put((seq, batch))
        if self.sync:                   # all kept first: the store going away halfway loses none of them
            for item in self.left():
                self._send(item)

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

    def flush(self, wait=True, timeout=None):
        """Queue what's pending; with wait, until the store has taken it all, at most timeout s. -> True when it has."""
        self._queue()
        if not wait or self.q is None:
            return not self.unsent
        end = None if timeout is None else time.monotonic() + timeout
        with self.q.all_tasks_done:
            while self.q.unfinished_tasks:
                rem = None if end is None else end - time.monotonic()
                if rem is not None and rem <= 0:
                    return False
                self.q.all_tasks_done.wait(rem)
        return not self.unsent

    def stop(self, timeout=None):
        """Flush (at most timeout s), then end the sender. -> left(): what the store never took."""
        try:
            if not self.flush(wait=True, timeout=timeout):
                self._quit.set()
        finally:
            if self.q is not None:
                self.q.put(None)
        return self.left()


class StagingBuilding(Building):
    """Staging mode: lookups only; nothing is stored."""

    def __init__(self, play_id, step_s, log=print):
        super().__init__(None, play_id, step_s, sync=True, log=log)

    def _queue(self):
        self.pending = []

    def flush(self, wait=True, timeout=None):
        self.pending = []
        return True

    def stop(self, timeout=None):
        self.pending = []
        return []
