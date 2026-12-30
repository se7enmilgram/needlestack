"""The fingerprint store (`prints`, decision 65; docs/prints.md): plays and their prints, lookups, labelling,
judging, retention. Keeps fingerprints.db's schema as it was born (schema history, docs/prints.md).

- index: hashing raw Olaf prints, the speed grid, voting.
- store: the library (tables from the schema's history: sides, takes, fingerprints, ...).
- service: the operations; server: HTTP.
"""
