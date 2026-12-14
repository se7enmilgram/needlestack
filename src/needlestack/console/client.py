"""Calls API operations by operationId only: the path, method and owning component come from openapi.json, and
answers are checked (tolerantly) against the contract. The console has no other way to reach a component."""
from __future__ import annotations

import needlestack.contracts as vc
from needlestack import cli


class Api:
    def __init__(self, urls, token, call=cli.call):
        self.urls, self.token, self._call = urls, token, call
        self.ops = {o["id"]: o for o in vc.operations()}

    def __call__(self, op_id, body=None, **params):
        """-> (status, body). Raises KeyError for an operation the contract doesn't have."""
        op = self.ops[op_id]
        path = op["path"]
        for k, v in params.items():
            path = path.replace("{" + k + "}", _quote(str(v)))
        assert "{" not in path, f"{op_id}: missing path parameter in {path}"
        if op["request"] and body is not None:
            vc.validate(op["request"], body)             # we're the producer of the request: strict
        base = self.urls[op["component"].replace("-", "_")]
        status, out = self._call(base, op["method"], path, body, self.token if op["security"] else None, timeout=20)
        if 200 <= status < 300 and op["response"] and out is not None:
            vc.validate(op["response"], out, mode="tolerant")
        return status, out


def _quote(s):
    import urllib.parse
    return urllib.parse.quote(s, safe="")
