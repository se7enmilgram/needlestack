"""A side's record as songs arrive (docs/identifier.md, "Keeping a record through a side").

Sources are configuration: `local` (your own plays' prints, always on) plus whichever `[identifier] recognizers`
are enabled; a song from any other source is ignored. With no recognizers (the default) every attribution comes from
a play you labelled: a song is named only when its audio matched a labelled play of a record you own, so nothing is
attributed to a record you don't own and an unlabelled record stays unknown. Two owned records that share a
recording are the same audio: one song can't tell them apart; songs in order, the announced record or a quick flip
can, and so can where on the side the first song started (decision 75).

A record is *provisional* until `settled_fit` songs of the side fit it in order. A song on none of your records
drops a provisional record; a settled one survives `keep_misfits - 1` of them (a sample or a misidentification:
Otis Redding's "The Happy Song" mid Dead Serious, 2026-12-06) unless a recognizer keeps naming another album
(`keep_album_votes` times). A dropped record isn't taken again on that side (2026-12-23: the Violent Femmes debut,
first song matched to the Add It Up compilation, was kept as Add It Up for the whole side).

A step can also say where the play splits (decision 89), besides a change of record: `split` = {"rule", "at"} -
`late_start`: the record just settled, and its side must have begun `at` seconds in (its first song heard there is
later than the side allows: something else played before); `left_record`: a settled record stopped explaining the
songs (dropped, or the side started over undecided) from `at`, the first song not on it. at is None when the song's
start wasn't given; the live loop then cuts at that song.

Pure: no clock, no I/O. Every step says why, so a console can show the reasoning.
"""
from __future__ import annotations

import copy
from collections import Counter

from .records import FLIP_SECS, fits, late_by, owns, preferences, side_of, which
from .titles import key

DEFAULTS = {"recognizers": [], "settled_fit": 2, "keep_misfits": 2, "keep_album_votes": 2}


