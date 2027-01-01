"""catalog sources: MusicBrainz, Discogs, Cover Art Archive, the resolver. Fixture transport only - no network."""
import json

import pytest

import needlestack.contracts as vc
from needlestack.catalog.http import Http, SourceError, user_agent
from needlestack.catalog.resolve import Resolver, check_draft, cover_file, merge, to_record
from needlestack.catalog.sources import parse_ref
from needlestack.catalog.sources.discogs import Discogs, artist_name, seconds, title_of
from needlestack.catalog.sources.musicbrainz import MusicBrainz
from needlestack.catalog.store import CatalogStore
from fakes.http import FixtureTransport, NoRoute

GYBR = "80df0f1b-4ce7-348a-aa1b-0d31ebff111a"
CONTACT = "https://example.org/my-records"
DEFAULTS = vc.load_config({})["catalog"]


class Clock:
    def __init__(self):
        self.t, self.slept = 1000.0, []

    def sleep(self, s):
        self.slept.append(round(s, 2))
        self.t += s

    def mono(self):
        return self.t


@pytest.fixture
def net():
    return FixtureTransport()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store():
    return CatalogStore()


@pytest.fixture
def http(net, store, clock):
    return Http(CONTACT, store, transport=net, sleep=clock.sleep, monotonic=clock.mono)


def resolver(net, store, tmp_path, clock, token=None, **cfg):
    h = Http(CONTACT, store, transport=net, sleep=clock.sleep, monotonic=clock.mono)
    return Resolver({**DEFAULTS, **cfg}, http=h, store=store, covers_dir=tmp_path / "covers", discogs_token=token)


# ---------- refs ----------

@pytest.mark.parametrize("s,want", [
    (f"https://musicbrainz.org/release-group/{GYBR}", ("mb-rg", GYBR)),
    (f"https://musicbrainz.org/release/{GYBR}?tab=x", ("mb-release", GYBR)),
    (GYBR, ("mb-rg", GYBR)), (f"rg:{GYBR}", ("mb-rg", GYBR)), (f"mb:{GYBR}", ("mb-release", GYBR)),
    ("https://www.discogs.com/release/1674233-Joy-Division-Unknown-Pleasures", ("discogs-release", "1674233")),
    ("https://www.discogs.com/fr/master/4805-Joy-Division", ("discogs-master", "4805")),
    ("discogs:2412609", ("discogs-release", "2412609")),
])
def test_parse_ref(s, want):
    assert parse_ref(s) == want


@pytest.mark.parametrize("s", ["https://example.org/release/1", "rg:nope", "", "discogs:abc"])
def test_parse_ref_rejects(s):
    with pytest.raises(ValueError):
        parse_ref(s)


def test_every_api_url_example_parses():
    """Links the API contract accepts are links the catalog understands."""
    for name, doc in vc.examples("api/addRecord").items():
        if not name.startswith("request"):
            continue
        if "url" in doc:
            parse_ref(doc["url"])


# ---------- http: polite, cached, offline-safe ----------

def test_user_agent_carries_the_contact(http, net):
    http.json(f"https://musicbrainz.org/ws/2/release-group/{GYBR}?fmt=json")
    assert net.calls[0][1]["User-Agent"] == user_agent(CONTACT) and CONTACT in user_agent(CONTACT)


def test_default_contact_is_the_project():
    assert DEFAULTS["contact"].startswith("https://github.com/")


def test_cache_answers_repeat_requests(http, net):
    url = f"https://musicbrainz.org/ws/2/release-group/{GYBR}?fmt=json"
    assert http.json(url) == http.json(url) and len(net.calls) == 1


def test_404_is_none_and_cached(http, net):
    url = "https://musicbrainz.org/ws/2/release-group/00000000-0000-4000-8000-000000000000?fmt=json"
    assert http.json(url) is None and http.json(url) is None and len(net.calls) == 1


def test_rate_limit_per_host(http, clock):
    for i in range(3):
        http.get(f"https://musicbrainz.org/ws/2/release-group/{GYBR}?n={i}")
    http.get("https://coverartarchive.org/release-group/x/front-500")
    assert clock.slept == [1.1, 1.1]                  # MusicBrainz: >= 1 s apart; the Cover Art Archive: no gap


