"""python -m needlestack.publisher --config needlestack.toml [--listen 0.0.0.0:8099] [--dry-run]"""
from __future__ import annotations

import argparse
import os
import sys
import threading

import needlestack.contracts as vc

from .service import Publisher, http_purge


def component(pub):
    from needlestack.component import Action, Component
    return Component("publisher", pub.active, actions=[
        Action("publish-now", "Publish now (only if something changed; done in a few seconds)",
               run=lambda: pub.step()[1]),
        Action("republish", "Republish everything now (checks every file on every target, fixes any that differ)",
               run=lambda: pub.step(force=True)[1],
               confirm="Check every file (covers too) on every target now, rewrite any that differ, and push?"),
        Action("show-changes", "Show what would change (writes nothing)", run=lambda: pub.step(dry=True)[1]),
    ])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack publisher: the catalog published as a site")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8099"),
                    help="component status and actions only (LAN)")
    ap.add_argument("--dry-run", action="store_true", help="say what a publish would do, then exit; writes nothing")
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    p = cfg["publisher"]
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    log = lambda m: print(m, flush=True)   # noqa: E731
    from needlestack.component import action_token
    purge = (lambda: http_purge(p["purge"], action_token("public", token))) if p["purge"] else None   # public's token
    pub = Publisher(cfg, purge=purge, log=log)
    if a.dry_run:
        print(pub.step(dry=True)[1])
        return 0
    if not p["enabled"]:
        log("publisher: off ([publisher] enabled = false); serving status only")
    elif not pub.targets:
        log("publisher: no [[publisher.targets]]: nothing to publish to")
    from needlestack.component import serve
    srv = serve(component(pub), a.listen, token)
    log(f"publisher: status on {a.listen}; catalog {pub.cat}; targets: {', '.join(t.name for t in pub.targets) or 'none'}")
    if p["enabled"] and pub.targets:
        threading.Thread(target=pub.run, daemon=True, name="publisher").start()
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
