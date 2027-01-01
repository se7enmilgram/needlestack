"""The relay component (decision 92): the stream to another Icecast server while the turntable is live."""
import io
import json

import pytest

import needlestack.contracts as vc
from needlestack import component
from needlestack.component import Refused
from needlestack.relay import server as R

STATUS = "api#/$defs/component_status"


def cfg(**relay):
    return vc.load_config({"urls": {"stream": "http://pi.example:8000/live.mp3"},
                           "relay": {"enabled": True, "target": "icecast://source@radio.example:8000/autoplay",
                                     "password": "pw", **relay}})


class Proc:
    def __init__(self):
        self.code, self.stdout, self.stderr, self.terminated = None, None, None, False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated, self.code = True, 0

    def wait(self, timeout=None):
        return self.code

    def kill(self):
        self.code = -9


class Rig:
    def __init__(self, tmp_path, **relay):
        self.t, self.now, self.procs, self.reqs, self.mounts = 1000.0, {"live": False, "playing": None}, [], [], None
        self.r = R.Relay(cfg(**relay), tmp_path, lambda: self.now, password="pw", popen=self.popen,
                         clock=lambda: self.t, opener=self.open, log=lambda *a: None, which=lambda f: "/usr/bin/ffmpeg")

    def popen(self, argv, **kw):
        p = Proc()
        p.argv = argv
        self.procs.append(p)
        return p

    def open(self, req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        self.reqs.append(req)
        if url.endswith("/status-json.xsl"):
            if self.mounts is None:
                raise OSError("no status page")
            return io.BytesIO(json.dumps({"icestats": {"source": [
                {"listenurl": f"http://radio.example:8000{m}", "listeners": 3} for m in self.mounts]}}).encode())
        return io.BytesIO(b"<message>Metadata update successful</message>")


def test_target_and_command(tmp_path):
    assert R.target("icecast://src@radio.example:9000/autoplay") == {"host": "radio.example", "port": 9000,
                                                                       "user": "src", "mount": "/autoplay"}
    for bad in ("http://radio.example/x", "icecast://radio.example", "icecast://u:secret@radio.example/x"):
        with pytest.raises(ValueError):
            R.target(bad)
    cmd = R.command(cfg(), "p@ss")
    assert cmd[cmd.index("-i") + 1] == "http://pi.example:8000/live.mp3" and cmd[cmd.index("-c:a") + 1] == "copy"
    assert cmd[-1] == "icecast://source@radio.example:8000/autoplay"          # never in the URL ffmpeg prints
    assert cmd[cmd.index("-password") + 1] == "p%40ss"                         # ffmpeg joins it into an http URL
    assert cmd[cmd.index("-user_agent") + 1].startswith("needlestack-")        # not counted as a listener
    assert R.command(cfg(format="ogg"), "pw")[cmd.index("-c:a") + 1] == "libvorbis"


def test_no_credential_is_kept_from_ffmpegs_output(tmp_path):
    """ffmpeg's errors print URLs (a user:password@ one in full): what's kept for the status and log is scrubbed."""
    pw = "s3cr:et/pw"
    q = "s3cr%3Aet%2Fpw"
    assert R.scrub(f"Error opening output icecast://source:{q}@radio.example:8000/autoplay: Connection refused", pw) == \
        "Error opening output icecast://source:***@radio.example:8000/autoplay: Connection refused"
    assert pw not in R.scrub(f"auth {pw} and {q}", pw) and q not in R.scrub(f"auth {pw} and {q}", pw)
    assert R.scrub("http://a:b@host/x", None) == "http://a:***@host/x"
    g = Rig(tmp_path)
    g.r.password = pw
    g.r.set_switch(True)
    g.now = {"live": True, "playing": None}
    g.r.step()
    p = g.procs[0]
    assert all(pw not in a for a in p.argv) and all("@" not in a or pw not in a for a in p.argv)
    g.r._err(p, [f"[out#0] Error opening output icecast://source:{q}@radio.example:8000/autoplay: 401\n".encode(),
                 f"password was {pw}\n".encode()])
    p.code = 1
    g.r.step()
    kept = "\n".join(g.r.stderr) + json.dumps(g.r.active())
    assert pw not in kept and q not in kept and "***" in kept


def test_switch_is_off_until_turned_on_and_kept(tmp_path):
    g = Rig(tmp_path)
    g.now = {"live": True, "playing": None}
    g.r.step()
    assert g.procs == [] and g.r.active()[:2] == ("green", "switched off")
    assert "within a few seconds" in g.r.set_switch(True)
    with pytest.raises(Refused):
        g.r.set_switch(True)
    assert R.Relay(cfg(), tmp_path, lambda: {}, password="pw").on is True       # survives a restart


def test_on_air_only_while_live_with_the_title(tmp_path):
    g = Rig(tmp_path)
    g.r.set_switch(True)
    g.r.step()
    assert g.procs == [] and "goes on air" in g.r.active()[1]                   # nothing playing
    g.now = {"live": True, "playing": {"title": "Angel", "artist": "Massive Attack"}}
    g.r.step()
    assert len(g.procs) == 1 and g.r.active()[0] == "yellow"                  # connecting
    g.r.went_on_air(g.procs[0])
    g.r.step()
    st = g.r.active()
    assert st[0] == "green" and "on air" in st[1] and "Massive Attack - Angel" in st[1]
    meta = [q for q in g.reqs if not isinstance(q, str)]
    assert len(meta) == 1 and "mode=updinfo" in meta[0].full_url and "mount=%2Fautoplay" in meta[0].full_url
    g.r.step()
    assert len([q for q in g.reqs if not isinstance(q, str)]) == 1           # once per song
    g.now = {"live": False, "playing": None}
    g.r.step()
    assert g.procs[0].terminated and not g.r.on_air
    vc.validate(STATUS, component.Component("relay", g.r.active).status())


def test_turning_it_off_leaves_the_mount_at_once(tmp_path):
    g = Rig(tmp_path)
    g.r.set_switch(True)
    g.now = {"live": True, "playing": None}
    g.r.step()
    g.r.went_on_air(g.procs[0])
    assert "within a second" in g.r.set_switch(False)
    g.r.step()
    assert g.procs[0].terminated and g.r.active()[:2] == ("green", "switched off")


def test_a_busy_mount_is_watched_not_hammered_with_ffmpeg(tmp_path):
    g = Rig(tmp_path)
    g.r.set_switch(True)
    g.now = {"live": True, "playing": None}
    g.r.step()
    g.procs[0].code = 1
    g.r.stderr.append("Server returned 409 Conflict")
    g.mounts = ["/autoplay"]                                                     # someone else's set is on it
    g.r.step()
    assert g.r.active()[0] == "yellow" and "in use" in g.r.active()[1]
    for _ in range(10):
        g.t += 30
        g.r.step()
    assert len(g.procs) == 1                                                     # checked, never started again
    assert sum(1 for q in g.reqs if isinstance(q, str) and q.endswith("status-json.xsl")) >= 10
    g.mounts = []                                                                # their set ended
    g.t += 30
    g.r.step()
    assert len(g.procs) == 2


def test_a_server_without_a_status_page_gets_ffmpeg_backed_off(tmp_path):
    g = Rig(tmp_path)
    g.r.set_switch(True)
    g.now = {"live": True, "playing": None}
    starts = []
    for i in range(600):                                                          # ten minutes, refused every time
        g.r.step()
        if g.r.proc is not None:
            starts.append(g.t)
            g.r.proc.code = 1
        g.t += 1
    assert len(starts) <= 6 and starts[-1] - starts[-2] >= 120


def test_red_when_it_cant_run_and_web_api_trouble_is_yellow(tmp_path):
    assert R.Relay(cfg(target=""), tmp_path, lambda: {}, password="pw").active()[0] == "red"
    assert "password" in R.Relay(cfg(), tmp_path, lambda: {}, password=None).active()[1]
    assert R.Relay(cfg(enabled=False), tmp_path, lambda: {}).active()[:2] == ("green", "off ([relay] enabled = false)")

    def broken():
        raise OSError("refused")
    r = R.Relay(cfg(), tmp_path, broken, password="pw", which=lambda f: "/usr/bin/ffmpeg")
    r.step()
    assert r.active()[0] == "yellow" and "web-api" in r.active()[1]


def test_the_target_may_come_from_the_environment():
    """env:NAME, like the password: a site's relay host stays out of its config file."""
    t = R.target("env:RELAY_TARGET", {"RELAY_TARGET": "icecast://dj@radio.example.org:8000/live"})
    assert t == {"host": "radio.example.org", "port": 8000, "user": "dj", "mount": "/live"}
    with pytest.raises(ValueError, match="env:RELAY_TARGET, which isn't set"):
        R.target("env:RELAY_TARGET", {})