def test_retry_after_is_honoured(store, clock):
    seq = iter([(503, {"Retry-After": "7"}, b""), (200, {}, b"{}")])
    net = FixtureTransport(overrides=[(r".", lambda url: next(seq))])
    h = Http(CONTACT, store, transport=net, sleep=clock.sleep, monotonic=clock.mono)
    assert h.json("https://musicbrainz.org/ws/2/x") == {} and 7.0 in clock.slept


def test_a_long_retry_after_is_a_source_error_not_a_sleep(store, clock):
    """Retry-After: 86400 meant the catalog slept about three days (once per attempt)."""
    seq = iter([(429, {"Retry-After": "86400"}, b""), (200, {}, b"{}")])
    net = FixtureTransport(overrides=[(r".", lambda url: next(seq))])
    h = Http(CONTACT, store, transport=net, sleep=clock.sleep, monotonic=clock.mono)
    with pytest.raises(SourceError, match="wait"):
        h.get("https://musicbrainz.org/ws/2/x")
    assert max(clock.slept, default=0) <= 60 and len(net.calls) == 1


def test_offline_is_a_source_error(store, clock):
    def down(url, headers, timeout):
        raise OSError("network unreachable")
    h = Http(CONTACT, store, transport=down, sleep=clock.sleep, monotonic=clock.mono)
    with pytest.raises(SourceError):
        h.get("https://musicbrainz.org/ws/2/x")


def test_client_errors_are_not_retried(store, clock):
    net = FixtureTransport(overrides=[(r".", 401)])
    with pytest.raises(SourceError):
        Http(CONTACT, store, transport=net, sleep=clock.sleep, monotonic=clock.mono).get("https://api.discogs.com/x")
    assert len(net.calls) == 1


def test_unrouted_url_never_reaches_the_network(http):
    with pytest.raises(NoRoute):
        http.get("https://example.org/anything")


# ---------- MusicBrainz ----------

def test_search_ranks_the_album_first(http):
    hits = MusicBrainz(http).search("Elton John", "Goodbye Yellow Brick Road")
    assert hits[0]["ref"] == f"rg:{GYBR}" and hits[0]["year"] == "1973"


def test_search_by_main_artist_only(http):
    assert MusicBrainz(http).search("Mountain feat. Leslie West", "Twin Peaks")[0]["title"] == "Twin Peaks"


def test_search_miss(http):
    assert MusicBrainz(http).search("Nobody", "Nothing") == []


def test_best_release_prefers_side_letters_on_vinyl(http):
    d = MusicBrainz(http).draft(f"rg:{GYBR}")
    ns = [t["n"] for t in d["tracks"]]
    assert ns[:3] == ["A1", "A2", "A3"] and ns[-1] == "D5" and len(ns) == 17 and len(set(ns)) == 17
    assert d["vinyl"] and d["year"] == "1973" and d["artist"] == "Elton John"
    assert d["genres"][0] == "Rock" and all(t["len"] for t in d["tracks"])
    check_draft(d)


def test_the_pressing_you_own_numbered_per_disc(http):
    """The 1973 original numbers each disc from 1: positions become disc-qualified."""
    d = MusicBrainz(http).draft("mb:00c29cb4-7411-3932-ae77-10db473c9de9")
    ns = [t["n"] for t in d["tracks"]]
    assert ns[:2] == ["1-1", "1-2"] and ns[8] == "2-1" and ns[-1] == "2-9"
    assert d["id"] == f"rg:{GYBR}" and d["release"] == "mb:00c29cb4-7411-3932-ae77-10db473c9de9"
    check_draft(d)


def test_side_long_tracks(http):
    d = MusicBrainz(http).draft("rg:17c86f9c-f12d-4c45-a9e7-cd7331fb0602")
    assert [t["n"] for t in d["tracks"]][-2:] == ["C", "D"] and d["tracks"][-1]["len"] == 940.0


