"""Calls API operations by operationId only: the path, method and owning component come from openapi.json, and
answers are checked (tolerantly) against the contract. The console has no other way to reach a component."""
from __future__ import annotations

import needlestack.contracts as vc
from needlestack import cli


class Api:
    def __init__(self, urls, token, call=cli.call):
        self.urls, self.token, self._call = urls, token, call
        self.ops = {o["id"]: o for o in vc.operations()}

    def __call__(self, op_id, body=None, query=None, **params):
        """-> (status, body). Raises KeyError for an operation the contract doesn't have. query = {name: value}."""
        op = self.ops[op_id]
        path = op["path"]
        for k, v in params.items():
            path = path.replace("{" + k + "}", _quote(str(v)))
        assert "{" not in path, f"{op_id}: missing path parameter in {path}"
        if query:
            import urllib.parse
            path += "?" + urllib.parse.urlencode(query)
        if op["request"] and body is not None:
            vc.validate(op["request"], body)             # we're the producer of the request: strict
        base = self.urls[op["component"].replace("-", "_")]
        status, out = self._call(base, op["method"], path, body, self.token if op["security"] else None, timeout=20)
        if 200 <= status < 300 and op["response"] and out is not None:
            vc.validate(op["response"], out, mode="tolerant")
        return status, out


    def send_raw(self, op_id, data, ctype, query=None, **params):
        """An upload (a photo): the body as it is, not JSON. -> (status, JSON answer)."""
        import json
        import urllib.error
        import urllib.parse
        import urllib.request
        op = self.ops[op_id]
        path = op["path"]
        for k, v in params.items():
            path = path.replace("{" + k + "}", _quote(str(v)))
        if query:
            path += "?" + urllib.parse.urlencode(query)
        base = self.urls[op["component"].replace("-", "_")]
        req = urllib.request.Request(base.rstrip("/") + path, data=data, method=op["method"],
                                     headers={"Content-Type": ctype, **({"Authorization": f"Bearer {self.token}"} if op["security"] else {})})
        try:
            r = self._open(req)
        except urllib.error.HTTPError as e:
            r = e
        with r:
            raw = r.read()
            try:
                return r.status, json.loads(raw or b"null")
            except ValueError:
                return r.status, {"error": raw[:200].decode(errors="replace")}

    def open(self, op_id, headers=None, **params):
        """A non-JSON GET (a download): -> an open response with .status/.headers/.read(); the caller closes it.
        headers: extra request headers (a player's Range)."""
        import urllib.error
        import urllib.request
        op = self.ops[op_id]
        assert op["method"] == "GET" and op["response"] is None, f"{op_id} is not a download"
        path = op["path"]
        for k, v in params.items():
            path = path.replace("{" + k + "}", _quote(str(v)))
        base = self.urls[op["component"].replace("-", "_")]
        req = urllib.request.Request(base.rstrip("/") + path,
                                     headers={**(headers or {}), **({"Authorization": f"Bearer {self.token}"} if op["security"] else {})})
        try:
            return self._open(req)
        except urllib.error.HTTPError as e:
            return e

    @staticmethod
    def _open(req):
        import urllib.request
        return urllib.request.urlopen(req, timeout=60)


def _quote(s):
    import urllib.parse
    return urllib.parse.quote(s, safe="")
