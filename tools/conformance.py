"""Check a running install against the contracts: `python tools/conformance.py targets.toml [--config needlestack.toml]`.

targets.toml is site-specific (keep it in your overlay repo). Each [[check]] is one of:

  kind = "document"  url|path, schema = "catalog"|"now"|..., mode = "strict"|"tolerant"
  kind = "status"    url, method = "GET", body = {...}, expect = "2xx" | "not-2xx" | [200, 404],
                     content_type = "audio/", contains = "text"
  kind = "sse"       url, timeout_s = 20           # the stream's headers, then a ping (: comment) or an event
                                                   # whose data: is JSON (a quiet install only pings, every 15 s)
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
SSE_TIMEOUT_S = 20        # more than web-api's ping interval (webapi.server.PING_S, 15 s)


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
        errs = vc.errors(c["schema"], doc, c.get("mode", "strict"))
        errs = errs or vc.semantic_errors(c["schema"], doc)
        return (not errs), (f"valid {c['schema']}" if not errs else "; ".join(errs[:5]))
    if k == "status":
        # the body is read only when `contains` needs it: a stream (audio/*) never ends
        code, ctype, body, r = fetch(c["url"], c.get("method", "GET"), c.get("body"), stream="contains" not in c)
        if r is not None:
            r.close()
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
        return (not errs), (f"valid RSS, {body.count(b'<item>')} items" if not errs else "; ".join(errs[:5]))
    if k == "sse":
        t = c.get("timeout_s", SSE_TIMEOUT_S)
        code, ctype, _, r = fetch(c["url"], timeout=t, stream=True, accept="text/event-stream")
        if r is None or not ctype.startswith("text/event-stream"):
            return False, f"{code} {ctype}"
        seen = None
        with r:
            for _ in range(200):
                try:
                    raw = r.readline()
                except TimeoutError:
                    if seen:
                        return True, f"text/event-stream, alive ({seen!r}; no event or ping within {t:g} s)"
                    return False, f"text/event-stream, but nothing (not even a ping) within {t:g} s"
                if not raw:
                    return False, "text/event-stream, closed " + ("after " + repr(seen) if seen else "before sending anything")
                line = raw.decode(errors="replace").strip()
                seen = seen or line or None
                if line.startswith("data:"):
                    json.loads(line[5:])
                    return True, "text/event-stream, first data: is JSON"
                if line.startswith(":"):
                    return True, "text/event-stream, alive (a ping: no events waiting)"
        return False, "no data: or ping line"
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
            results.append((True, "config", f"{a.config} loads; public operations={len(cfg['exposure']['public_operations'])}, "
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
