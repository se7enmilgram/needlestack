"""The publisher: catalog -> rules -> targets (a directory, a git work tree with a bare remote)."""
import json
import shutil
import subprocess

import pytest

import needlestack.contracts as vc
from needlestack.publisher import rules
from needlestack.publisher.__main__ import component
from needlestack.publisher.service import Publisher
from needlestack.publisher.targets import DirTarget, GitTarget


def cat(plays=0, title="Prince", gen="2026-12-19", cover="covers/abc.jpg"):
    return {"version": 1, "generated": gen, "etag": f"e{plays}{title}", "count": 1, "albums": [
        {"id": "rg:prince", "kind": "LP", "artist": "Prince", "title": title, "plays": plays, "last_played": None,
         "cover": cover, "tracks": [{"n": "A1", "title": "I Wanna Be Your Lover", "heard": plays > 0}]}]}


def test_publish_rules():
    assert rules.decide({}, cat(), 1e9) == "publish"
    assert rules.decide(cat(), cat(gen="2026-12-20"), 10) == "unchanged"          # generated/etag don't count
    assert rules.decide(cat(), cat(plays=1), 10) == "plays-later"                  # public serves plays live
    assert rules.decide(cat(), cat(plays=1), 25 * 3600) == "plays-refresh"
    assert rules.decide(cat(), cat(title="Prince (1979)"), 10) == "publish"


class Catalog:
    """getCatalog with an ETag (304 on If-None-Match) and covers."""
    def __init__(self, doc):
        self.doc, self.calls, self.down = doc, [], False

    def __call__(self, url, headers):
        if self.down:
            raise OSError("connection refused")
        self.calls.append((url, headers.get("If-None-Match")))
        if url.endswith("/catalog.json"):
            tag = f'"{self.doc["etag"]}"'
            if headers.get("If-None-Match") == tag:
                return 304, b"", {"ETag": tag}
            return 200, json.dumps(self.doc).encode(), {"ETag": tag}
        if "/covers/" in url:
            return 200, b"\xff\xd8jpeg", {}
        return 404, b"", {}


def make(tmp_path, targets, doc=None, page="none", purge=None, clock=lambda: 1000.0):
    cfg = vc.load_config({"urls": {"catalog": "http://catalog:8081"},
                          "publisher": {"enabled": True, "data": str(tmp_path / "state"), "page": page}})
    c = Catalog(doc or cat())
    return Publisher(cfg, targets, get=c, purge=purge, clock=clock, log=lambda m: None), c


def test_a_dir_target_gets_the_bundle_and_a_second_run_is_a_304(tmp_path):
    page = tmp_path / "page"
    page.mkdir()
    (page / "index.html").write_text("<h1>records</h1>")
    (page / ".git").mkdir()
    (page / ".git" / "config").write_text("never copied")
    site = tmp_path / "site"
    purged = []
    pub, c = make(tmp_path, [DirTarget(site)], page=str(page), purge=lambda: purged.append(1) or "purged 3 keys")
    what, text = pub.step()
    assert what == "publish" and "published 1 records" in text and purged == [1]
    assert json.loads((site / "catalog.json").read_text())["count"] == 1
    assert (site / "covers" / "abc.jpg").read_bytes() == b"\xff\xd8jpeg" and (site / "index.html").exists()
    assert not (site / ".git").exists()
    assert pub.step() == ("unchanged", "catalog unchanged") and c.calls[-1][1] == '"e0Prince"'   # asked with its tag
    assert purged == [1]
    assert pub.active()[0] == "green"


def test_where_records_sit_is_not_published_unless_asked(tmp_path):
    """shelf / shelf_pos (where each record sits in a home) went to the internet in catalog.json. By default
    they are published as null (the catalog contract requires the keys); a shelf move alone publishes nothing;
    `private_fields = []` publishes them, for a page of your own that shows shelves."""
    doc = cat()
    doc["albums"][0].update(shelf="Hall cabinet, top", shelf_pos=3)
    site = tmp_path / "site"
    pub, c = make(tmp_path, [DirTarget(site)], doc=doc)
    assert pub.step()[0] == "publish"
    out = json.loads((site / "catalog.json").read_text())["albums"][0]
    assert out["shelf"] is None and out["shelf_pos"] is None and "Hall cabinet" not in (site / "catalog.json").read_text()
    assert not [e for e in vc.errors("catalog", json.loads((site / "catalog.json").read_text())) if "shelf" in e]
    c.doc = {**doc, "etag": "moved", "albums": [{**doc["albums"][0], "shelf": "Bedroom", "shelf_pos": 9}]}
    assert pub.step()[0] == "unchanged"                                # a shelf move says nothing new
    assert vc.load_config({})["publisher"]["private_fields"] == ["shelf", "shelf_pos"]
    cfg = vc.load_config({"urls": {"catalog": "http://catalog:8081"},
                          "publisher": {"enabled": True, "data": str(tmp_path / "s2"), "page": "none",
                                        "private_fields": []}})
    site2 = tmp_path / "site2"
    Publisher(cfg, [DirTarget(site2)], get=Catalog(doc), log=lambda m: None).step()
    out = json.loads((site2 / "catalog.json").read_text())["albums"][0]
    assert out["shelf"] == "Hall cabinet, top" and out["shelf_pos"] == 3
    assert not vc.is_valid("config", {"publisher": {"private_fields": ["id"]}})   # only the location fields


