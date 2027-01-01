"""Visits (decision 84): one small beacon per page load, `postVisit` {v: a random visitor id the page keeps, p: path,
r: referrer}. When `[public] visits` is on, each becomes one PRIVATE JSON line in the service log (address, user
agent, whether it came from home or the tailnet) for the owner's own logs; never served, never an event. At most
PER_ADDRESS_PER_MIN per address (an IPv6 /64), so a flood can't fill the log. Accuracy isn't the point; noticing traffic is."""
from __future__ import annotations

import ipaddress
import json
import threading
import time
from datetime import datetime, timezone

from needlestack.httpio import net_key

from .listeners import TAILNET, home

PER_ADDRESS_PER_MIN = 20
MAX_NETS = 5000                                           # networks remembered (the longest quiet is forgotten first)


def tailnet(ip):
    try:
        return any(ipaddress.ip_address(ip) in n for n in TAILNET)
    except ValueError:
        return False


class Visits:
    def __init__(self, cfg, log=print, clock=time.monotonic):
        self.on, self.log, self.clock = cfg["public"]["visits"], log, clock
        self.lock = threading.Lock()
        self.recent = {}                                   # address -> times in the last minute

    def visit(self, ip, ua, body):
        """postVisit -> status (204 whether or not the line was written: a beacon never hears back)."""
        if not self.on:
            return 404
        t, net = self.clock(), net_key(ip)
        with self.lock:
            hits = [x for x in self.recent.pop(net, []) if t - x < 60]
            if len(hits) >= PER_ADDRESS_PER_MIN:
                self.recent[net] = hits                    # still heard from: it stays remembered
                return 204
            self.recent[net] = hits + [t]                 # the newest last: a dict keeps insertion order
            while len(self.recent) > MAX_NETS:             # forget the longest quiet, never everyone's count
                del self.recent[next(iter(self.recent))]
        clip = lambda v, n: str(v or "")[:n]                  # noqa: E731
        self.log(json.dumps({"event": "visit", "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                             "ip": clip(ip, 64), "visitor": clip(body.get("v"), 64), "path": clip(body.get("p"), 200),
                             "referrer": clip(body.get("r"), 300), "ua": clip(ua, 300), "tailnet": tailnet(ip),
                             "home": home(ip)}))
        return 204
