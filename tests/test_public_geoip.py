"""Decision 91: public downloads DB-IP's Lite databases itself and keeps them current (a fake download server)."""
import gzip
import io
import urllib.error
from datetime import datetime, timezone

import needlestack.contracts as vc
from needlestack.public import geoip as G
from needlestack.public.listeners import downloaded

DEC = datetime(2026, 12, 30, 12, tzinfo=timezone.utc).timestamp()
JAN2 = datetime(2027, 1, 2, 12, tzinfo=timezone.utc).timestamp()


def mmdb(tag):
    return b"\x00" * 2048 + tag.encode() + G.MARKER + b"metadata"


class Server:
    """Serves the months in `published`; counts requests."""
    def __init__(self, published, body=mmdb):
        self.published, self.body, self.got = published, body, []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.got.append(url)
        month = url.rsplit("-lite-", 1)[1][:7]
        if month not in self.published:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return io.BytesIO(gzip.compress(self.body(url)))


def rig(tmp_path, server, now):
    news = []
    d = G.GeoDownloads(tmp_path, opener=server, clock=lambda: now[0], on_new=lambda db, p: news.append(db),
                       log=lambda *a: None)
    return d, news


def test_months_wrap_the_year():
    assert G.months(JAN2) == ("2027-01", "2026-12") and G.months(DEC) == ("2026-12", "2026-11")


def test_first_run_downloads_both_then_waits_for_the_next_month(tmp_path):
    now = [DEC]
    srv = Server({"2026-11", "2026-12"})
    d, news = rig(tmp_path, srv, now)
    assert d.check()[0] == "yellow" and "no places database yet" in d.check()[1]
    d.refresh()
    assert news == ["city", "asn"] and d.path("city").read_bytes().startswith(b"\x00") and d.have("asn")
    assert [u.rsplit("/", 1)[1] for u in srv.got] == ["dbip-city-lite-2026-12.mmdb.gz", "dbip-asn-lite-2026-12.mmdb.gz"]
    assert d.check() == ("green", "places 2026-12, networks 2026-12")
    srv.got.clear()
    d.refresh()
    assert srv.got == []                                              # this month's is here: nothing to do
    now[0] = JAN2                                                     # January's isn't out yet
    d.refresh()
    assert len(srv.got) == 2 and news == ["city", "asn"]              # asked for 2027-01, kept December's
    assert d.state["city"]["month"] == "2026-12" and d.state["city"]["error"] is None
    srv.got.clear()
    d.refresh()
    assert srv.got == []                                              # asked under CHECK_S ago: wait
    srv.published.add("2027-01")
    now[0] += G.CHECK_S
    d.refresh()
    assert d.state["city"]["month"] == "2027-01" and news[-2:] == ["city", "asn"]
    assert not list(d.dir.glob(".*part"))                             # no leftovers


def test_a_bad_download_keeps_the_old_file(tmp_path):
    now = [DEC]
    d, news = rig(tmp_path, Server({"2026-12"}), now)
    d.refresh()
    before = d.path("city").read_bytes()
    now[0] = JAN2
    d.opener = Server({"2027-01"}, body=lambda url: b"<html>an error page</html>")
    d.refresh()
    assert d.path("city").read_bytes() == before and "not a MaxMind-format database" in d.state["city"]["error"]
    now[0] = JAN2 + 50 * 86400                                        # and it stays failing: status says so
    st, why = d.check()
    assert st == "yellow" and "places 2026-12 is 53 days old" in why


def test_the_action_downloads_in_the_background(tmp_path):
    now = [DEC]
    d, news = rig(tmp_path, Server({"2026-12"}), now)
    a = d.action()
    assert a.id == "geoip" and "within a few minutes" in a.run()


def test_listeners_use_the_downloads_unless_a_path_is_given(tmp_path):
    w = vc.load_config({"public": {"data": str(tmp_path), "geoip_download": True}})["public"]
    assert downloaded(w, "city") == ""                                # not downloaded yet
    (tmp_path / "geo").mkdir()
    (tmp_path / "geo" / "dbip-city-lite.mmdb").write_bytes(mmdb("x"))
    assert downloaded(w, "city").endswith("geo/dbip-city-lite.mmdb")
    assert downloaded({**w, "geoip_download": False}, "city") == ""
