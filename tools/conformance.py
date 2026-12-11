"""Check a running install against the contracts: `python tools/conformance.py targets.toml [--config needlestack.toml]`.

targets.toml is site-specific (keep it in your overlay repo). Each [[check]] is one of:

  kind = "document"  url|path, schema = "catalog"|"now"|..., mode = "strict"|"tolerant",
                     allow_missing = ["v", "seq"]   # fields a not-yet-migrated producer may lack
  kind = "status"    url, method = "GET", body = {...}, expect = "2xx" | "not-2xx" | [200, 404],
                     content_type = "audio/", contains = "text"
  kind = "sse"       url, timeout_s = 10           # first data: line must be JSON
  kind = "rss"       url, ns = "<extension namespace>"  # recently-played feed contract

Read-only by design: use it for GETs, and for writes that must be REFUSED (expect = "not-2xx").
Exit status 0 = everything passed."""
from __future__ import annotations

import argparse
import json
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import needlestack.contracts as vc  # noqa: E402

UA = {"User-Agent": "needlestack-conformance/1"}


def fetch(url, method="GET", body=None, timeout=15, stream=False, accept=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={**UA, **({"Content-Type": "application/json"} if data else {}),
                                          **({"Accept": accept} if accept else {})})
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), (b"" if stream else e.read()), None
    if stream:
        return r.status, r.headers.get("Content-Type", ""), b"", r
    with r:
        return r.status, r.headers.get("Content-Type", ""), r.read(), None


def ok_status(code, expect):
    if expect == "2xx":
        return 200 <= code < 300
    if expect == "not-2xx":
        return not 200 <= code < 300
    return code in expect


def check(c):
    k = c["kind"]
    if k == "document":
        doc = json.loads(Path(c["path"]).read_text()) if "path" in c else json.loads(fetch(c["url"])[2])
        missing = [f for f in c.get("allow_missing", []) if f not in doc]
        shim = {**{"v": 1, "seq": 0}, **doc} if missing else doc
        errs = vc.errors(c["schema"], shim, c.get("mode", "strict"))
        errs = errs or vc.semantic_errors(c["schema"], shim)
        note = f" (producer still lacks {missing})" if missing else ""
        return (not errs), (f"valid {c['schema']}{note}" if not errs else "; ".join(errs[:5]))
    if k == "status":
        code, ctype, body, _ = fetch(c["url"], c.get("method", "GET"), c.get("body"))
        good = ok_status(code, c.get("expect", "2xx"))
        if good and "content_type" in c:
            good = ctype.startswith(c["content_type"])
        if good and "contains" in c:
            good = c["contains"].encode() in body
        return good, f"{c.get('method', 'GET')} -> {code} {ctype.split(';')[0]}"
    if k == "rss":
        from needlestack.contracts.rss import NS, rss_errors
        code, ctype, body, _ = fetch(c["url"])
        errs = rss_errors(body, c.get("ns", NS)) if code == 200 else [f"HTTP {code}"]
        note = " (legacy extension namespace)" if c.get("ns", NS) != NS else ""
        return (not errs), (f"valid RSS, {body.count(b'<item>')} items{note}" if not errs else "; ".join(errs[:5]))
    if k == "sse":
        code, ctype, _, r = fetch(c["url"], timeout=c.get("timeout_s", 10), stream=True, accept="text/event-stream")
        if r is None or not ctype.startswith("text/event-stream"):
            return False, f"{code} {ctype}"
        with r:
            for _ in range(200):
                line = r.readline().decode(errors="replace").strip()
                if line.startswith("data:"):
                    json.loads(line[5:])
                    return True, "text/event-stream, first data: is JSON"
        return False, "no data: line"
    raise ValueError(f"unknown kind {k}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("targets")
    ap.add_argument("--config")
    a = ap.parse_args()
    results = []
    if a.config:
        try:
            cfg = vc.load_config(a.config)
            results.append((True, "config", f"{a.config} loads; exposure={cfg['exposure']['kind']}, "
                                             f"recognizers={cfg['identifier']['recognizers']}"))
        except Exception as e:  # noqa: BLE001
            results.append((False, "config", str(e)))
    for c in tomllib.loads(Path(a.targets).read_text())["check"]:
        try:
            good, msg = check(c)
        except Exception as e:  # noqa: BLE001
            good, msg = False, f"{type(e).__name__}: {e}"
        results.append((good, c["name"], msg))
    w = max(len(n) for _, n, _ in results)
    for good, name, msg in results:
        print(f"{'PASS' if good else 'FAIL'}  {name:<{w}}  {msg}")
    bad = sum(not g for g, _, _ in results)
    print(f"\n{len(results) - bad}/{len(results)} passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
