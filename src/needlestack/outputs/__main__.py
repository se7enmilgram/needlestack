"""The outputs runner: follow web-api's feed and drive the outputs the config enables.

    python -m needlestack.outputs --config needlestack.toml [--listen 0.0.0.0:8088] [--data /data/outputs]

Enabled by config: ``[outputs] stream_titles`` and ``[outputs] events`` (MQTT, webhooks). With neither, it says so
and exits. ``--listen`` serves the component status (empty = none).
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time

import needlestack.contracts as vc

from .events import Mqtt, Webhook
from .follow import Follower, http_fetch
from .titles import StreamComponentTitles, StreamTitles


def sinks_from(cfg, log=print):
    o, out = cfg["outputs"], []
    st = o["stream_titles"]
    if st["enabled"] and st["target"] == "stream":
        out.append(StreamComponentTitles(cfg["urls"]["stream"], token=os.environ.get("NEEDLESTACK_ADMIN_TOKEN", ""),
                                         idle_text=st["idle_text"], guesses=st["guesses"], log=log))
    elif st["enabled"]:
        out.append(StreamTitles(cfg["urls"]["stream"], user=st["user"],
                                password=os.environ.get("NEEDLESTACK_ICECAST_ADMIN_PASSWORD", ""),
                                idle_text=st["idle_text"], guesses=st["guesses"], log=log))
    ev = o["events"]
    if ev["enabled"]:
        if ev["mqtt"]:
            out.append(Mqtt(ev["mqtt"], types=ev["types"], log=log))
        for url in ev["webhooks"]:
            out.append(Webhook(url, types=ev["types"], log=log))
    return out


def component(follower, clock=time.time, name="outputs"):
    """green: following, N sinks. yellow: a sink is failing. red: the feed can't be read. Shared by every component
    that is sinks on the feed (outputs, ha)."""
    from needlestack.component import Component

    def active():
        det = [("feed position", follower.since if follower.since is not None else "not started")]
        gap_row, gap_color, gap_reason = follower.gap_state(every=follower.needs_every())
        det.append(gap_row)
        bad = []
        for s in follower.sinks:
            st = s.status()
            det.append((s.name, f"{st['need']}: {st['sent']} sent, {st['failed']} given up"
                        + (f", {st['stale']} too old" if st["stale"] else "")
                        + (f", {st['waiting']} waiting" if st.get("waiting") else "")
                        + (f"; {st['error']}" if st["error"] else ""),
                        "yellow" if st["error"] else "green"))
            if st["error"]:
                bad.append(s.name)
        if follower.error:
            return "red", f"the feed can't be read ({follower.error})", det
        if getattr(follower, "held", None) is not None:
            return "yellow", (f"{follower.held.name} has {follower.held.max_queue} events waiting: the feed isn't read "
                              f"until it catches up"), det
        if bad:
            return "yellow", f"failing: {', '.join(bad)}", det
        if gap_reason:
            return "yellow", gap_reason, det
        return "green", f"following the feed: {len(follower.sinks)} output(s)", det
    return Component(name, active)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack outputs")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8088"))
    ap.add_argument("--data", default=os.environ.get("NEEDLESTACK_OUTPUTS_DATA", "/data/outputs"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    log = lambda *x: print(*x, flush=True)   # noqa: E731
    sinks = sinks_from(cfg, log)
    if not sinks:
        from needlestack.component import stay_off
        return stay_off("outputs", "off: nothing enabled ([outputs] stream_titles / events)", a.listen,
                        os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None)
    f = Follower(http_fetch(cfg["urls"]["web_api"]), sinks, data_dir=a.data, log=log)
    if a.listen:
        from needlestack.component import serve
        srv = serve(component(f), a.listen, os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"outputs: {', '.join(s.name for s in sinks)}; feed {cfg['urls']['web_api']}")
    f.run()


if __name__ == "__main__":
    sys.exit(main())