def test_a_cover_replaced_under_the_same_name_is_rewritten(tmp_path):
    site = tmp_path / "site"
    pub, c = make(tmp_path, [DirTarget(site)])
    pub.step()
    real = c.__call__
    c.__class__ = type("C2", (Catalog,), {"__call__": lambda self, url, h: (200, b"new cover", {}) if "/covers/" in url else real(url, h)})
    c.doc = cat(title="Prince (1979)")
    what, text = pub.step()
    assert (site / "covers" / "abc.jpg").read_bytes() == b"new cover" and "1 cover(s) written" in text


def test_an_edited_page_is_published_without_a_catalog_change(tmp_path):
    page = tmp_path / "page"
    page.mkdir()
    (page / "app.js").write_text("v1")
    site = tmp_path / "site"
    pub, _ = make(tmp_path, [DirTarget(site)], page=str(page))
    pub.step()
    assert pub.step()[0] == "unchanged"
    (page / "app.js").write_text("v2")
    assert pub.step()[0] == "publish" and (site / "app.js").read_text() == "v2"


def test_only_play_data_waits_then_refreshes_daily(tmp_path):
    now = [1000.0]
    pub, c = make(tmp_path, [DirTarget(tmp_path / "site")], clock=lambda: now[0])
    pub.step()
    c.doc = cat(plays=3)
    assert pub.step()[0] == "plays-later"
    now[0] += 25 * 3600
    assert pub.step()[0] == "plays-refresh"
    assert json.loads((tmp_path / "site" / "catalog.json").read_text())["albums"][0]["plays"] == 3


def test_an_empty_catalog_is_refused_and_a_dry_run_writes_nothing(tmp_path):
    pub, c = make(tmp_path, [DirTarget(tmp_path / "site")], doc={**cat(), "albums": [], "count": 0})
    assert pub.step()[0] == "refused" and not (tmp_path / "site").exists()
    c.doc = cat()
    what, text = pub.step(dry=True)
    assert what == "publish" and "writes nothing" in text and "1 cover(s) to copy" in text and not (tmp_path / "site").exists()


def test_a_target_already_published_counts_as_published(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "catalog.json").write_text(json.dumps(cat()))
    (site / "covers").mkdir()
    (site / "covers" / "abc.jpg").write_bytes(b"x")
    pub, _ = make(tmp_path, [DirTarget(site)])
    assert pub.step()[0] == "unchanged"                     # first run after taking over from another publisher


def test_bad_cover_paths_are_never_written(tmp_path):
    pub, _ = make(tmp_path, [DirTarget(tmp_path / "site")], doc=cat(cover="../../etc/x.jpg"))
    pub.step()
    assert not (tmp_path / "etc").exists() and (tmp_path / "site" / "catalog.json").exists()


def test_the_catalog_down_is_yellow_then_red(tmp_path):
    now = [1000.0]
    pub, c = make(tmp_path, [DirTarget(tmp_path / "site")], clock=lambda: now[0])
    c.down = True
    assert pub.step()[0] == "unread" and pub.active()[0] == "yellow"
    now[0] += 601
    pub.step()
    assert pub.active()[0] == "red"


def test_the_component_says_what_its_buttons_do(tmp_path):
    pub, _ = make(tmp_path, [DirTarget(tmp_path / "site")])
    st = component(pub).status()
    vc.validate("api#/$defs/component_status", st)
    labels = {a["id"]: a["label"] for a in st["actions"]}
    assert set(labels) >= {"publish-now", "republish", "show-changes", "restart"}
    assert "writes nothing" in labels["show-changes"]


git = shutil.which("git")


@pytest.mark.skipif(not git, reason="no git")
def test_a_git_target_commits_pushes_and_mirrors(tmp_path):
    def run(*a, cwd=None):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
    for name in ("remote.git", "mirror.git"):
        run("init", "-q", "--bare", "-b", "main", str(tmp_path / name))
    wt = tmp_path / "wt"
    run("init", "-q", "-b", "main", str(wt))
    for k, v in (("user.name", "t"), ("user.email", "t@example.invalid")):
        run("config", k, v, cwd=wt)
    (wt / "README.md").write_text("records")
    run("add", ".", cwd=wt)
    run("commit", "-qm", "start", cwd=wt)
    run("remote", "add", "origin", str(tmp_path / "remote.git"), cwd=wt)
    run("remote", "add", "mirror", str(tmp_path / "mirror.git"), cwd=wt)
    run("push", "-q", "origin", "main", cwd=wt)
    t = GitTarget(wt, "docs", mirrors=["mirror", "nowhere"])
    pub, c = make(tmp_path, [t])
    what, text = pub.step()
    assert what == "publish"
    log = subprocess.run(["git", "--git-dir", str(tmp_path / "remote.git"), "log", "--oneline"], capture_output=True, text=True).stdout
    assert "Catalog: 1 records" in log
    mirror = subprocess.run(["git", "--git-dir", str(tmp_path / "mirror.git"), "log", "--oneline"], capture_output=True, text=True).stdout
    assert "Catalog: 1 records" in mirror and "nowhere" in (t.mirror_error or "")
    c.doc = cat(title="Prince (1979)")
    assert pub.step()[0] == "publish"
    assert t.finish("again") == "no changes"
