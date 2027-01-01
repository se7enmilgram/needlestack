"""The reference page the publisher ships (docs/page.md): it reads only what the contracts define, only from this
site and the public component, and the publisher publishes it when [publisher] page is empty."""
import json
import re
from pathlib import Path

import needlestack.contracts as vc
from needlestack.publisher.service import SHIPPED_PAGE, Publisher, page_dir, page_files
from needlestack.publisher.targets import DirTarget

ROOT = Path(__file__).resolve().parents[1]
JS = (SHIPPED_PAGE / "app.js").read_text()
HTML = (SHIPPED_PAGE / "index.html").read_text()
CSS = (SHIPPED_PAGE / "style.css").read_text()


def _props(node):
    return set(node["properties"])


def _fields():
    """The page's variable names -> the contract fields each may use (app.js keeps to these names)."""
    cat, now, ev, plays = (vc.schema(k) for k in ("catalog", "now", "event", "plays"))
    public_now = _props(now) - {"play_id", "prep"}                  # api.schema public_now: /now less these
    on_deck = next(o for o in now["properties"]["on_deck"]["oneOf"] if o.get("type") == "object")
    return {
        "cat": _props(cat), "album": _props(cat["$defs"]["album"]), "track": _props(cat["$defs"]["track"]),
        "now": public_now, "playing": _props(ev["$defs"]["track"]), "place": _props(ev["$defs"]["place"]),
        "req": _props(ev["$defs"]["request"]), "onDeck": _props(on_deck),
        "plays": _props(plays), "rec": set(plays["properties"]["records"]["additionalProperties"]["properties"]),
    }


def test_the_page_uses_only_fields_the_contracts_define():
    fields = _fields()
    used = {}
    for var, field in re.findall(r"(?<![\w.$/\"])(" + "|".join(fields) + r")\.([A-Za-z_]\w*)", JS):
        if field in ("map", "filter", "includes", "length", "forEach"):     # array methods on a list field's value
            continue
        used.setdefault(var, set()).add(field)
    assert used.keys() >= {"album", "track", "now", "playing", "rec"}      # the check sees the real code
    bad = {v: sorted(f - fields[v]) for v, f in used.items() if f - fields[v]}
    assert not bad, f"fields not in the schemas: {bad}"


def test_the_page_reads_only_public_operations_and_the_published_files():
    ops = json.loads((ROOT / "contracts/api/openapi.json").read_text())["paths"]
    public = {(m.upper(), p) for p, v in ops.items() for m, o in v.items()
              if isinstance(o, dict) and o.get("x-component") == "public"}
    live = set(re.findall(r'live\("([^"?]+)"\)', JS))
    assert live == {"api/now", "api/events", "api/plays.json", "api/presence", "live.mp3", "recent.rss"}
    for path in live:
        method = "POST" if path == "api/presence" else "GET"
        assert (method, "/" + path) in public, path
    assert 'getJSON("catalog.json")' in JS                           # the rest is this site's own bundle


def test_the_page_needs_nothing_from_another_site():
    for name, text in (("index.html", HTML), ("app.js", JS), ("style.css", CSS)):
        assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", text), name
        assert "@import" not in text and "url(" not in text and "fetch(\"http" not in text, name
    assert re.search(r'<meta name="needlestack-live" content="">', HTML)        # empty = this site
    assert {p.name for p in SHIPPED_PAGE.iterdir()} == {"index.html", "app.js", "style.css"}


def test_the_page_is_accessible_basics():
    assert '<html lang="en">' in HTML and 'name="viewport"' in HTML
    assert 'aria-live="polite"' in HTML and "<main" in HTML and "<label>Search" in HTML
    assert 'alt: ""' in JS                                            # covers are decorative next to the title


def test_the_shipped_page_is_in_the_package_and_the_image():
    assert SHIPPED_PAGE.is_relative_to(ROOT / "src/needlestack")
    assert '"publisher/page/*"' in (ROOT / "pyproject.toml").read_text()
    assert "COPY src ./src" in (ROOT / "Dockerfile").read_text()
    assert page_dir("") == SHIPPED_PAGE and page_dir("none") is None and page_dir("/x/page") == Path("/x/page")


def _cat():
    return {"version": 1, "generated": "2026-12-19", "etag": "e1", "count": 1, "albums": [
        {"id": "rg:x", "kind": "LP", "artist": "A", "title": "T", "plays": 0, "last_played": None, "cover": None,
         "tracks": [{"n": "A1", "title": "S", "heard": False}]}]}


def _pub(tmp_path, page):
    cfg = vc.load_config({"urls": {"catalog": "http://catalog:8081"},
                          "publisher": {"enabled": True, "data": str(tmp_path / "state"), "page": page}})
    doc = _cat()

    def get(url, headers):
        return 200, json.dumps(doc).encode(), {"ETag": '"e1"'}
    return Publisher(cfg, [DirTarget(tmp_path / "site")], get=get, log=lambda m: None)


def test_the_publisher_publishes_the_shipped_page_by_default(tmp_path):
    assert vc.load_config({})["publisher"]["page"] == ""
    _pub(tmp_path, "").step()
    site = tmp_path / "site"
    for name in ("index.html", "app.js", "style.css", "catalog.json"):
        assert (site / name).is_file(), name
    assert (site / "app.js").read_bytes() == (SHIPPED_PAGE / "app.js").read_bytes()
    assert {rel for rel, _ in page_files("")} == {"index.html", "app.js", "style.css"}


def test_page_none_leaves_the_targets_page_alone(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("mine")
    _pub(tmp_path, "none").step()
    assert (site / "index.html").read_text() == "mine" and (site / "catalog.json").is_file()
    assert not (site / "app.js").exists()
