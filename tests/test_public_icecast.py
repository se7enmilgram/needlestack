"""The public component's count of LAN players on Icecast: internal pulls and loopback readers are not listeners."""
import needlestack.contracts as vc
from needlestack.public.listeners import Listeners

XML = b"""<?xml version="1.0"?><icestats><source mount="/live.mp3"><Listeners>4</Listeners>
<listener><IP>127.0.0.1</IP><UserAgent>Lavf/61.7.100</UserAgent></listener>
<listener><IP>192.0.2.9</IP><UserAgent>needlestack-relay</UserAgent></listener>
<listener><IP>192.0.2.9</IP><UserAgent>example-hls-segmenter/1.0</UserAgent></listener>
<listener><IP>192.0.2.40</IP><UserAgent>VLC/3.0.21 LibVLC/3.0.21</UserAgent></listener>
</source></icestats>"""


class Resp:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Api:
    def __init__(self, cfg):
        self.cfg = cfg

    def snapshot(self):
        return {"listeners": 0, "where": []}


def make(pw, agents=None):
    raw = {"urls": {"stream": "http://ice.example:8000/live.mp3"}}
    if agents is not None:
        raw["public"] = {"internal_agents": agents}
    seen = []

    def opener(req, timeout=None):
        seen.append(req)
        url = req if isinstance(req, str) else req.full_url
        if "listclients" in url:
            return Resp(XML)
        return Resp(b'{"icestats": {"source": {"listenurl": "http://ice.example:8000/live.mp3", "listeners": 4}}}')
    return Listeners(Api(vc.load_config(raw)), opener=opener, geo={}, asn={}, icecast_password=pw), seen


def test_the_listener_list_leaves_out_internal_and_loopback_clients():
    li, seen = make("pw", ["needlestack-", "example-hls-segmenter/"])
    assert li.poll_icecast() == 1
    assert seen[0].get_header("Authorization").startswith("Basic ")
    assert "mount=%2Flive.mp3" in seen[0].full_url


def test_the_default_agents_only_leave_out_our_own_relay():
    li, _ = make("pw")
    assert li.poll_icecast() == 2


def test_without_the_admin_password_it_falls_back_to_the_total():
    li, seen = make("")
    assert li.poll_icecast() == 4
    assert seen == ["http://ice.example:8000/status-json.xsl"]
