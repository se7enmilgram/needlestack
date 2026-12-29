"""The site bundle, served by the public component (decision 77), ready for a caching proxy in front.

Every file answers with:
  Cache-Control: public, max-age=<browser_ttl_s>        browsers re-check soon
  Surrogate-Control: max-age=<surrogate_ttl_s>, stale-while-revalidate=<swr_s>, stale-if-error=<sie_s>
                                                        a CDN keeps it until purged, refreshes it in the background
                                                        once stale, and serves the last good copy while the origin
                                                        is down (Fastly honours and strips the header)
  Surrogate-Key: site <producer> [rec-<id>] <file key>  what a purge can name
  ETag                                                   so re-checks are 304s

Keys, from coarse to exact (decision 78):
  site             everything
  <producer>       who changes it: ``shell`` (the page's code: html, js, css, fonts, svg, icons), ``catalog`` (what a
                   catalog publish writes: json, rss, xml, txt), ``covers`` (anything under covers/), ``asset``
  rec-<stem>       a cover's record: covers are named ``covers/<stem>.<ext>`` with stem = sha1(record_id)[:12] (the
                   catalog's naming), so a record's new cover purges by record, under the same file name
  f-<16 hex>       one file: SHA-256 of its path (paths may hold characters a key can't)

Served directly the headers cost nothing (the Surrogate ones are ignored). Behind a CDN, purges are triggered by
whoever writes the bundle (decision 79): after writing, it runs the component's ``purge`` action, and ``check()``
compares the bundle with the last check (size + mtime) and asks the purger to drop just the changed files' keys; past
``MAX_KEYS`` changes at once it purges ``site``. One check also runs at start (changes made while this was down).
``scan_s`` > 0 adds a periodic check as well, for writers that can't trigger one. Its manifest survives restarts (``<data>/purge-manifest.json``; the bundle
itself is only read), so a change made while this was down is still purged. The live API is never cached: it
answers ``Cache-Control: no-store``.

Purgers: ``none``; ``fastly`` (``service_id``; token NEEDLESTACK_PURGE_TOKEN, an API token limited to purging that
one service): POST https://api.fastly.com/service/<id>/purge with ``Surrogate-Key: k1 k2 ...`` and, unless ``soft``
is off, ``Fastly-Soft-Purge: 1``: purged copies are marked stale, not dropped, so the next request is answered at once
(stale-while-revalidate) while the edge fetches the new one, and a down origin still has something to serve."""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import time
import urllib.request
from pathlib import Path

MAX_KEYS = 256
SHELL = {".html", ".htm", ".js", ".mjs", ".css", ".svg", ".woff", ".woff2", ".ico", ".webmanifest"}
CATALOG = {".json", ".rss", ".xml", ".txt"}
COVER = re.compile(r"^covers/([0-9a-f]{12})\.[A-Za-z0-9]{1,5}$")


def file_key(rel):
    return "f-" + hashlib.sha256(rel.encode()).hexdigest()[:16]


def producer(rel):
    if rel.startswith("covers/"):
        return "covers"
    ext = os.path.splitext(rel)[1].lower()
    return "shell" if ext in SHELL else "catalog" if ext in CATALOG else "asset"


def record_key(stem):
    """The key of a record's cover: rec-<sha1(record_id)[:12]>."""
    return f"rec-{stem}"


def keys_for(rel):
    m = COVER.match(rel)
    return ["site", producer(rel)] + ([record_key(m.group(1))] if m else []) + [file_key(rel)]


def surrogate_control(ttl_s, swr_s, sie_s):
    return ", ".join([f"max-age={ttl_s}"] + ([f"stale-while-revalidate={swr_s}"] if swr_s else [])
                     + ([f"stale-if-error={sie_s}"] if sie_s else []))


class FastlyPurger:
    name = "fastly"

    def __init__(self, service_id, token, soft=True, opener=urllib.request.urlopen):
        self.url = f"https://api.fastly.com/service/{service_id}/purge"
        self.token, self.soft, self.opener = token, soft, opener

    def purge(self, keys):
        req = urllib.request.Request(self.url, method="POST", data=b"",
                                     headers={"Fastly-Key": self.token, "Surrogate-Key": " ".join(keys),
                                              "Accept": "application/json",
                                              **({"Fastly-Soft-Purge": "1"} if self.soft else {})})
        with self.opener(req, timeout=15) as r:
            if r.status >= 300:
                raise RuntimeError(f"purge answered {r.status}")


def purger_from(cfg, env):
    if cfg["kind"] == "fastly":
        token = env.get("NEEDLESTACK_PURGE_TOKEN", "")
        if not cfg["service_id"] or not token:
            raise SystemExit("public: [public.purge] kind = fastly needs service_id and NEEDLESTACK_PURGE_TOKEN")
        return FastlyPurger(cfg["service_id"], token, soft=cfg["soft"])
    return None