def test_heard_titles_pick_the_pressing(http):
    """The two 1974 pressings run in different orders: the order the songs were heard picks the pressing."""
    tp = "rg:17c86f9c-f12d-4c45-a9e7-cd7331fb0602"
    assert MusicBrainz(http).draft(tp)["release"] == "mb:1ad9350c-cefb-4fe3-802f-108c73e098ac"
    d = MusicBrainz(http).draft(tp, heard=["Nantucket Sleigh Ride (Conclusion)", "Crossroader"])
    assert d["release"] == "mb:b37b1dc3-c763-4402-a7e1-31818f738099"


def test_missing_release_group(http):
    with pytest.raises(SourceError):
        MusicBrainz(http).draft("rg:00000000-0000-4000-8000-000000000000")


def test_mb_collection(http):
    assert list(MusicBrainz(http).collection("5a1b2c3d-0000-4000-8000-00000000abcd")) == [
        "mb:00c29cb4-7411-3932-ae77-10db473c9de9", "mb:1cbf8f07-a088-4d44-8b54-edd27630a9d9"]


# ---------- Discogs ----------

@pytest.mark.parametrize("artists,want", [
    ([{"name": "Joy Division", "join": "="}, {"name": "ジョイ・ディヴィジョン", "join": ""}], "Joy Division"),
    ([{"name": "Prince (2)", "join": ""}], "Prince"),
    ([{"name": "Simon", "join": "&"}, {"name": "Garfunkel", "join": ""}], "Simon & Garfunkel"),
    ([{"name": "A", "join": ","}, {"name": "B", "join": ""}], "A, B"),
])
def test_discogs_artist_names(artists, want):
    assert artist_name(artists) == want


def test_discogs_small_parsers():
    assert title_of("Unknown Pleasures = アンノウン・プレジャーズ") == "Unknown Pleasures"
    assert seconds("4:58") == 298.0 and seconds("1:02:03") == 3723.0 and seconds("") is None and seconds("?") is None


def test_discogs_release_with_headings(http):
    d = Discogs(http, token="t").draft("discogs-release:1674233")
    assert d["artist"] == "Joy Division" and d["title"] == "Unknown Pleasures" and d["year"] == "1984"
    assert [t["n"] for t in d["tracks"]] == [f"A{i}" for i in range(1, 6)] + [f"B{i}" for i in range(1, 6)]
    assert d["tracks"][0] == {"n": "A1", "title": "Disorder", "len": 216.0}
    assert d["styles"] == ["New Wave", "Post-Punk"] and d["kind"] == "LP"
    check_draft(d)


def test_discogs_master_resolves_its_main_release(http):
    assert Discogs(http, token="t").draft("discogs-master:215489")["id"] == "discogs:2412609"


def test_discogs_double_lp(http):
    d = Discogs(http, token="t").draft("discogs-release:2412609")
    assert d["tracks"][-1]["n"] == "D4" and len(d["tracks"]) == 14 and d["artist"] == "Kesha"


def test_discogs_collection_pages(http):
    assert list(Discogs(http, token="t").collection("someone")) == ["discogs:1674233", "discogs:2412609", "discogs:90010"]


def test_discogs_without_a_token_says_how_to_get_one_and_sends_nothing(http, net):
    assert Discogs(http).search("Elton John", "Goodbye Yellow Brick Road") == []
    with pytest.raises(SourceError, match="NEEDLESTACK_DISCOGS_TOKEN"):
        Discogs(http).draft("discogs-release:2412609")
    with pytest.raises(SourceError, match="Generate new token"):
        list(Discogs(http).collection("someone"))
    assert net.calls == []


def test_a_discogs_link_without_a_token_is_an_error_with_the_fix(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock).resolve({"discogs": 1674233})
    assert r["status"] == "error" and "NEEDLESTACK_DISCOGS_TOKEN" in r["reason"]


def test_discogs_token_is_sent_but_never_cached(http, net, store):
    Discogs(http, token="s3cret").draft("discogs-release:2412609")
    assert net.calls[0][1]["Authorization"] == "Discogs token=s3cret"
    assert not store.db.execute("SELECT 1 FROM cache WHERE url LIKE '%s3cret%' OR body LIKE '%s3cret%'").fetchone()


# ---------- resolver: preferences ----------

