"""The ha component: Home Assistant webhooks from the event feed (docs/ha.md, decision 90).

    python -m needlestack.ha --config needlestack.toml [--listen 0.0.0.0:8188] [--data /data/ha]

Each webhook in ``[ha]`` that is set (a URL, or ``env:NAME`` holding one: webhook URLs are secrets) turns its sink
on; with none, it says so and exits. Its feed position is kept in ``<data>/cursor.json``. ``--listen`` serves the
component status (empty = none).
"""
from __future__ import annotations

import argparse
import os
import sys
import threading

import needlestack.contracts as vc
from needlestack.outputs.events import resolve
from needlestack.outputs.follow import Follower, http_fetch

from .sinks import HaListeners, HaNowPlaying, PresenceHealth, RequestPush, ShelfLight


def sinks_from(cfg, log=print, start_threads=True):
    h, web = cfg["ha"], cfg["urls"]["web_api"]
    page, out = h["page"], []
    if h["now_playing"]:
        out.append(HaNowPlaying(resolve(h["now_playing"]), page, log=log))
    if h["shelf_light"]:
        s = ShelfLight(resolve(h["shelf_light"]), stages=h["shelf_light_stages"], log=log)
        if start_threads:
            s.run_ticks()
        out.append(s)
    if h["request_push"]:
        out.append(RequestPush(resolve(h["request_push"]), page, web, log=log))
    if h["listener_push"]:
        out.append(HaListeners(resolve(h["listener_push"]), web, log=log))
    if h["heartbeat"]:
        b = PresenceHealth(resolve(h["heartbeat"]), cfg["urls"]["public"].rstrip("/") + "/component/status", web,
                           every_s=h["heartbeat_s"], log=log)
        if start_threads:
            b.run_beats()
        out.append(b)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack ha: Home Assistant webhooks")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8188"))
    ap.add_argument("--data", default=os.environ.get("NEEDLESTACK_HA_DATA", "/data/ha"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    log = lambda *x: print(*x, flush=True)   # noqa: E731
    from needlestack.component import stay_off
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    if not cfg["ha"]["enabled"]:
        return stay_off("ha", "off ([ha] enabled = false)", a.listen, token)
    sinks = sinks_from(cfg, log)
    if not sinks:
        return stay_off("ha", "off: no webhook set ([ha] now_playing / shelf_light / request_push / listener_push / "
                              "heartbeat)", a.listen, token)
    f = Follower(http_fetch(cfg["urls"]["web_api"]), sinks, data_dir=a.data, log=log)
    if a.listen:
        from needlestack.component import serve
        from needlestack.outputs.__main__ import component
        srv = serve(component(f, name="ha"), a.listen, os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"ha: {', '.join(s.name for s in sinks)}; feed {cfg['urls']['web_api']}")
    f.run()


if __name__ == "__main__":
    sys.exit(main())
