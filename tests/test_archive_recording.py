"""Decision 105: the recorder component (recorder + mover in one process, with a status)."""
import json

import needlestack.contracts as vc
from needlestack.archive import recording
from needlestack.archive.recorder import Recorder

NOW = 1_800_000_000.0


class W:
    def __init__(self, path, rate, ch):
        self.path = path
        self.f = open(path, "wb")

    def write(self, b):
        self.f.write(b)

    def close(self):
        self.f.close()


def rec_for(tmp_path, clock=lambda: NOW):
    r = Recorder(tmp_path / "spool", writer=W, clock=clock, log=lambda *a: None, pre_s=1, post_s=0)
    r.device = "turntable"
    return r


def status(rec, ship, fill=lambda s: 0.1):
    return recording.component(rec, ship, "/run/side.json", fill=fill, clock=lambda: NOW + 120).status()


def rows(st):
    return {d["label"]: d["value"] for d in st["details"]}


def test_status_follows_a_take(tmp_path):
    rec = rec_for(tmp_path)
    st = status(rec, None)
    assert st["active"]["state"] == "green" and st["active"]["reason"] == "waiting for a side"
    assert "not by this component" in rows(st)["shipping"]
    pcm = b"\x00\x10" * 2 * 44100
    rec.feed(pcm, {"take": "7", "state": "building", "started": NOW})
    assert status(rec, None)["active"]["reason"] == "recording take 7"
    rec.feed(pcm, {"take": "7", "state": "closed", "status": "complete", "record_id": "local:1", "side": "A"})
    st = status(rec, None)
    assert rows(st)["last take"].startswith("take 7: complete") and "2 min ago" in rows(st)["last take"]
    assert (tmp_path / "spool/take-7.json").exists()
    assert not vc.errors("api#/$defs/component_status", st)


def test_shipping_down_is_yellow_then_recovers(tmp_path):
    rec = rec_for(tmp_path)
    dest = tmp_path / "incoming"
    ship = recording.Shipping(rec.spool, dest, clock=lambda: NOW, log=lambda s: None)
    assert ship.once() is None and ship.down
    st = status(rec, ship)
    assert st["active"]["state"] == "yellow" and "can't be reached" in st["active"]["reason"]
    dest.mkdir()
    (tmp_path / "masters").mkdir()
    (rec.spool / "take-3.flac").write_bytes(b"x")
    (rec.spool / "take-3.json").write_text(json.dumps({"take": "3"}))
    assert ship.once() == {"audio": 1, "manifests": 1, "index": False}
    st = status(rec, ship)
    assert st["active"]["state"] == "green" and "1 take(s)" in rows(st)["last shipped"]
    assert sorted(p.name for p in dest.iterdir()) == ["take-3.flac", "take-3.json"]


def test_a_full_spool_is_yellow(tmp_path):
    st = status(rec_for(tmp_path), None, fill=lambda s: 0.8)
    assert st["active"]["state"] == "yellow" and "80% full" in st["active"]["reason"]


def test_spool_usage(tmp_path):
    (tmp_path / "take-1.json").write_text("{}")
    (tmp_path / "take-1.flac").write_bytes(b"12345")
    (tmp_path / "take-2.c001.flac.part").write_bytes(b"1")
    assert recording.spool_usage(tmp_path)[0] == 1 and recording.spool_usage(tmp_path)[1] == 3
    assert recording.spool_usage(tmp_path / "nope") == (0, 0, 0)


def test_config_defaults():
    c = vc.load_config({})
    assert c["recorder"]["chunk_s"] == 300 and c["recorder"]["incoming"] == "" and c["urls"]["recorder"].endswith(":8091")
