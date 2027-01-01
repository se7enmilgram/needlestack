"""Component status and actions (decision 60): one contract every component serves, the console's page, the CLI."""
import http.client
import io
import json
import threading

import pytest

import needlestack.contracts as vc
from needlestack import cli, component

STATUS = "api#/$defs/component_status"
RESULT = "api#/$defs/component_action_result"


def serve(comp, token="tok"):
    srv = component.serve(comp, "127.0.0.1:0", token)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def req(base, method, path, token=None):
    host, port = base.rsplit("/", 1)[1].split(":")
    c = http.client.HTTPConnection(host, int(port), timeout=5)
    c.request(method, path, headers={"Authorization": f"Bearer {token}"} if token else {})
    r = c.getresponse()
    return r.status, json.loads(r.read() or b"null")


def test_status_matches_the_contract_and_lists_restart():
    c = component.Component("thing", lambda: ("yellow", "idle", [("queue", 0, "green"), ("note", None)]), clock=lambda: 100.0)
    st = c.status()
    assert not vc.errors(STATUS, st)
    assert st["active"] == {"state": "yellow", "reason": "idle"}
    assert st["details"] == [{"label": "queue", "value": "0", "state": "green"}, {"label": "note", "value": ""}]
    assert [a["id"] for a in st["actions"]] == ["restart"] and st["actions"][0]["confirm"]


@pytest.mark.parametrize("bad", [lambda: 1 / 0, lambda: ("blue", "x"), lambda: ("green", "")])
def test_a_broken_status_check_is_red_not_an_error(bad):
    st = component.Component("thing", bad).status()
    assert st["active"]["state"] == "red" and "status check failed" in st["active"]["reason"]
    assert not vc.errors(STATUS, st)


def test_actions_over_http_need_the_token_and_follow_the_contract():
    exits, done = [], threading.Event()
    hit = []

    def boom():
        raise component.Refused("nothing plugged in")
    c = component.Component("panel", actions=[component.Action("poke", "Poke", lambda: hit.append(1) or "poked"),
                                               component.Action("boom", "Boom", boom)],
                            exit=lambda code: (exits.append(code), done.set()), exit_after_s=0.01)
    srv, base = serve(c)
    try:
        code, st = req(base, "GET", "/component/status")
        assert code == 200 and not vc.errors(STATUS, st) and {a["id"] for a in st["actions"]} == {"restart", "poke", "boom"}
        assert req(base, "POST", "/component/actions/poke")[0] == 401
        assert req(base, "POST", "/component/actions/poke", "wrong")[0] == 401
        code, out = req(base, "POST", "/component/actions/poke", "tok")
        assert code == 200 and out["message"] == "poked" and hit == [1] and not vc.errors(RESULT, out)
        assert req(base, "POST", "/component/actions/boom", "tok") == (409, {"error": "nothing plugged in"})
        assert req(base, "POST", "/component/actions/nope", "tok")[0] == 404
        assert req(base, "GET", "/component/actions/poke", "tok")[0] == 405
        code, out = req(base, "POST", "/component/actions/restart", "tok")
        assert code == 202 and out["restarting"] and not vc.errors(RESULT, out)
        assert done.wait(2) and exits == [component.EXIT_CODE]
        assert req(base, "GET", "/elsewhere")[0] == 404
    finally:
        srv.shutdown()


def test_no_token_means_no_actions():
    srv, base = serve(component.Component("x"), token=None)
    try:
        assert req(base, "POST", "/component/actions/restart", "anything")[0] == 401
    finally:
        srv.shutdown()


