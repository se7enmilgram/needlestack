"""The take index is versioned: the prints store says when its takes changed, serves it as an ETag (304 when
unchanged), and the keeper's gate asks with the version it has instead of fetching and hashing the whole index."""
import json
import threading
import urllib.error
import urllib.request

import needlestack.contracts as vc
from needlestack.archive import keeper
from needlestack.prints import server
from needlestack.prints.service import PrintsService


def start(tmp_path):
    svc = PrintsService(vc.load_config({"prints": {"data": str(tmp_path / "prints")}}), catalog_fetch=lambda: {"albums": []})
    srv = server.serve(svc, "127.0.0.1:0", token="t")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return svc, srv, f"http://127.0.0.1:{srv.server_address[1]}/archive-index"


def get(url, tag=None):
    req = urllib.request.Request(url, headers={"If-None-Match": tag} if tag else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers.get("ETag"), json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("ETag"), None


def test_version_follows_the_takes_not_the_clock(tmp_path):
    svc, srv, _ = start(tmp_path)
    try:
        a = svc.store.archive_index()
        vc.validate("archive_index", a)
        assert a["version"] == svc.store.archive_index()["version"]
        svc.store.clock = lambda: a["generated"] + 999
        b = svc.store.archive_index()
        assert b["generated"] != a["generated"] and b["version"] == a["version"]
    finally:
        srv.shutdown()


def test_unchanged_index_is_a_304(tmp_path):
    svc, srv, url = start(tmp_path)
    try:
        code, tag, doc = get(url)
        assert code == 200 and tag == f'"{doc["version"]}"'
        assert get(url, tag)[0] == 304
        assert get(url, '"something-else"')[0] == 200
    finally:
        srv.shutdown()


def test_gate_asks_with_the_version_it_has(tmp_path, monkeypatch):
    svc, srv, url = start(tmp_path)
    seen = []
    real = urllib.request.urlopen

    def spy(req, timeout=None):
        seen.append(req.headers.get("If-none-match"))
        return real(req, timeout=timeout)
    monkeypatch.setattr(urllib.request, "urlopen", spy)
    try:
        st = tmp_path / "gate.json"
        assert keeper.gate(tmp_path, url, st, now=1000) == (True, "first run")
        assert keeper.gate(tmp_path, url, st, now=1300)[0] is False           # 304: nothing new
        version = svc.store.archive_index()["version"]
        assert seen == [None, f'"{version}"']
        assert json.loads(st.read_text())["sig"]["index"] == version
    finally:
        srv.shutdown()


def test_an_unversioned_provider_is_hashed(tmp_path, monkeypatch):
    class R:
        def __init__(self, doc):
            self.raw = json.dumps(doc).encode()

        def read(self, *a):
            return self.raw

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    doc = {"v": 1, "generated": 1.0, "takes": {"1": {"status": "pending"}}}
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: R(doc))
    a = keeper.index_version("http://prints/archive-index")
    doc["generated"] = 2.0
    assert keeper.index_version("http://prints/archive-index", a) == a
    doc["takes"]["2"] = {"status": "rejected"}
    assert keeper.index_version("http://prints/archive-index", a) != a