class Site:
    def __init__(self, root, data, browser_ttl_s=60, surrogate_ttl_s=86400, purger=None, scan_s=0, log=print,
                 swr_s=60, sie_s=604800):
        self.root = os.path.realpath(root)
        self.swr_s, self.sie_s = swr_s, sie_s
        self.manifest = Path(data, "purge-manifest.json")
        self.browser_ttl_s, self.surrogate_ttl_s = browser_ttl_s, surrogate_ttl_s
        self.purger, self.scan_s, self.log = purger, scan_s, log
        self.purge_error, self.purged = None, 0

    # ---------- serving ----------
    def resolve(self, path):
        """URL path -> (relative path, absolute path) inside the bundle, or None."""
        rel = path.lstrip("/")
        if rel == "" or rel.endswith("/"):
            rel += "index.html"
        full = os.path.realpath(os.path.join(self.root, rel))
        if not full.startswith(self.root + os.sep) or not os.path.isfile(full):
            return None
        rel = os.path.relpath(full, self.root).replace(os.sep, "/")
        if any(part.startswith(".") for part in rel.split("/")):
            return None
        return rel, full

    def answer(self, h, path):
        hit = self.resolve(path)
        if not hit:
            return h._err(404, "not found")
        rel, full = hit
        st = os.stat(full)
        etag = '"%x-%x"' % (st.st_size, int(st.st_mtime_ns // 1000))
        common = (("Cache-Control", f"public, max-age={self.browser_ttl_s}"),
                  ("Surrogate-Control", surrogate_control(self.surrogate_ttl_s, self.swr_s, self.sie_s)),
                  ("Surrogate-Key", " ".join(keys_for(rel))), ("ETag", etag))
        if h.headers.get("If-None-Match") == etag:
            h.send_response(304)
            for k, v in common:
                h.send_header(k, v)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        ctype = mimetypes.guess_type(rel)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            body = f.read()
        h._send(200, body, ctype, common)

    # ---------- purging ----------
    def scan(self):
        out = {}
        for d, dirs, files in os.walk(self.root):
            dirs[:] = [x for x in dirs if not x.startswith(".")]
            for name in files:
                if name.startswith("."):
                    continue
                full = os.path.join(d, name)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                out[os.path.relpath(full, self.root).replace(os.sep, "/")] = [st.st_size, st.st_mtime_ns]
        return out

    def _manifest(self):
        try:
            return json.loads(self.manifest.read_text())
        except (OSError, ValueError):
            return None

    def check(self):
        """One scan: purge what changed since the last one. -> the keys purged (or that would be)."""
        cur, old = self.scan(), self._manifest()
        if old is None:                                  # first run: nothing to compare with
            self._save(cur)
            return []
        changed = sorted(r for r in set(cur) | set(old) if cur.get(r) != old.get(r))
        if not changed:
            return []
        keys = ["site"] if len(changed) > MAX_KEYS else [file_key(r) for r in changed]
        if self.purger:
            try:
                for i in range(0, len(keys), MAX_KEYS):
                    self.purger.purge(keys[i:i + MAX_KEYS])
                self.purge_error = None
                self.purged += len(keys)
            except Exception as e:
                self.purge_error = f"{type(e).__name__}: {e}"
                self.log(f"public: purge failed ({self.purge_error}); retrying next scan")
                return []                                # manifest unchanged: the next scan tries again
        self._save(cur)
        if self.purger:
            self.log(f"public: purged {len(keys)} key(s) for {len(changed)} changed file(s)")
        return keys

    def _save(self, cur):
        tmp = self.manifest.with_suffix(".tmp")
        try:
            self.manifest.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(cur))
            os.replace(tmp, self.manifest)
        except OSError as e:
            self.log(f"public: can't keep the purge manifest ({e})")

    def purge_now(self):
        """The ``purge`` action: one check now. -> a message for whoever asked."""
        if not self.purger:
            from needlestack.component import Refused
            raise Refused("no purger configured ([public.purge] kind = none)")
        keys = self.check()
        if self.purge_error:
            from needlestack.component import Refused
            raise Refused(f"purge failed: {self.purge_error}; it is retried on the next trigger")
        return f"purged {len(keys)} key(s)" if keys else "nothing changed since the last purge"

    def watch(self):
        """At start: one check. Then, only with scan_s > 0, a check every scan_s seconds."""
        while True:
            try:
                self.check()
            except Exception as e:
                self.log(f"public: site scan: {type(e).__name__}: {e}")
            if not self.scan_s:
                return
            time.sleep(self.scan_s)
