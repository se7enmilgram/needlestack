"""Decision 104: the archive component runs the keeper and the library export itself."""
import needlestack.contracts as vc
from needlestack.archive import keeper, server
from needlestack.archive.keeper import Keeper
from needlestack.archive.keeping import Keeping
from test_archive import DAY, drop, manifest

NOW = 1_800_000_000.0


def cfg(root, **a):
    (root / "masters").mkdir(parents=True, exist_ok=True)      # an archive (keeper.missing): the root really is there
    return vc.load_config({"archive": {"root": str(root), **a}, "urls": {"catalog": "http://cat:8081/"}})


class Fake:
    def __init__(self, gate=(False, "nothing new"), fail=None):
        self.calls, self.gate_says, self.fail = [], gate, fail

    def keep(self, root, index, catalog, grace_days, log=None):
        self.calls.append(("keep", index, catalog, grace_days))
        if self.fail == "keep":
            raise OSError("share down")
        return {"attributed": 2, "pruned": 1}

    def export(self, root, catalog, out, on_change, log=None, **kw):
        self.calls.append(("export", catalog, out, on_change))
        if self.fail == "export":
            raise ValueError("bad catalog")
        return {"written": 3, "removed": 0, "covers": 1}

    def settle(self, root, index, state):
        self.calls.append(("settle",))

    def gate(self, root, index, state, every, now):
        self.calls.append(("gate", str(state.name), every))
        return self.gate_says


def keeping(root, fake, **a):
    return Keeping(cfg(root, **a), keep=fake.keep, export=fake.export, gate=fake.gate, settle=fake.settle, clock=lambda: NOW, log=lambda s: None)


def test_runs_when_the_gate_says_then_exports(tmp_path):
    f = Fake(gate=(True, "changed"))
    k = keeping(tmp_path, f, library=str(tmp_path / "lib"), on_change="rescan", index="http://p/archive-index")
    assert k.once() is True
    assert f.calls == [("gate", ".keeper-gate.json", 3600), ("keep", "http://p/archive-index", "http://cat:8081/catalog.json", 30),
                       ("export", "http://cat:8081/catalog.json", str(tmp_path / "lib"), "rescan"), ("settle",)]
    assert k.last["keep"]["ok"] and k.last["keep"]["why"] == "changed" and k.last["export"]["report"]["written"] == 3


def test_nothing_new_no_run_and_no_export_without_a_library(tmp_path):
    f = Fake()
    k = keeping(tmp_path, f)
    assert k.once() is False and [c[0] for c in f.calls] == ["gate"]
    assert k.once("asked for") is True                    # a wake runs whatever the gate says
    assert [c[0] for c in f.calls] == ["gate", "gate", "keep", "settle"] and k.last["export"] is None


def test_a_change_by_hand_wakes_it(tmp_path):
    f = Fake()
    k = keeping(tmp_path, f, keep_at_least_min=90)
    assert k.soon("take 7 changed by hand") and k.wake.is_set()
    k.soon("another")                                     # a burst is one run, for the first reason
    assert k._take_why() == "take 7 changed by hand" and not k.wake.is_set() and k._take_why() is None
    assert f.calls == [] and keeping(tmp_path, f, keep_every_min=0).soon("x") is False


