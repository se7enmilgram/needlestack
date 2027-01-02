"""Intake (decision 59): photos -> labels and sleeves found and read -> records (a single's labels paired) -> filed with
the catalog (proposeRecord), added to your records. Photos here are synthetic (coloured discs); the reads are
records the project owner owns."""
import io
import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import needlestack.contracts as vc
from needlestack.intake import reader as R
from needlestack.intake.server import serve
from needlestack.intake.service import IntakeService, _near, catno_core

TOKEN = "intake-test-token"
OPS = {o["id"]: o for o in vc.operations()}
RED, BLUE, GREEN, GREY = (200, 30, 30), (30, 30, 200), (30, 160, 30), (120, 120, 120)
READS = {  # what the fake reader "reads" from a crop, by the colour at its centre
    RED: {"artist": "Ian Dury and the Blockheads", "title": "Reasons to Be Cheerful, Part 3", "label": "Stiff", "catno": "BUY 50 A"},
    BLUE: {"artist": "Ian Dury and the Blockheads", "title": "Common as Muck", "label": "Stiff", "catno": "BUY 50 B"},
    GREEN: {"artist": "J.J. Cale", "title": "Naturally", "label": "Shelter"},
    GREY: {"artist": "Ian Dury and the Blockheads", "title": "Reasons to Be Cheerful, Part 3", "label": "Stiff", "catno": "BUY 50 A"},
}


def photo(*discs, fmt="JPEG"):
    """A 2000x1500 photo with discs [(colour, (cx, cy) in 0..1000, kind)] on a dark background."""
    im = Image.new("RGB", (2000, 1500), (20, 20, 20))
    d = ImageDraw.Draw(im)
    for colour, (x, y), kind in discs:
        cx, cy = x * 2, y * 1.5
        if kind in ("cover", "lp"):
            d.rectangle((cx - 300, cy - 300, cx + 300, cy + 300), fill=colour)
        else:
            d.ellipse((cx - 220, cy - 220, cx + 220, cy + 220), fill=colour)
    b = io.BytesIO()
    im.save(b, fmt)
    return b.getvalue()


