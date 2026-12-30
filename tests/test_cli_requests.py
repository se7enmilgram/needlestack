"""The CLI's request commands and announce: one contract operation each (they were stubs until the RC cleanup)."""
import io

import needlestack.contracts as vc
from needlestack import cli


def _run(monkeypatch, argv, answer=(200, {})):
    sent = []

    def call(base, method, path, body=None, token=None, timeout=900):
        sent.append((method, path, body))
        return answer
    monkeypatch.setattr(cli, "call", call)
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", "t")
    out = io.StringIO()
    return cli.main(argv, out=out), sent, out.getvalue()


def _op(method, path):
    import re
    for op in vc.operations():
        if op["method"] == method and re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", op["path"]), path):
            return op
    raise AssertionError(f"no operation for {method} {path}")


def test_party_request_fill_drop_are_their_operations(monkeypatch):
    cases = [(["party", "open"], ("POST", "/party", {"mode": "open"}), "setParty"),
             (["party", "--prep", "on"], ("POST", "/party", {"prep": True}), "setParty"),
             (["request", "rg:x"], ("POST", "/party/requests", {"record_id": "rg:x"}), "hostRequest"),
             (["fill", "r 1", "archive"], ("POST", "/requests/r%201/fill", {"how": "archive"}), "fillRequest"),
             (["drop", "r1"], ("DELETE", "/requests/r1", None), "dropRequest")]
    for argv, want, op_id in cases:
        code, sent, _ = _run(monkeypatch, argv)
        assert code == 0 and sent == [want], argv
        op = _op(want[0], want[1])
        assert op["id"] == op_id
        if op["request"]:
            assert not vc.errors(op["request"], want[2]), argv
    assert _run(monkeypatch, ["party"])[0] == 2                        # nothing to set
    code, _, text = _run(monkeypatch, ["drop", "r9"], (404, {"error": "no request r9"}))
    assert code == 1 and "no request r9" in text


def test_announce_by_id_link_or_name(monkeypatch):
    op = _op("POST", "/announce")
    for argv, body in ((["announce", "local:4", "--side", "a"], {"record_id": "local:4", "side": "A"}),
                       (["announce", "https://www.discogs.com/release/1"], {"ref": "https://www.discogs.com/release/1"}),
                       (["announce", "--artist", "Clark Hayes", "--title", "Follow Me to Paradise"],
                        {"artist": "Clark Hayes", "title": "Follow Me to Paradise"})):
        code, sent, _ = _run(monkeypatch, argv)
        assert code == 0 and sent == [("POST", "/announce", body)] and not vc.errors(op["request"], body), argv
    assert _run(monkeypatch, ["announce"])[0] == 2
    assert _run(monkeypatch, ["announce", "--artist", "X"])[0] == 2


def test_no_command_says_it_isnt_built():
    import contextlib
    help_text = io.StringIO()
    with contextlib.redirect_stdout(help_text), contextlib.suppress(SystemExit):
        cli.parser().parse_args(["--help"])
    assert "not built yet" not in help_text.getvalue() and "calibrate" not in help_text.getvalue()