def test_default_posture_is_musicbrainz_only(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock).resolve({"artist": "Elton John", "title": "Goodbye Yellow Brick Road"})
    assert r["status"] == "found" and r["draft"]["sources"] == ["musicbrainz"]
    assert not any("discogs" in u for u, _ in net.calls)
    assert r["cover"].startswith("covers/") and (tmp_path / r["cover"]).read_bytes()[:2] == b"\xff\xd8"


def test_link_is_trusted_and_identity_comes_from_its_source(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock, token="t").resolve({"url": "https://www.discogs.com/release/1674233-x"})
    assert r["status"] == "found" and r["draft"]["id"] == "discogs:1674233"
    assert r["cover"] is None                           # artwork = [musicbrainz] and MusicBrainz didn't name it


def test_details_follow_lookups_order(net, store, tmp_path, clock):
    mb_first = resolver(net, store, tmp_path, clock, token="t", lookups=["musicbrainz", "discogs"]).resolve({"musicbrainz": GYBR})
    dc_first = resolver(net, store, tmp_path, clock, token="t", lookups=["discogs", "musicbrainz"]).resolve({"musicbrainz": GYBR})
    assert mb_first["draft"]["genres"][0] == "Rock" and mb_first["draft"]["genres"] != dc_first["draft"]["genres"]
    assert dc_first["draft"]["genres"] == ["Rock", "Pop"] and dc_first["draft"]["styles"] == ["Pop Rock", "Glam"]
    assert mb_first["draft"]["id"] == dc_first["draft"]["id"] == f"rg:{GYBR}"      # identity stays with the link


def test_artwork_follows_its_own_order(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock, token="t", lookups=["musicbrainz"], artwork=["discogs", "musicbrainz"]).resolve({"musicbrainz": GYBR})
    assert any("i.discogs.com" in u for u, _ in net.calls) and not any("coverartarchive" in u for u, _ in net.calls)
    assert r["cover"]


def test_cover_falls_back_to_the_release_group(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock).resolve({"artist": "Mountain", "title": "Twin Peaks"})
    assert r["cover"].endswith(".png")                 # release front 404 -> release-group front


def test_unknown_sources_are_noted_not_fatal(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock, lookups=["bandcamp", "musicbrainz"]).resolve({"musicbrainz": GYBR})
    assert r["status"] == "found" and "bandcamp: not available yet" in r["notes"]


def test_offline_is_an_error_result_not_a_crash(store, tmp_path, clock):
    def down(url, headers, timeout):
        raise OSError("offline")
    h = Http(CONTACT, store, transport=down, sleep=clock.sleep, monotonic=clock.mono, attempts=1)
    r = Resolver(DEFAULTS, http=h, covers_dir=tmp_path).resolve({"musicbrainz": GYBR})
    assert r["status"] == "error" and "unavailable" in r["reason"]


def test_by_name_not_found(net, store, tmp_path, clock):
    assert resolver(net, store, tmp_path, clock).resolve({"artist": "Nobody", "title": "Nothing"})["status"] == "notfound"


def test_by_name_review_for_loose_title(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock).resolve({"artist": "Mountain", "title": "Twin Peaks Live"})
    assert r["status"] == "review" and "loosely" in r["reason"]


def test_merge_fills_missing_lengths_by_title():
    a = {"source": "a", "id": "rg:1", "artist": "X", "title": "Y", "tracks": [{"n": "A1", "title": "One", "len": None}]}
    b = {"source": "b", "id": "discogs:1", "artist": "X", "title": "Y", "year": "1970",
         "tracks": [{"n": "A1", "title": "One (Remastered)", "len": 180.0}]}
    m = merge({"a": a, "b": b}, ["a", "b"])
    assert m["tracks"][0]["len"] == 180.0 and m["year"] == "1970" and m["id"] == "rg:1"


def test_cover_file_names():
    assert cover_file("rg:1", b"\xff\xd8\xff").endswith(".jpg") and cover_file("rg:1", b"\x89PNG\r\n\x1a\n").endswith(".png")
    assert cover_file("rg:1", b"x") != cover_file("rg:2", b"x")


# ---------- end to end: resolved records satisfy the catalog contract ----------