class FakeReader:
    name = "fake"

    def __init__(self):
        self.boxes = {}             # photo bytes length -> boxes; set per test via .next
        self.next, self.fail = [], None

    def find(self, image):
        if self.fail:
            raise R.ReaderError(self.fail)
        return self.next.pop(0) if self.next else []

    def read(self, image, kind):
        c = image.getpixel((image.width // 2, image.height // 2))
        best = min(READS, key=lambda k: sum((a - b) ** 2 for a, b in zip(k, c)))
        return dict(READS[best])


def boxes(*discs):
    out = []
    for _, (x, y), kind in discs:
        hx, hy = {"cover": (150, 200), "lp": (330, 440)}.get(kind, (110, 147))     # "lp": a sleeve 3x its label
        out.append({"box": [x - hx, y - hy, x + hx, y + hy], "type": "cover" if kind == "lp" else kind, "rotation": 0})
    return out


@pytest.fixture
def svc(tmp_path):
    cfg = vc.load_config({"intake": {"data": str(tmp_path / "intake")}})
    s = IntakeService(cfg, FakeReader(), propose=None)
    s.proposed = []

    def propose(body):
        s.proposed.append(body)
        return 200, {"record_id": "local:41", "status": "confirmed", "artist": body["artist"], "title": body["sides"][0]["title"]
                     if body["sides"] else body["title"], "matched": False}
    s.propose = propose
    return s


def send(svc, *discs):
    svc.reader.next.append(boxes(*discs))
    code, out = svc.uploadIntakePhoto(photo(*discs))
    assert code == 202 and not vc.errors(OPS["uploadIntakePhoto"]["response"], out)
    svc.drain()
    return out["photo_id"]


def page(svc):
    code, out = svc.listIntake()
    assert code == 200 and not vc.errors(OPS["listIntake"]["response"], out)
    return out


def test_a_photo_becomes_records_one_per_label_or_sleeve(svc):
    pid = send(svc, (RED, (250, 300), "label"), (GREEN, (700, 600), "lp"))
    p = page(svc)
    assert p["photos"][0] == {"id": pid, "at": p["photos"][0]["at"], "status": "read", "found": 2}
    single, lp = p["records"]
    assert single["kind"] == '7"' and single["artist"] == "Ian Dury and the Blockheads" and single["catno"] == "BUY 50 A"
    assert single["sides"][0]["title"] == "Reasons to Be Cheerful, Part 3" and single["status"] == "open"
    assert lp["kind"] == "LP" and lp["title"] == "Naturally" and lp["sides"][0]["type"] == "cover"
    crop = svc.dir / "crops" / single["sides"][0]["crop"]
    assert Image.open(crop).getpixel((300, 300))[0] > 150                 # the red label, cut out at full resolution


def test_the_other_side_of_a_single_from_a_later_photo_joins_it(svc):
    send(svc, (RED, (250, 300), "label"))
    send(svc, (BLUE, (600, 500), "label"))
    recs = page(svc)["records"]
    assert len(recs) == 1 and [(s["side"], s["title"]) for s in recs[0]["sides"]] == [
        ("A", "Reasons to Be Cheerful, Part 3"), ("B", "Common as Muck")]          # sides from the catalog number


def test_labels_in_one_photo_are_never_paired_and_two_copies_stay_two(svc):
    send(svc, (RED, (250, 300), "label"), (BLUE, (750, 300), "label"))        # both sides can't be in one photo
    assert len(page(svc)["records"]) == 2
    send(svc, (GREY, (250, 300), "label"))                                    # an A side: joins the lone B side
    assert sorted(len(r["sides"]) for r in page(svc)["records"]) == [1, 2]
    send(svc, (GREY, (250, 300), "label"))                                    # another A side: a second copy, not a side
    assert sorted(len(r["sides"]) for r in page(svc)["records"]) == [1, 1, 2]


PINK, TEAL, OLIVE, NAVY, PLUM = (230, 120, 200), (20, 180, 180), (130, 130, 20), (10, 10, 90), (110, 20, 90)


def test_misread_catalog_numbers_and_names_still_pair_and_sleeves_join_their_record(svc, monkeypatch):
    """Decision 93, from real reads: a single's sides whose catalog numbers were misread (Fernwood 109 read F-175 and
    54-109, the company once as FERAWOOD), and a picture sleeve beside its record, then the sleeve's back."""
    monkeypatch.setitem(READS, PINK, {"artist": "Thomas Wayne with the DeLons", "title": "Tragedy", "label": "FERNWOOD RECORDS", "catno": "F-175"})
    monkeypatch.setitem(READS, TEAL, {"artist": "THOMAS WAYNE With the DeLons", "title": "Saturday Date", "label": "FERAWOOD RECORDS", "catno": "54-109"})
    monkeypatch.setitem(READS, OLIVE, {"artist": "Claudia Whitten", "title": "Give Me All the Love You've Got", "side": "A", "label": "Skillet Records"})
    monkeypatch.setitem(READS, NAVY, {"artist": "Claudia Whitten", "title": "Sing Me All the Love You've Got", "label": "Skillet Records", "catno": "127"})
    monkeypatch.setitem(READS, PLUM, {"artist": "CLAUDIA WHITTEN", "title": "Sing Me All the Love You've Got", "label": "Skillet", "catno": "127"})
    send(svc, (PINK, (250, 300), "label"), (OLIVE, (750, 300), "label"), (NAVY, (500, 750), "cover"))
    send(svc, (TEAL, (250, 300), "label"), (PLUM, (500, 750), "cover"))
    recs = page(svc)["records"]
    assert len(recs) == 2
    wayne = next(r for r in recs if r["artist"].lower().startswith("thomas"))
    assert sorted(s["title"] for s in wayne["sides"]) == ["Saturday Date", "Tragedy"]
    whitten = next(r for r in recs if r["artist"] == "Claudia Whitten")
    assert whitten["kind"] == '7"' and [s["type"] for s in whitten["sides"]].count("cover") == 2
    assert [s.get("side") for s in whitten["sides"] if s["type"] == "label"] == ["A"]


def test_a_company_alone_never_pairs_when_two_records_fit(svc, monkeypatch):
    monkeypatch.setitem(READS, PINK, {"artist": "Rick Nelson", "title": "Lonesome Town", "label": "Imperial", "catno": "5545"})
    monkeypatch.setitem(READS, TEAL, {"artist": "Rick Nelson", "title": "Hello Mary Lou", "label": "Imperial", "catno": "5741"})
    monkeypatch.setitem(READS, OLIVE, {"artist": "Rick Nelson", "title": "Travelin' Man", "label": "Imperial", "catno": "9999"})
    send(svc, (PINK, (250, 300), "label"), (TEAL, (750, 300), "label"))
    send(svc, (OLIVE, (250, 300), "label"))                          # either could be its other side: neither
    assert sorted(len(r["sides"]) for r in page(svc)["records"]) == [1, 1, 1]


def test_names_and_titles_read_a_little_differently_are_the_same():
    from needlestack.intake.service import _alike, company, norm, same_title
    assert _alike(norm("Shirley & Squirrely"), norm("Shirley & Squirrelly")) and not _alike(norm("Jerry Wallace"), norm("The Soul Surfers"))
    assert company("DeLite RECORDS") == company("De-Lite") and company("GRT") == "grt"
    assert same_title("Sing Me All the Love You've Got", "GIVE ME ALL THE LOVE YOU'VE GOT")
    assert same_title("A Happy Guy", "Don't Break My Breath / A Word / A Happy Guy") and not same_title("Tragedy", "Saturday Date")
    assert catno_core("No. 31656") == "31656"


def test_catalog_number_matching():
    assert catno_core("BUY 50 A") == catno_core("buy-50-b") == "buy50"
    assert _near("tc2140", "tc214") and _near("ms117", "mms117") and not _near("tc2140", "pb6000") and not _near("", "x")


def test_edit_merge_split_rotate_and_read_again(svc):
    send(svc, (RED, (250, 300), "label"), (BLUE, (750, 300), "label"))
    a, b = page(svc)["records"]
    code, out = svc.updateIntake(a["id"], {"artist": "Ian Dury & The Blockheads", "shelf": "45s crate",
                                           "sides": [{"item": a["sides"][0]["item"], "title": "Reasons to Be Cheerful (Part 3)"}]})
    assert code == 200 and out["artist"] == "Ian Dury & The Blockheads" and out["sides"][0]["title"] == "Reasons to Be Cheerful (Part 3)"
    code, m = svc.mergeIntake(a["id"], {"with": b["id"]})
    assert code == 200 and [s["side"] for s in m["sides"]] == ["A", "B"] and m["artist"] == "Ian Dury & The Blockheads"   # edits kept
    assert len(page(svc)["records"]) == 1
    item = m["sides"][1]["item"]
    code, r = svc.rotateIntakeItem(item, {"by": 90})
    side = next(s for s in r["sides"] if s["item"] == item)
    assert side["rotation"] == 90 and side["crop"] == f"{item}-r90.jpg" and (svc.dir / "crops" / side["crop"]).exists()
    assert not (svc.dir / "crops" / f"{item}-r0.jpg").exists()
    assert svc.readIntakeItem(item)[0] == 202
    svc.drain()
    code, n = svc.splitIntakeItem(item)
    assert code == 200 and n["id"] != a["id"] and len(page(svc)["records"]) == 2
    assert svc.splitIntakeItem(n["sides"][0]["item"])[0] == 409                # its only side
    assert svc.dismissIntake(n["id"])[0] == 200 and len(page(svc)["records"]) == 1
    assert svc.updateIntake(n["id"], {"artist": "x"})[0] == 404


def test_filing_proposes_what_you_checked_and_keeps_the_result(svc):
    send(svc, (RED, (250, 300), "label"))
    send(svc, (BLUE, (600, 500), "label"))
    rec = page(svc)["records"][0]
    code, out = svc.fileIntake(rec["id"], {"shelf": "45s crate"})
    assert code == 200 and out["status"] == "filed" and out["result"]["record_id"] == "local:41"
    assert svc.proposed[-1] == {"artist": "Ian Dury and the Blockheads", "kind": '7"', "label": "Stiff", "catno": "BUY 50 A", "shelf": "45s crate",
                                "sides": [{"side": "A", "title": "Reasons to Be Cheerful, Part 3"}, {"side": "B", "title": "Common as Muck"}],
                                "photo": {"file": rec["sides"][0]["crop"]}}                        # the A side's label
    assert not vc.errors(OPS["proposeRecord"]["request"], svc.proposed[-1])
    assert svc.fileIntake(rec["id"])[0] == 409                                # once
    assert page(svc)["records"][0]["status"] == "filed"                       # this week's filed ones stay listed


def test_filing_needs_an_artist_and_passes_catalog_refusals_through(svc):
    send(svc, (GREEN, (500, 500), "cover"))
    rec = page(svc)["records"][0]
    svc.updateIntake(rec["id"], {"artist": None})
    assert svc.fileIntake(rec["id"]) == (409, {"error": "say who the artist is first"})
    svc.propose = lambda body: (404, {"error": "couldn't find J.J. Cale – Naturally at the sources"})
    code, out = svc.fileIntake(rec["id"], {"artist": "J.J. Cale"})
    assert code == 404 and "couldn't find" in out["error"]
    rec = page(svc)["records"][0]
    assert rec["status"] == "open" and "couldn't find" in rec["error"]


def test_a_reader_failure_is_kept_and_a_retry_reads_again(svc):
    svc.reader.fail = "the reader is unreachable: connection refused"
    code, out = svc.uploadIntakePhoto(photo((RED, (500, 500), "label")))
    svc.drain()
    p = page(svc)
    assert p["photos"][0]["status"] == "failed" and "unreachable" in p["photos"][0]["error"] and not p["records"]
    svc.reader.fail = None
    svc.reader.next.append(boxes((RED, (500, 500), "label")))
    assert svc.retryIntakePhoto(out["photo_id"])[0] == 202
    svc.drain()
    assert page(svc)["records"][0]["sides"][0]["title"] == "Reasons to Be Cheerful, Part 3"


def test_nothing_found_or_a_manual_reader_makes_the_photo_one_item_to_type_in(tmp_path):
    cfg = vc.load_config({"intake": {"data": str(tmp_path / "i")}})
    svc = IntakeService(cfg, R.make(cfg))
    assert svc.reader.name == "manual"
    svc.uploadIntakePhoto(photo((RED, (500, 500), "label"), fmt="PNG"))
    svc.drain()
    rec = page(svc)["records"][0]
    assert rec["status"] == "open" and "artist" not in rec and rec["sides"][0]["status"] == "read" and "title" not in rec["sides"][0]
    assert Image.open(svc.dir / "crops" / rec["sides"][0]["crop"]).size == (1024, 768)   # the whole photo


def test_uploads_must_be_photos(svc):
    assert svc.uploadIntakePhoto(b"")[0] == 422
    assert svc.uploadIntakePhoto(b"<html>not a photo</html>")[0] == 415
    assert svc.getIntakeCrop("../intake.sqlite3")[0] == 404


# ---------- the openai_compat reader ----------

class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_openai_compat_two_passes_and_tolerant_parsing():
    sent = []

    def opener(req, timeout):
        body = json.loads(req.data)
        sent.append((req.full_url, body, dict(req.headers)))
        text = body["messages"][0]["content"][1]["text"]
        answer = ('```json\n[{"bbox_2d": [100, 120, 300, 330], "type": "label", "rotation": 180}, {"bbox_2d": [5, 5, 9, 9]}]\n```'
                  if text.startswith("This photo") else
                  'Sure: {"artist": "J.J. Cale", "title": "Call Me the Breeze", "side": "a", "catno": "null", "label": "catalog number as printed"}')
        return Resp(json.dumps({"choices": [{"message": {"content": answer}}]}).encode())

    r = R.OpenAICompat("http://reader.local/v1/", "vision-model", api_key="k", find_size=640, read_size=320,
                       body={"chat_template_kwargs": {"enable_thinking": False}}, opener=opener)
    im = Image.new("RGB", (4000, 3000), "white")
    assert r.find(im) == [{"box": [100.0, 120.0, 300.0, 330.0], "type": "label", "rotation": 180}]     # the tiny box dropped
    assert r.read(im, "label") == {"artist": "J.J. Cale", "title": "Call Me the Breeze", "side": "A"}
    url, body, h = sent[0]
    assert url == "http://reader.local/v1/chat/completions" and body["model"] == "vision-model" and h["Authorization"] == "Bearer k"
    assert body["chat_template_kwargs"] == {"enable_thinking": False} and body["temperature"] == 0


def test_openai_compat_failures_are_reader_errors():
    def down(req, timeout):
        raise urllib.error.URLError("connection refused")
    with pytest.raises(R.ReaderError, match="unreachable"):
        R.OpenAICompat("http://x/v1", "m", opener=down).find(Image.new("RGB", (10, 10)))
    with pytest.raises(R.ReaderError):
        R.parse_json("I can't see any labels.", list)


# ---------- over HTTP ----------

def test_the_server_routes_the_contract_with_admin_writes(svc):
    srv = serve(svc, "127.0.0.1:0", TOKEN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(method, path, data=None, token=TOKEN, ctype="application/json"):
        h = {"Content-Type": ctype, **({"Authorization": f"Bearer {token}"} if token else {})}
        req = urllib.request.Request(base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.headers.get("Content-Type"), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type"), e.read()

    try:
        img = photo((RED, (500, 500), "label"))
        assert call("POST", "/intake/photos", img, token=None, ctype="image/jpeg")[0] == 401
        svc.reader.next.append(boxes((RED, (500, 500), "label")))
        code, _, body = call("POST", "/intake/photos", img, ctype="image/jpeg")
        assert code == 202 and json.loads(body)["status"] == "queued"
        svc.drain()
        code, _, body = call("GET", "/intake", token=None)
        rec = json.loads(body)["records"][0]
        code, ctype, jpg = call("GET", f"/intake/crops/{rec['sides'][0]['crop']}", token=None)
        assert code == 200 and ctype == "image/jpeg" and jpg[:3] == b"\xff\xd8\xff"
        assert call("PATCH", f"/intake/{rec['id']}", json.dumps({"kind": "cassette"}).encode())[0] == 422
        code, _, body = call("POST", f"/intake/{rec['id']}/file", b"")                   # no body: file as it is
        assert code == 200 and json.loads(body)["status"] == "filed"
        assert call("GET", "/health", token=None)[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_sleeve_with_a_label_inside_it_is_that_records_own_and_not_a_record(svc):
    # decision 94: a plain or company sleeve, seen through its hole, isn't a record and isn't read
    svc.reader.next.append(boxes((RED, (250, 300), "label"), (BLUE, (750, 300), "label")) +
                           [{"box": [100, 50, 420, 560], "type": "cover", "rotation": 0}])
    svc.uploadIntakePhoto(photo((RED, (250, 300), "label"), (BLUE, (750, 300), "label")))
    svc.drain()
    recs = page(svc)["records"]
    assert len(recs) == 2 and all(r["kind"] == '7"' and [s["type"] for s in r["sides"]] == ["label"] for r in recs)


def test_a_picture_sleeve_is_sized_against_the_labels_beside_it(svc):
    send(svc, (RED, (250, 300), "label"), (GREEN, (700, 600), "cover"))       # 1.4x its neighbour label: a 7"
    sleeve = [r for r in page(svc)["records"] if r["sides"][0]["type"] == "cover"][0]
    assert sleeve["kind"] == '7"'
    send(svc, (GREEN, (500, 500), "cover"))                                     # nothing to compare: as before, an LP
    alone = [r for r in page(svc)["records"] if r["sides"][0]["type"] == "cover"]
    assert sorted(r["kind"] for r in alone) == ['7"', "LP"]


def test_unsleeve_tidies_what_an_older_intake_left_open_once(svc, monkeypatch):
    import needlestack.intake.service as S
    monkeypatch.setattr(S, "own_sleeves", lambda found: set())
    monkeypatch.setattr(S, "cover_kind", lambda *a: "LP")
    svc.reader.next.append(boxes((RED, (250, 300), "label"), (BLUE, (750, 300), "label"), (GREEN, (700, 750), "cover")) +
                           [{"box": [100, 50, 420, 560], "type": "cover", "rotation": 0}])
    svc.uploadIntakePhoto(photo((RED, (250, 300), "label"), (BLUE, (750, 300), "label"), (GREEN, (700, 750), "cover")))
    svc.drain()
    assert len(page(svc)["records"]) == 4                       # the old way: the own sleeve is a record of its own
    monkeypatch.undo()
    assert svc.unsleeve() >= 2
    recs = page(svc)["records"]
    assert len(recs) == 3 and sorted(r["kind"] for r in recs) == ['7"'] * 3
    assert svc.unsleeve() == 0                                  # once: a second start changes nothing


def test_a_read_keeps_the_numbers_and_names_that_are_not_the_artist_title_or_catalog_number():
    got = R.clean_read({"artist": "ABBA", "title": "Dancing Queen", "catno": "45-3372", "matrix": "ST-A-32899 SP",
                        "time": "3:50", "rpm": 45, "writers": "Andersson, Ulvaeus", "publisher": "Countless Songs (BMI)",
                        "producer": None, "album": "null", "promo": "yes", "sound": "Stereo", "other": ["$1.29", "", None]})
    assert got == {"artist": "ABBA", "title": "Dancing Queen", "catno": "45-3372", "matrix": "ST-A-32899 SP", "time": "3:50",
                   "rpm": "45", "writers": "Andersson, Ulvaeus", "publisher": "Countless Songs (BMI)", "sound": "stereo",
                   "other": ["$1.29"]}                                  # promo only when it's true; nulls dropped
    assert R.clean_read({"catno": "ZTSP-64862", "matrix": "ZTSP 64862", "promo": True}) == {"matrix": "ZTSP 64862", "promo": True}


class PromoReader(FakeReader):
    def read(self, image, kind):
        c = image.getpixel((image.width // 2, image.height // 2))
        out = {"artist": "The Blue Emotions", "title": "Sincerely", "label": "Ambient Sound", "catno": "ZS4 03409"}
        if c[2] > 100:                                   # the other side: its number only as the matrix
            return {**{k: v for k, v in out.items() if k != "catno"}, "promo": True, "matrix": "ZS4 03409-3"}
        return {**out, "promo": True} if c[0] > 100 else out


def test_a_promo_with_the_same_song_on_both_sides_is_one_record(svc):
    svc.reader = PromoReader()
    send(svc, (RED, (250, 300), "label"))
    send(svc, (BLUE, (750, 300), "label"))                # both promos (the other read with only a matrix): one record
    assert len(page(svc)["records"]) == 1


def test_the_same_song_twice_without_promo_is_still_two_copies(svc):
    svc.reader = PromoReader()
    send(svc, (GREEN, (250, 300), "label"))
    send(svc, (GREEN, (750, 300), "label"))
    assert len(page(svc)["records"]) == 2


# ---------- filing twice at once, the store, big photos ----------

def test_filing_the_same_record_twice_at_once_makes_one_catalog_record(svc):
    send(svc, (GREEN, (500, 500), "cover"))
    rid = page(svc)["records"][0]["id"]
    inside, release, calls = threading.Event(), threading.Event(), []

    def propose(body):                                       # the catalog is slow: the second file arrives meanwhile
        calls.append(body)
        inside.set()
        release.wait(5)
        return 200, {"record_id": "local:41", "status": "confirmed", "artist": body["artist"], "title": "Naturally",
                     "matched": False}
    svc.propose = propose
    first = {}
    t = threading.Thread(target=lambda: first.update(r=svc.fileIntake(rid)))
    t.start()
    assert inside.wait(5)
    code, out = svc.fileIntake(rid)
    assert code == 409 and "being filed" in out["error"]
    assert svc.updateIntake(rid, {"shelf": "x"})[0] == 409 and svc.dismissIntake(rid)[0] == 409
    release.set()
    t.join(5)
    assert first["r"][0] == 200 and len(calls) == 1 and svc.fileIntake(rid) == (409, {"error": "already filed"})


def test_a_failed_file_releases_the_claim(svc):
    send(svc, (GREEN, (500, 500), "cover"))
    rid = page(svc)["records"][0]["id"]

    def boom(body):
        raise RuntimeError("catalog fell over")
    svc.propose = boom
    with pytest.raises(RuntimeError):
        svc.fileIntake(rid)
    assert svc._rec(rid)["status"] == "open"
    svc.propose = lambda body: (502, {"error": "catalog down"})
    assert svc.fileIntake(rid)[0] == 502 and svc._rec(rid)["status"] == "open"
    svc.propose = lambda body: (200, {"record_id": "local:41", "status": "confirmed", "artist": "J.J. Cale",
                                      "title": "Naturally", "matched": False})
    assert svc.fileIntake(rid)[0] == 200


def test_a_file_cut_short_by_a_restart_is_open_again(tmp_path, svc):
    send(svc, (GREEN, (500, 500), "cover"))
    rid = page(svc)["records"][0]["id"]
    svc.store.q("UPDATE records SET status='filing' WHERE id=?", rid)            # the process died mid-file
    again = IntakeService(svc.cfg, FakeReader(), propose=None, data_dir=svc.dir)
    r = again._rec(rid)
    assert r["status"] == "open" and "cut short" in r["error"]


def test_the_intake_store_is_wal_with_a_busy_timeout(svc):
    assert svc.store.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert svc.store.db.execute("PRAGMA busy_timeout").fetchone()[0] >= 10_000


def test_a_photo_too_many_pixels_is_a_413_not_decoded(svc, monkeypatch):
    from needlestack.intake import service as S
    monkeypatch.setattr(S, "MAX_PIXELS", 1_000_000)          # 2000x1500 = 3 MP: over
    code, out = svc.uploadIntakePhoto(photo((RED, (500, 500), "label")))
    assert code == 413 and "megapixels" in out["error"]
    monkeypatch.setattr(S, "MAX_PIXELS", 100_000_000)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1_000_000)   # Pillow's own bomb check: a 413 too, never a 500
    code, out = svc.uploadIntakePhoto(photo((RED, (500, 500), "label")))
    assert code == 413 and "too big" in out["error"]
