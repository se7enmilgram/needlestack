"""Listener places from DB-IP's free Lite databases, downloaded and kept current by public itself (decision 91).

``[public] geoip_download = true``: the "IP to City Lite" (places) and "IP to ASN Lite" (networks, the private listen
log only) databases (CC BY 4.0: credit DB-IP where places are shown) are kept in ``<data>/geo/``. Each is checked
every CHECK_S: a new month's file is fetched once it's published (the previous month's is kept until then, and if a
download fails). A new file is checked before it replaces the old one and is used at once, no restart. Explicit
``geoip_db`` / ``asn_db`` paths win over the downloads.
"""
from __future__ import annotations

import gzip
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

URL = "https://download.db-ip.com/free/dbip-{db}-lite-{month}.mmdb.gz"
DBS = {"city": "places", "asn": "networks"}
CHECK_S = 6 * 3600           # how often to look for a new month (a month's file appears in its first days)
STALE_DAYS = 45              # older than this: status says so (yellow)
MARKER = b"\xab\xcd\xefMaxMind.com"   # every MaxMind-format database ends with its metadata after this


def months(now):
    """(this month, last month) as YYYY-MM, UTC."""
    d = datetime.fromtimestamp(now, timezone.utc)
    prev = (d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12)
    return f"{d.year:04d}-{d.month:02d}", f"{prev[0]:04d}-{prev[1]:02d}"


def looks_like_mmdb(path):
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        n = f.tell()
        f.seek(max(0, n - 128 * 1024))
        return n > 1024 and MARKER in f.read()


class GeoDownloads:
    def __init__(self, data_dir, opener=urllib.request.urlopen, clock=time.time, on_new=None, log=print):
        self.dir = Path(data_dir) / "geo"
        self.opener, self.clock, self.on_new, self.log = opener, clock, on_new, log
        self.state_file = self.dir / "geo-state.json"
        self.lock = threading.Lock()
        self.busy = False
        try:
            self.state = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            self.state = {}

    def path(self, db):
        return self.dir / f"dbip-{db}-lite.mmdb"

    def have(self, db):
        return self.path(db).exists()

    def _save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1))
        os.replace(tmp, self.state_file)

    def due(self, db, now):
        st = self.state.get(db) or {}
        this, _ = months(now)
        if self.have(db) and st.get("month") == this:
            return False
        return now - (st.get("checked") or 0) >= CHECK_S

    def _download(self, db, month):
        """Fetch + unpack + check one month's file into place. -> bytes, or raises (404: not published yet)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        gz, new = self.dir / f".{db}.mmdb.gz.part", self.dir / f".{db}.mmdb.part"
        try:
            req = urllib.request.Request(URL.format(db=db, month=month), headers={"User-Agent": "needlestack-public"})
            with self.opener(req, timeout=300) as r, open(gz, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            with gzip.open(gz, "rb") as src, open(new, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            if not looks_like_mmdb(new):
                raise ValueError("not a MaxMind-format database")
            os.replace(new, self.path(db))
            return self.path(db).stat().st_size
        finally:
            for p in (gz, new):
                p.unlink(missing_ok=True)

    def refresh_one(self, db, force=False):
        now = self.clock()
        if not force and not self.due(db, now):
            return None
        this, last = months(now)
        st = dict(self.state.get(db) or {}, checked=now)
        for month in (this, last):
            if month == last and self.have(db) and st.get("month") == last:
                st["error"] = None                     # this month's isn't out yet; last month's is what we have
                break
            try:
                n = self._download(db, month)
            except urllib.error.HTTPError as e:
                if e.code == 404 and month == this:
                    continue                           # not published yet: last month's
                st["error"] = f"{month}: HTTP {e.code}"
                break
            except Exception as e:
                st["error"] = f"{month}: {type(e).__name__}: {e}"[:200]
                break
            st.update(month=month, at=now, bytes=n, error=None)
            self.log(f"public: {DBS[db]} database {month} ({n / 1e6:.0f} MB)")
            if self.on_new:
                self.on_new(db, str(self.path(db)))
            break
        else:
            st["error"] = f"{this} and {last}: not published"
        if st.get("error"):
            self.log(f"public: {DBS[db]} database: {st['error']} (keeping {st.get('month') or 'none'})")
        with self.lock:
            self.state[db] = st
            self._save()
        return st

    def refresh(self, force=False):
        self.busy = True
        try:
            return {db: self.refresh_one(db, force) for db in DBS}
        finally:
            self.busy = False

    def run(self):
        while True:
            try:
                self.refresh()
            except Exception as e:                      # never let the loop die
                self.log(f"public: GeoIP refresh: {e}")
            time.sleep(600)                             # due() decides; this only wakes it up

    def check(self):
        """(state, reason) for the component status: green with both current, yellow when one is missing or old."""
        now, parts, worst = self.clock(), [], "green"
        for db, what in DBS.items():
            st = self.state.get(db) or {}
            if not self.have(db):
                worst = "yellow"
                parts.append(f"no {what} database" + (f" ({st['error']})" if st.get("error") else " yet"))
                continue
            age = (now - st["at"]) / 86400 if st.get("at") else None
            if age is not None and age > STALE_DAYS:
                worst = "yellow"
                parts.append(f"{what} {st.get('month')} is {age:.0f} days old" + (f" ({st['error']})" if st.get("error") else ""))
            else:
                parts.append(f"{what} {st.get('month') or 'present'}")
        return worst, ", ".join(parts)

    def action(self):
        from needlestack.component import Action, Refused

        def run():
            if self.busy:
                raise Refused("a download is already running")
            threading.Thread(target=self.refresh, kwargs={"force": True}, daemon=True).start()
            return "Downloading DB-IP's current databases now; status shows the result within a few minutes."
        return Action("geoip", "Download the places databases again now", run=run)