@pytest.mark.parametrize("choice", [{"musicbrainz": GYBR}, {"url": "https://musicbrainz.org/release/00c29cb4-7411-3932-ae77-10db473c9de9"},
                                    {"artist": "Fleetwood Mac", "title": "Rumours"}, {"artist": "Mountain", "title": "Twin Peaks"},
                                    {"discogs": 1674233}, {"url": "https://www.discogs.com/master/215489"}])
def test_resolved_records_go_into_the_store(net, store, tmp_path, clock, choice):
    vc.validate("api#/$defs/add_record", choice)
    r = resolver(net, store, tmp_path, clock, token="t").resolve(choice)
    assert r["status"] == "found", r
    check_draft(r["draft"])
    rec = store.add(to_record(r, shelf="Rock"))
    assert rec["tracks"] and rec["shelf"] == "Rock"


# ---------- Apple Music ----------
from needlestack.catalog.sources.apple import Apple, clean
from needlestack.catalog.sources.wikipedia import Wikipedia, plain, tracklists

WU = "apple:1746566237"


@pytest.mark.parametrize("raw,want", [
    ("Enter the Wu-Tang (36 Chambers)", "Enter the Wu-Tang (36 Chambers)"),
    ("Unknown Pleasures (2019 Digital Master)", "Unknown Pleasures"),
    ("Triumph - Single", "Triumph"),
    ("Tearz (feat. RZA & Ghostface Killah)", "Tearz"),
    ("Can It Be All So Simple (Radio Edit)", "Can It Be All So Simple (Radio Edit)"),
    ("Dead Souls (Live)", "Dead Souls (Live)"),
])
def test_apple_titles(raw, want):
    assert clean(raw) == want


def test_apple_search_finds_the_album_not_the_compilations(http):
    hits = Apple(http).search("Wu-Tang Clan", "Enter the Wu-Tang (36 Chambers)")
    assert hits[0]["ref"] == WU and hits[0]["year"] == "1993"
    assert all("Essential" not in h["title"] for h in hits)


def test_apple_draft(http):
    d = Apple(http).draft(WU)
    assert d["artist"] == "Wu-Tang Clan" and d["title"] == "Enter the Wu-Tang (36 Chambers)" and not d["vinyl"]
    assert [t["n"] for t in d["tracks"]] == [str(i) for i in range(1, 10)]
    assert d["tracks"][-1]["title"] == "Tearz" and all(t["len"] for t in d["tracks"])
    assert d["covers"][0].endswith("600x600bb.jpg")
    check_draft(d)


def test_apple_is_digital_so_a_name_match_is_review(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock, lookups=["apple"], artwork=["apple"]).resolve(
        {"artist": "Wu-Tang Clan", "title": "Enter the Wu-Tang (36 Chambers)"})
    assert r["status"] == "review" and "vinyl" in r["reason"] and r["cover"]


def test_apple_link(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock).resolve({"url": "https://music.apple.com/us/album/enter-the-wu-tang-36-chambers/1746566237"})
    assert r["status"] == "found" and r["draft"]["id"] == WU


# ---------- Wikipedia ----------

def test_wikitext_plain():
    assert plain("[[Shadowplay (Joy Division song)|Shadowplay]]<ref>x</ref>") == "Shadowplay"
    assert plain("'''\"New Dawn Fades\"'''") == "New Dawn Fades"


def test_tracklists_by_side_and_by_disc():
    text = ("{{Track listing\n| headline = Disc one\n| title1 = One\n| length1 = 1:00\n| title2 = Two\n}}\n"
            "{{Track listing\n| headline = Disc two\n| title1 = Three\n}}")
    assert tracklists(text) == [{"side": None, "tracks": [(1, "One", 60.0), (2, "Two", None)]},
                                {"side": None, "tracks": [(1, "Three", None)]}]


