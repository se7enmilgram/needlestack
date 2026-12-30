"""The catalog service shares one CatalogStore between the HTTP threads and the feed follower: every store
operation must be safe to call from several threads at once (found when a second catalog ran beside the live one: a startup build raced the
follower and read half-written track lists)."""
import threading

from needlestack.catalog.build import build_catalog
from needlestack.catalog.store import CatalogStore


def rec(i):
    return {"id": f"local:{i}", "artist": f"Artist {i}", "title": f"Title {i}",
            "tracks": [{"n": f"A{k}", "title": f"Song {k}"} for k in range(1, 9)]}


def test_reads_and_writes_from_several_threads(tmp_path):
    store = CatalogStore(str(tmp_path / "c.sqlite3"))
    for i in range(40):
        store.add(rec(i))
    errors, stop = [], threading.Event()

    def guard(fn):
        def run():
            try:
                while not stop.is_set():
                    fn()
            except Exception as e:                       # pragma: no cover - the failure being tested for
                errors.append(repr(e))
                stop.set()
        return run

    n = iter(range(1000, 10**6))

    def writer():
        i = next(n)
        store.add(rec(i))
        store.update(f"local:{i}", tracks=[{"n": f"B{k}", "title": f"Other {k}"} for k in range(1, 7)], year="1999")
        store.kv_set("feed_seq", str(i))
        store.feed_put({"seq": i, "type": "play.started", "data": {"play_id": i}})

    def reader():
        doc = build_catalog(store, {}, "2026-12-11")      # validates strictly: a torn read fails here
        assert doc["count"] >= 40
        store.questions("open")
        store.kv_get("feed_seq", "0")

    threads = [threading.Thread(target=guard(f)) for f in (writer, writer, reader, reader, reader)]
    for t in threads:
        t.start()
    stop.wait(3)
    stop.set()
    for t in threads:
        t.join(10)
    assert errors == []
