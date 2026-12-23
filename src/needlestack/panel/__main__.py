"""python -m needlestack.panel [--config needlestack.toml] [--port /dev/ttyUSB0] [--demo [--speed N]]"""
import argparse
import logging
import os

import needlestack.contracts as vc
from needlestack.console.client import Api

from .demo import DemoSource
from .feed import FeedSource
from .host import Host
from .link import Link
from .model import Settings


def build(cfg, source=None, port=None, token=None):
    p = cfg["panel"]
    s = Settings(live_window_s=cfg["web_api"]["live_window_s"], question_s=p["question_s"],
                 identify_timeout_s=p["identify_timeout_s"], answers=p["answers"])
    token = token if token is not None else os.environ.get("NEEDLESTACK_ADMIN_TOKEN", "")
    if not token:
        s.answers = False                        # answerQuestion is admin: without a token, display only
    api = Api(cfg["urls"], token)
    host = Host(source or FeedSource(cfg["urls"]["web_api"]), api, Link(port or p["port"], p["baud"]), s,
                art_base=p["art_base"] or cfg["urls"]["catalog"], brightness=p["brightness"])
    host.listen, host.token = p["listen"], token or None
    return host


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack panel host (touch screen by the turntable)")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--port")
    ap.add_argument("--demo", action="store_true", help="replay the testkit evening instead of the event feed")
    ap.add_argument("--speed", type=float, default=1.0, help="--demo: play it this many times faster")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    cfg = vc.load_config(a.config)
    build(cfg, source=DemoSource(a.speed) if a.demo else None, port=a.port).run()


if __name__ == "__main__":
    main()