class SideMatcher:
    def __init__(self, catalog, *, recognizers=(), settled_fit=2, keep_misfits=2, keep_album_votes=2,
                 announced=None, previous_side=None, flip_secs=FLIP_SECS):
        self.catalog = list(catalog)
        self.by_id = {str(r["id"]): r for r in self.catalog}
        self.sources = {"local", *recognizers}
        self.settled_fit, self.keep_misfits, self.keep_album_votes = settled_fit, keep_misfits, keep_album_votes
        self.prefer = preferences(announced, previous_side, flip_secs)
        self.announced = announced
        self.titles, self.record, self.pos, self.starts = [], None, [], []
        self.misfits, self.albums, self.not_this = 0, Counter(), set()
        self.misfit_at = self.misfit_title = None   # the first song since the last fitting one that isn't on the record
        self.late_checked = set()                   # records whose side start was checked (rule 1, once a side)

    @classmethod
    def from_config(cls, catalog, identifier_cfg=None, **side):
        c = {**DEFAULTS, **(identifier_cfg or {})}
        return cls(catalog, recognizers=c["recognizers"], settled_fit=c["settled_fit"],
                   keep_misfits=c["keep_misfits"], keep_album_votes=c["keep_album_votes"], **side)

    def probe(self):
        """A copy to try a song on without changing this one: every list and set its own (2026-12-29: a copy that
        shared `starts` gave the real matcher a None start for each tried song; the catalog is shared, it's read-only)."""
        p = copy.copy(self)
        p.titles, p.pos, p.starts = list(self.titles), list(self.pos), list(self.starts)
        p.albums, p.not_this, p.late_checked = Counter(self.albums), set(self.not_this), set(self.late_checked)
        return p

    @property
    def fit(self):
        return len(self.pos) if self.record else 0

    def state(self, why, split=None):
        rec = self.record
        out = {"record_id": str(rec["id"]) if rec else None, "side": side_of(rec, self.pos),
               "settled": bool(rec) and self.fit >= self.settled_fit, "why": why}
        if split:
            out["split"] = split
        return out

    def _left(self, prev, prev_side, at, title, why):
        """Rule 2: a settled record stopped explaining the songs from `at` (the song `title`)."""
        return {"rule": "left_record", "at": at, "title": title, "record_id": str(prev["id"]), "side": prev_side,
                "why": why}

    def heard(self, source, title, artist="", album=None, record_id=None, at=None):
        """One song identified. local: record_id = the labelled play its prints matched. A recognizer: album =
        the album it credits (its own words, not ours). at = where the song started, seconds into the play (breaks
        a tie between records sharing it). Returns state() after the song."""
        if source not in self.sources:
            return self.state(f"{source} is not an enabled source: ignored")
        prefer = self.prefer
        if source == "local":
            take = self.by_id.get(str(record_id)) if record_id else None
            if take is None:
                return self.state("prints of a play with no record in the catalog: nothing to attribute")
            artist = artist or take.get("artist") or ""
            if str(take["id"]) not in self.not_this:
                prefer = prefer + (str(take["id"]),)        # the labelled play breaks a tie, after announce/flip
        elif album:
            self.albums[key(album)] += 1

        prev, prev_fit, prev_side = self.record, self.fit, side_of(self.record, self.pos)
        if prev and not owns(self.catalog, artist, title):
            return self._stray(prev, artist, title, at)

        if not self.titles or key(self.titles[-1]) != key(title):
            self.titles.append(title)
            self.starts.append(at)
        rec, pos = which(self.catalog, artist, self.titles, prefer, self.not_this, at=self.starts[0], announced=self.announced)
        if rec is None and len(self.titles) > 1:            # skipped ahead, or another record: restart the side
            self.titles, self.starts = [title], [at]
            rec, pos = which(self.catalog, artist, self.titles, prefer, self.not_this, at=at, announced=self.announced)
        self.record, self.pos = rec, pos
        settled_before = prev is not None and prev_fit >= self.settled_fit
        if rec:
            same = prev is not None and str(prev["id"]) == str(rec["id"])
            self.misfits = self.misfits if same else 0
            self.misfit_at = self.misfit_title = None
            how = f"{len(pos)} song{'s' * (len(pos) != 1)} in order on {rec['title']}"
            split = None
            if (prev is None or same) and self.fit >= self.settled_fit and str(rec["id"]) not in self.late_checked:
                self.late_checked.add(str(rec["id"]))
                late = late_by(rec, pos[0], self.starts[0])
                if late:
                    split = {"rule": "late_start", "at": round(late, 1), "title": None,
                             "why": f"{self.titles[0]} is heard {late / 60:.0f} min later than side "
                                    f"{side_of(rec, pos)} of {rec['title']} allows"}
                    how += f"; its side began {late / 60:.0f} min in"
            return self.state(how if not prev or same else f"record changed from {prev['title']}: {how}", split)
        n = len(fits(self.catalog, artist, self.titles, self.not_this))
        why = f"on {n} of your records: undecided" if n > 1 else "on none of your records"
        split = self._left(prev, prev_side, at, title, f"{title} doesn't follow {prev['title']} side {prev_side}") \
            if settled_before else None
        return self.state(why, split)

    def _stray(self, prev, artist, title, at=None):
        """A song on none of your records while prev is playing: keep a settled record through one, else drop it."""
        self.misfits += 1
        if self.misfit_at is None and self.misfit_title is None:
            self.misfit_at, self.misfit_title = at, title
        mine = key(prev["title"])
        other = next((a for a, n in self.albums.most_common() if n >= self.keep_album_votes and a != mine), None)
        if self.fit < self.settled_fit:
            why = f"only {self.fit} song fit it"
        elif self.misfits >= self.keep_misfits:
            why = f"{self.misfits} songs aren't on it"
        elif other:
            why = f"the recognizer keeps naming [{other}]"
        else:
            return self.state(f"{artist} - {title} is on none of your records: keeping {prev['title']}")
        settled, side = self.fit >= self.settled_fit, side_of(prev, self.pos)
        split = self._left(prev, side, self.misfit_at, self.misfit_title, f"dropped {prev['title']} ({why})") \
            if settled else None
        self.not_this.add(str(prev["id"]))
        self.titles, self.record, self.pos, self.misfits, self.starts = [title], None, [], 0, [at]
        self.misfit_at = self.misfit_title = None
        return self.state(f"dropped {prev['title']} ({why})", split)
