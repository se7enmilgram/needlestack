"""publisher: the catalog published as a site (docs/publisher.md).

    python -m needlestack.publisher --config needlestack.toml [--listen 0.0.0.0:8099]

It asks the catalog component for catalog.json every ``every_s`` with the version it has (a 304 costs nothing),
decides what a change needs (``rules.decide``: nothing, wait (only play data changed: the page reads plays live), or
publish), and writes the bundle (catalog.json, the covers it names, and the page: ``page``, else the shipped one in
page/, docs/page.md) to each target:
a directory (``dir``: the served model, public's ``site_dir``) or a git work tree it commits and pushes (``git``:
Pages on any host). After a publish it can run another component's ``purge`` action (decision 79)."""
