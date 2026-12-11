"""needlestack.testkit - synthetic data for tests. No recordings, no real fingerprints.

* ``synth``        - render synthetic record sides (songs, gaps, surface noise, quiet intros,
                     run-out groove, skids, speed error) with ground truth.
* ``fingerprint``  - the Fingerprinter interface every engine adapter implements, the
                     mechanism-agnostic property contract, and ``ToyFingerprinter`` (reference).
* ``scenario``     - scaffold event streams (an evening's listening) for feed/consumer tests.
"""
