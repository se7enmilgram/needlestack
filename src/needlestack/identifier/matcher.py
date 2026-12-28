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

Pure: no clock, no I/O. Every step says why, so a console can show the reasoning.
"""
from __future__ import annotations

from collections import Counter

from .records import FLIP_SECS, fits, owns, preferences, side_of, which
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

    @classmethod
    def from_config(cls, catalog, identifier_cfg=None, **side):
        c = {**DEFAULTS, **(identifier_cfg or {})}
        return cls(catalog, recognizers=c["recognizers"], settled_fit=c["settled_fit"],
                   keep_misfits=c["keep_misfits"], keep_album_votes=c["keep_album_votes"], **side)

    @property
    def fit(self):
        return len(self.pos) if self.record else 0

    def state(self, why):
        rec = self.record
        return {"record_id": str(rec["id"]) if rec else None, "side": side_of(rec, self.pos),
                "settled": bool(rec) and self.fit >= self.settled_fit, "why": why}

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

        prev = self.record
        if prev and not owns(self.catalog, artist, title):
            return self._stray(prev, artist, title)

        if not self.titles or key(self.titles[-1]) != key(title):
            self.titles.append(title)
            self.starts.append(at)
        rec, pos = which(self.catalog, artist, self.titles, prefer, self.not_this, at=self.starts[0], announced=self.announced)
        if rec is None and len(self.titles) > 1:            # skipped ahead, or another record: restart the side
            self.titles, self.starts = [title], [at]
            rec, pos = which(self.catalog, artist, self.titles, prefer, self.not_this, at=at, announced=self.announced)
        self.record, self.pos = rec, pos
        if rec:
            self.misfits = 0 if prev is None or str(prev["id"]) != str(rec["id"]) else self.misfits
            how = f"{len(pos)} song{'s' * (len(pos) != 1)} in order on {rec['title']}"
            return self.state(how if not prev or str(prev["id"]) == str(rec["id"])
                              else f"record changed from {prev['title']}: {how}")
        n = len(fits(self.catalog, artist, self.titles, self.not_this))
        return self.state(f"on {n} of your records: undecided" if n > 1 else "on none of your records")

    def _stray(self, prev, artist, title):
        """A song on none of your records while prev is playing: keep a settled record through one, else drop it."""
        self.misfits += 1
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
        self.not_this.add(str(prev["id"]))
        self.titles, self.record, self.pos, self.misfits, self.starts = [title], None, [], 0, [None]
        return self.state(f"dropped {prev['title']} ({why})")
