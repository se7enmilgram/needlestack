"""Outputs: things that follow web-api's event feed and act on it (docs/outputs.md, decision 69).

Nothing calls an output: each one follows the feed (``follow.Follower``) and gets every event it subscribed to, on
its own thread, so a slow or dead target never delays the identifier or another output. Built in: the stream's
title (``titles.StreamTitles``), MQTT and webhooks (``events.Mqtt``, ``events.Webhook``). An overlay adds its own
sinks (home automation, lights, chat cards) the same way.

    python -m needlestack.outputs --config needlestack.toml [--listen 0.0.0.0:8088] [--data /data/outputs]
"""