def test_probe_measures_heartbeat_and_checks_the_answer():
    srv, base = serve(component.Component("x", lambda: ("green", "fine")))
    try:
        p = component.probe(base)
        assert p["heartbeat"] and p["status"]["active"]["state"] == "green" and p["error"] is None
    finally:
        srv.shutdown()
    down = component.probe("http://127.0.0.1:9", timeout=1)
    assert not down["heartbeat"] and down["status"] is None and down["error"]

    class Bad(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    wrong = component.probe("http://x", opener=lambda url, timeout: Bad(b'{"component": "x"}'))
    assert not wrong["heartbeat"] and "contract" in wrong["error"]


def test_configured_is_the_list_or_the_urls_written_never_the_defaults():
    """Decision 111: a schema default (http://sessions:8083) is no sign a component exists."""
    assert component.configured(vc.load_config({})) == {}
    t = component.configured(vc.load_config({"urls": {"catalog": "http://c:1", "stream": "http://s:1/stream.mp3",
                                                      "web_api": "http://w:1"}}))
    assert t == {"catalog": "http://c:1", "web-api": "http://w:1"}                  # the stream is no component
    t = component.configured(vc.load_config({"console": {"components": {"catalog": "http://c:1"}},
                                             "urls": {"sessions": "http://s:1"}}))
    assert t == {"catalog": "http://c:1"}                                           # the list wins when it's set
    assert component.configured({"urls": {"catalog": "http://c:1"}, "console": {}}) == {}   # not from load_config


# ---------- each component's own status ----------

def test_every_server_answers_status(tmp_path):
    """catalog, intake, sessions, web-api and capture each route /component/status before their own operations."""
    from needlestack.archive import capture
    from needlestack.webapi import server as W
    cfg = vc.load_config({"web_api": {"db": str(tmp_path / "w.sqlite3")}})
    api = W.WebApi(cfg, token="tok")
    srv = W.serve(api, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        code, st = req(f"http://127.0.0.1:{srv.server_address[1]}", "GET", "/component/status")
        assert code == 200 and st["component"] == "web-api" and st["active"]["state"] == "green" and not vc.errors(STATUS, st)
    finally:
        srv.shutdown()
    tap = capture.Tap("turntable", token="tok")
    st = capture.component(tap).status()
    assert st["active"]["reason"].startswith("idle")
    tap.client = "192.0.2.5"
    assert "192.0.2.5" in capture.component(tap).status()["active"]["reason"]


def test_intake_status_follows_its_reader_and_worker(tmp_path):
    from needlestack.intake import reader, server as I
    from needlestack.intake.service import IntakeService
    cfg = vc.load_config({"intake": {"data": str(tmp_path)}})
    svc = IntakeService(cfg, reader.Manual())
    up = {"ok": True}
    c = I.component(svc, check=lambda r: (up["ok"], "refused"), every_s=0)
    assert c.status()["active"] == {"state": "green", "reason": "ready for photos"}
    up["ok"] = False
    assert c.status()["active"]["state"] == "yellow"

    class Dead:
        def is_alive(self):
            return False
    assert I.component(svc, worker=Dead()).status()["active"]["state"] == "red"
    assert I.reader_ok(reader.Manual()) == (True, reader.Manual().name)


def test_sessions_status_red_when_recording_without_audio():
    from needlestack.archive import sessions

    class Svc:
        cur, capture_url = None, "http://capture:8084"
    s = Svc()
    up = {"v": True}
    c = sessions.component(s, tap=lambda: up["v"], every_s=0)
    assert c.status()["active"] == {"state": "green", "reason": "not recording"}
    up["v"] = False
    assert c.status()["active"]["state"] == "yellow"
    s.cur = {"status": "recording", "title": "Friday", "audio_s": 600, "connected": False, "dropouts": 1}
    assert c.status()["active"]["state"] == "red"
    s.cur["connected"] = True
    assert c.status()["active"] == {"state": "green", "reason": "recording 'Friday' (10 min)"}


def test_catalog_status_yellow_when_the_feed_is_down(tmp_path):
    from needlestack.catalog import server as K
    from needlestack.catalog.service import CatalogService
    svc = CatalogService(vc.load_config({"catalog": {"db": str(tmp_path / "c.sqlite3")}}))
    feed = {"error": None}
    c = K.component(svc, feed)
    assert c.status()["active"] == {"state": "green", "reason": "0 records"}
    feed["error"] = "connection refused"
    assert c.status()["active"]["state"] == "yellow"
    det = lambda: {d["label"]: d["value"] for d in c.status()["details"]}     # noqa: E731
    assert det()["lookups"] == "musicbrainz"
    svc.resolver = type("NoLookups", (), {"lookups": []})()   # decision 111: it says itself that lookups are off
    assert det()["lookups"].startswith("off")


def test_panel_status_and_screen_reset():
    from needlestack.panel.host import Host
    from needlestack.panel.link import Link
    from needlestack.panel.model import Settings

    class Ser:
        def __init__(self):
            object.__setattr__(self, "dtr", True)
            object.__setattr__(self, "rts", True)
            self.lines = []

        def __setattr__(self, k, v):
            if k in ("dtr", "rts") and hasattr(self, "lines"):
                self.lines.append((k, v))
            object.__setattr__(self, k, v)
    link = Link(opener=lambda name, baud: Ser())
    h = Host(source=None, api=None, link=link, settings=Settings())
    c = h.component()
    assert c.status()["active"]["state"] == "red"                      # nothing on the serial port
    assert c.act("reset-screen")[0] == 409
    link.ser, link.name = Ser(), "/dev/ttyUSB0"
    h.ready = {"fw": "panel-cyd 1.0", "w": 320, "h": 240}
    assert c.status()["active"] == {"state": "green", "reason": "showing nothing yet"}
    h.net_err = "URLError: refused"
    assert c.status()["active"]["state"] == "yellow"
    code, out = c.act("reset-screen")
    assert code == 200 and h.reset_wanted
    ser = link.ser
    assert link.reset() and ser.lines == [("dtr", False), ("rts", True), ("rts", False)]


# ---------- console + CLI ----------

def test_console_page_and_actions():
    from needlestack.console import components as P
    probes = {"catalog": {"heartbeat": True, "ms": 4, "error": None,
                          "status": component.Component("catalog", lambda: ("yellow", "feed down <x>")).status()},
              "panel": {"heartbeat": False, "ms": 3000, "error": "timed out", "status": None}}
    html = P.live({"catalog": "http://c", "panel": "http://p"}, probes, "csrf1")
    assert html.index("panel") < html.index("catalog")                     # worst first
    assert "not responding" in html and "feed down &lt;x&gt;" in html and "1 need a look" in html
    assert 'action="/components/catalog/restart"' in html and "confirm(" in html and 'value="csrf1"' in html
    calls = []
    b = P.Board(vc.load_config({"console": {"components": {"catalog": "http://c:1"}}}),
                probe_all=lambda t: calls.append(t) or {n: probes["catalog"] for n in t})
    got = b.read()
    assert calls == [{"catalog": "http://c:1"}] and set(got) == {"catalog", "console"} and got["console"]["heartbeat"]
    assert b.run("nope", "restart", "t")[0] == 404


def test_console_action_route_is_run_component_action_with_a_cli_command():
    import re
    from needlestack.console import server as S
    pat, op = S.COMPONENT_ACTION
    o = {x["id"]: x for x in vc.operations()}[op]
    assert o["access"] == "admin" and o["component"] == "any"
    assert re.fullmatch(pat, "/components/web-api/reset-screen") and not re.fullmatch(pat, "/components/x/../y")
    assert "status" in cli.parser()._subparsers._group_actions[0].choices


def test_cli_status(tmp_path):
    cfg_path = tmp_path / "n.toml"
    cfg_path.write_text('[console.components]\ncatalog = "http://c:1"\npanel = "http://p:1"\n')
    st = component.Component("catalog", lambda: ("green", "3 records", [("records", 3)])).status()
    fake = lambda t: {n: ({"heartbeat": True, "ms": 1, "status": st, "error": None} if n == "catalog"
                          else {"heartbeat": False, "ms": 1, "status": None, "error": "refused"}) for n in t}
    out = io.StringIO()
    a = cli.parser().parse_args(["--config", str(cfg_path), "status"])
    assert cli.status(a, vc.load_config(str(cfg_path)), None, out, None, probe_all=fake) == 1
    assert "catalog    green   3 records" in out.getvalue() and "panel      DOWN    refused" in out.getvalue()
    out = io.StringIO()
    a = cli.parser().parse_args(["--config", str(cfg_path), "status", "catalog"])
    assert cli.status(a, vc.load_config(str(cfg_path)), None, out, None, probe_all=fake) == 0
    assert "records: 3" in out.getvalue() and "actions: restart" in out.getvalue()
    with pytest.raises(ValueError):
        cli.status(cli.parser().parse_args(["status", "nope"]), vc.load_config(str(cfg_path)), None, out, None, probe_all=fake)



def test_a_component_switched_off_keeps_answering_its_status():
    """ha / mqtt / outputs with nothing to do: green "off" on their status, never an exit a supervisor would restart."""
    from needlestack.component import stay_off
    seen, said = {}, []

    class Srv:
        def serve_forever(self):
            seen["served"] = True

    def fake_serve(comp, listen, token=None):
        seen["status"], seen["listen"] = comp.status(), listen
        return Srv()
    assert stay_off("ha", "off ([ha] enabled = false)", "0.0.0.0:8188", None, said.append, fake_serve) == 0
    assert seen["served"] and seen["listen"] == "0.0.0.0:8188"
    assert seen["status"]["active"] == {"state": "green", "reason": "off ([ha] enabled = false)"}
    assert "restart" in [a["id"] for a in seen["status"]["actions"]] and said == ["ha: off ([ha] enabled = false)"]
    assert stay_off("ha", "off", "", None, said.append, fake_serve) == 0           # no listen address: just exits


@pytest.mark.parametrize("mod", ["needlestack.ha.__main__", "needlestack.mqtt.__main__", "needlestack.outputs.__main__"])
def test_off_components_stay_up(mod, monkeypatch, tmp_path):
    import importlib
    import needlestack.component as C
    calls = []
    monkeypatch.setattr(C, "stay_off", lambda name, reason, listen, token=None, **k: calls.append((name, listen)) or 0)
    cfg = tmp_path / "n.toml"
    cfg.write_text("")
    assert importlib.import_module(mod).main(["--config", str(cfg), "--listen", "127.0.0.1:0", "--data", str(tmp_path)]) == 0
    assert calls and calls[0][1] == "127.0.0.1:0"