def test_wikipedia_draft_with_sides(http):
    d = Wikipedia(http).draft("wikipedia:en:50001")
    assert d["artist"] == "Joy Division" and d["year"] == "1979" and d["genres"] == ["Post-punk", "Gothic rock"]
    assert [t["n"] for t in d["tracks"]] == [f"A{i}" for i in range(1, 6)] + [f"B{i}" for i in range(1, 6)]
    assert d["tracks"][1] == {"n": "A2", "title": "Day of the Lords", "len": 288.0}
    assert d["tracks"][6]["title"] == "Shadowplay"
    check_draft(d)


def test_wikipedia_numbered_straight_through_restarts_per_side(http):
    """Articles often number 1..17 across four sides: side two's first track is still B1."""
    d = Wikipedia(http).draft("wikipedia:en:Goodbye_Yellow_Brick_Road")
    ns = [t["n"] for t in d["tracks"]]
    assert ns[:4] == ["A1", "A2", "A3", "B1"] and ns[-1] == "D5" and len(ns) == 17
    assert d["genres"] == ["Pop rock", "Glam rock"] and d["year"] == "1973"


def test_wikipedia_search_skips_a_tribute_of_the_same_name(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock, lookups=["wikipedia"], artwork=["wikipedia"]).resolve(
        {"artist": "Joy Division", "title": "Unknown Pleasures"})
    assert r["status"] == "found" and r["draft"]["id"] == "wikipedia:en:50001" and r["cover"]
    assert any("prop=pageimages" in u for u, _ in net.calls)


def test_wikipedia_link_and_missing_article(net, store, tmp_path, clock):
    res = resolver(net, store, tmp_path, clock)
    assert res.resolve({"url": "https://en.wikipedia.org/wiki/Unknown_Pleasures_(nope)"})["status"] == "error"
    assert parse_ref("https://en.wikipedia.org/wiki/Unknown_Pleasures") == ("wikipedia-page", "en:Unknown_Pleasures")


def test_wikipedia_details_fill_a_discogs_record(net, store, tmp_path, clock):
    """Discogs names the pressing you own; Wikipedia, listed first in lookups, supplies the genres."""
    r = resolver(net, store, tmp_path, clock, token="t", lookups=["wikipedia", "musicbrainz"]).resolve({"discogs": 1674233})
    assert r["draft"]["id"] == "discogs:1674233" and r["draft"]["genres"] == ["Post-punk", "Gothic rock"]
    assert r["draft"]["styles"] == ["New Wave", "Post-Punk"]


def test_no_source_is_unavailable_any_more(net, store, tmp_path, clock):
    r = resolver(net, store, tmp_path, clock, lookups=["apple", "wikipedia", "discogs", "musicbrainz"]).resolve({"musicbrainz": GYBR})
    assert not any("not available" in n for n in r["notes"])


@pytest.mark.parametrize("choice", [{"url": "https://music.apple.com/us/album/enter-the-wu-tang-36-chambers/1746566237"},
                                    {"url": "https://en.wikipedia.org/wiki/Goodbye_Yellow_Brick_Road"}])
def test_apple_and_wikipedia_records_go_into_the_store(net, store, tmp_path, clock, choice):
    vc.validate("api#/$defs/add_record", choice)
    r = resolver(net, store, tmp_path, clock).resolve(choice)
    assert r["status"] == "found", r
    assert store.add(to_record(r))["tracks"]


def test_discogs_song_search_falls_back_to_free_text_when_the_artist_field_finds_nothing():
    """From real intake photos: "THOMAS WAYNE With the DeLons" by the artist field finds nothing; the free-text search
    (what a person types) finds the single."""
    d = Discogs(None, token="t")
    asked = []

    def get(path, **kw):
        asked.append(kw)
        if path == "database/search":
            return {"results": [] if "artist" in kw else [{"id": 7}], "pagination": {"items": 0 if "artist" in kw else 1}}
        raise AssertionError(path)
    d._get = get
    d.draft = lambda ref, heard=(): {"artist": "Thomas Wayne With The DeLons", "kind": '7"',
                                     "tracks": [{"title": "Tragedy"}, {"title": "Saturday Date"}]}
    assert d.release_with("THOMAS WAYNE With the DeLons", ["TRAGEDY"], single=True) == ("discogs:7", False)
    assert asked[1]["q"] == "THOMAS WAYNE With the DeLons TRAGEDY" and "artist" not in asked[1]
