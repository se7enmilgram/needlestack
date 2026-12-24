"""The identifier (docs/identifier.md). Built so far: the decision core that needs no audio.

- titles: does a heard title answer to a catalog track (exact key / near spelling / no).
- records: which owned record (and side) the songs heard so far fit.
- matcher: a side's record as songs arrive from several sources, settled or provisional, with the reason.
- segment: 0.5 s levels -> plays, track starts, side over.
- quality: a closed play judged against published lengths.
- cases: the decision-case entry points tests/contract/test_identifier_cases.py runs.
"""