def test_a_failed_run_is_yellow_and_the_next_tick_retries(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    f = Fake(gate=(True, "changed"), fail="keep")
    svc = server.ArchiveService(cfg(root, library=str(tmp_path / "lib")), clock=lambda: NOW)
    svc.keeping = keeping(root, f, library=str(tmp_path / "lib"))
    svc.keeping.once()
    assert svc.keeping.last["keep"]["ok"] is False and "share down" in svc.keeping.last["keep"]["error"]
    st = server.component(svc, every_s=0).status()
    assert st["active"]["state"] == "yellow" and "last keeper run failed" in st["active"]["reason"]
    f.fail = None
    svc.keeping.once()
    st = server.component(svc, every_s=0).status()
    assert st["active"]["state"] == "green"
    rows = {d["label"]: d["value"] for d in st["details"]}
    assert "2 filed, 1 pruned" in rows["last keep"] and "3 written" in rows["last export"]


def test_keep_now_action(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    svc = server.ArchiveService(cfg(root), clock=lambda: NOW)
    assert "keep-now" not in [a["id"] for a in server.component(svc).status().get("actions", [])]
    svc.keeping = keeping(root, Fake())
    c = server.component(svc)
    assert "keep-now" in [a["id"] for a in c.status()["actions"]]
    code, body = c.act("keep-now")
    assert code == 200 and "Started now" in body["message"] and svc.keeping.wake.is_set()
    svc.keeping = keeping(root, Fake(), keep_every_min=0)
    st = server.component(svc, every_s=0).status()
    assert "keep-now" not in [a["id"] for a in st.get("actions", [])]
    assert "not run here" in {d["label"]: d["value"] for d in st["details"]}["keeper"]


def test_pin_wakes_the_keeper(tmp_path):
    root = tmp_path / "archive"
    for take in ("1", "2"):
        drop(root, manifest(take, NOW - 5 * DAY + int(take) * 3600))
    Keeper(root, validate=lambda m: vc.validate("archive", m)).run(now=NOW)
    svc = server.ArchiveService(cfg(root), clock=lambda: NOW)
    svc.keeping = keeping(root, Fake())
    code, _ = svc.pinTake("1")
    assert code == 200 and svc.keeping._take_why() == "take 1 changed by hand"


def test_real_keep_and_gate_on_an_archive(tmp_path):
    """keeper.keep is what the CLI runs: a real run through the component's path, the gate then quiet."""
    root = tmp_path / "archive"
    drop(root, manifest("1", NOW - DAY))
    k = Keeping(cfg(root), clock=lambda: NOW, log=lambda s: None)
    k.catalog = None                                      # no catalog: no lengths, still files nothing unattributed
    k.keep = lambda root, index, catalog, grace_days, log=None: keeper.keep(root, index, None, grace_days, log=log)
    assert k.once() is True and k.last["keep"]["ok"], k.last
    assert (root / ".keeper-gate.json").exists()
    assert k.once() is False                              # nothing new since: its own filing isn't news
    drop(root, manifest("2", NOW - DAY))
    assert k.once() is True                               # a new take is


def test_settle_leaves_an_index_change_for_the_next_run(tmp_path):
    root = tmp_path / "archive"
    drop(root, manifest("1", NOW - DAY))
    idx = tmp_path / "index.json"
    idx.write_text('{"takes": {}}')
    state = root / ".keeper-gate.json"
    assert keeper.gate(root, str(idx), state, now=NOW)[0]
    idx.write_text('{"takes": {"1": {}}}  ')              # the identifier learned something during the run
    assert keeper.settle(root, str(idx), state) is False
    assert keeper.gate(root, str(idx), state, now=NOW)[0]


def test_the_loop_ticks_at_start_then_on_a_wake(tmp_path):
    import threading
    f = Fake(gate=(True, "first run"))
    k = keeping(tmp_path, f, keep_every_min=60)
    t = threading.Thread(target=k.loop, kwargs={"sleep": lambda s: None}, daemon=True)
    t.start()
    for _ in range(200):
        if ("settle",) in f.calls:
            break
        threading.Event().wait(0.01)
    assert [c[0] for c in f.calls][:3] == ["gate", "keep", "settle"]          # at start, not an hour later
    f.gate_says = (False, "nothing new")
    k.soon("asked for")
    for _ in range(200):
        if f.calls.count(("settle",)) == 2:
            break
        threading.Event().wait(0.01)
    assert f.calls.count(("settle",)) == 2 and k.last["keep"]["why"] == "asked for"


def test_an_export_that_could_not_write_some_files_is_yellow(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    f = Fake(gate=(True, "changed"))
    f.export = lambda *a, **k: {"written": 2, "failed": 1, "failures": ["War/Galaxy/02 - B.flac"], "removed": 0}
    svc = server.ArchiveService(cfg(root, library=str(tmp_path / "lib")), clock=lambda: NOW)
    svc.keeping = keeping(root, f, library=str(tmp_path / "lib"))
    svc.keeping.once()
    st = server.component(svc, every_s=0).status()
    assert st["active"]["state"] == "yellow" and "couldn't write 1 file(s) (e.g. War/Galaxy/02 - B.flac)" in \
        st["active"]["reason"]
    assert "2 written, 1 failed" in {d["label"]: d["value"] for d in st["details"]}["last export"]


def test_an_unmounted_archive_is_a_failed_keep_with_nothing_written(tmp_path):
    f = Fake(gate=(True, "changed"))
    k = keeping(tmp_path, f, library=str(tmp_path / "lib"))
    (tmp_path / "masters").rmdir()                           # the share went away: a bare mountpoint
    assert k.once("asked for") is False and f.calls == []    # not even the gate (it writes its state there)
    assert list(tmp_path.iterdir()) == []
    rows, colour, problem = k.details()
    assert colour == "yellow" and "masters" in problem and not k.last["keep"]["ok"]


def test_held_removals_turn_the_archive_yellow_with_the_reason(tmp_path):
    f = Fake(gate=(True, "changed"))
    f.export = lambda *a, **kw: {"written": 0, "removed": 0, "covers": 0, "failed": 0, "held": 40,
                                 "held_why": "40 of 50 file(s) would go, more than this run may remove (10)"}
    k = Keeping(cfg(tmp_path, library=str(tmp_path / "lib")), keep=f.keep, export=f.export, gate=f.gate,
                settle=f.settle, clock=lambda: NOW, log=lambda s: None)
    k.once()
    rows, colour, problem = k.details()
    assert colour == "yellow" and "held back 40 removal(s)" in problem and "40 of 50" in problem
    assert any(r[0] == "last export" and "removals held" in r[1] and r[2] == "yellow" for r in rows)


def test_the_export_gets_the_configured_cap(tmp_path):
    seen = {}
    f = Fake(gate=(True, "changed"))

    def export(*a, **kw):
        seen.update(kw)
        return {"written": 0}
    k = Keeping(cfg(tmp_path, library=str(tmp_path / "lib"), library_max_removals_pct=35), keep=f.keep, export=export,
                gate=f.gate, settle=f.settle, clock=lambda: NOW, log=lambda s: None)
    k.once()
    assert seen["max_removals_pct"] == 35
