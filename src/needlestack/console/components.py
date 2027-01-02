"""The console's Components page (decision 60): every component's heartbeat (measured here) and active state (what it
says), its details, and its actions. Only getComponentStatus / runComponentAction: the console adds nothing of its own
except its own card, which it answers in-process."""
from __future__ import annotations

from needlestack import component

from .pages import _act, e

COLOR = {"green": "#4c4", "yellow": "#db3", "red": "#e55", None: "#666"}
CSS = """<style>.comp .dot{display:inline-block;width:.75em;height:.75em;border-radius:50%;margin-right:.35em;vertical-align:-.05em}
.comp h3{margin:0 0 .3em;font-size:1.05em}.comp dl{display:grid;grid-template-columns:fit-content(42%) minmax(0,1fr);gap:.1em .8em;margin:.4em 0;font-size:.9em}
.comp dt{color:#999;overflow-wrap:break-word}.comp dd{margin:0;min-width:0;overflow-wrap:anywhere}.comp .line{margin:.15em 0}.comp form{display:inline}
.cgrid.comps{grid-template-columns:repeat(auto-fill,minmax(min(100%,21em),1fr));align-items:start}</style>"""


def _uptime(s):
    s = int(s)
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{m}m {s % 60}s"


def _dot(state):
    return f'<span class="dot" style="background:{COLOR.get(state, COLOR[None])}"></span>'


def card(name, url, p, csrf):
    st = p.get("status")
    beat = (f'{_dot("green")}<b>responding</b> <span class="muted">{p["ms"]} ms</span>' if p["heartbeat"]
            else f'{_dot("red")}<b>not responding</b> <span class="muted">{e(p.get("error"))}</span>')
    out = [f'<div class="card comp" id="c-{e(name)}"><h3>{e(name)}</h3>',
           f'<div class="line"><span class="muted">heartbeat</span> {beat}</div>']
    if st:
        a = st["active"]
        out.append(f'<div class="line"><span class="muted">active</span> {_dot(a["state"])}{e(a["reason"])}</div>')
        rows = "".join(f'<dt>{e(d["label"])}</dt><dd>{_dot(d["state"]) if d.get("state") else ""}{e(d["value"])}</dd>'
                       for d in st["details"])
        rows += f'<dt>version</dt><dd>{e(st["version"])}</dd><dt>up</dt><dd>{e(_uptime(st["uptime_s"]))}</dd>'
        out.append(f"<dl>{rows}</dl>")
        btns = []
        for act in st["actions"]:
            ask = f' onsubmit="return confirm({e(_js(act["confirm"]))})"' if act.get("confirm") else ""
            btns.append(f'<form method="post" action="{e(_act("components", name, act["id"]))}"{ask}>'
                        f'<input type="hidden" name="csrf" value="{e(csrf)}"><button>{e(act["label"])}</button></form>')
        out.append(f'<div class="row">{"".join(btns)}</div>')
    else:
        out.append(f'<div class="line muted">{e(url)}: nothing to show until it answers. A component that is down '
                   'can\'t restart itself: start it on its host.</div>')
    out.append("</div>")
    return "".join(out)


def _js(s):
    import json
    return json.dumps(s)


def live(targets, probes, csrf):
    order = sorted(probes, key=lambda n: (_rank(probes[n]), n))
    bad = sum(1 for p in probes.values() if _rank(p) < 2)
    head = (f'<p class="muted">{len(probes)} components · '
            + (f"{bad} need a look" if bad else "all responding, none red") + "</p>")
    return head + '<div class="cgrid comps">' + "".join(card(n, targets.get(n, ""), probes[n], csrf) for n in order) + "</div>"


def _rank(p):
    """Worst first: not responding, red, yellow, green."""
    if not p["heartbeat"]:
        return 0
    return {"red": 1, "yellow": 2}.get(p["status"]["active"]["state"], 3)


def page(targets, probes, csrf):
    return CSS + "<h2>Components</h2>" + f'<div id="live">{live(targets, probes, csrf)}</div>'


class Board:
    """Who to ask (component.configured: [console] components, or the [urls] written) and the console's own card."""

    def __init__(self, cfg, own=None, probe_all=component.probe_all):
        self.targets = component.configured(cfg)
        self.own = own or component.Component("console", lambda: ("green", "serving"))
        self._probe_all = probe_all

    def read(self):
        others = {n: u for n, u in self.targets.items() if n != "console"}
        out = self._probe_all(others)
        out["console"] = {"heartbeat": True, "ms": 0, "status": self.own.status(), "error": None}
        return out

    def probe(self, name):
        """One configured component's probe (heartbeat + status), or None when it isn't configured."""
        if name not in self.targets or name == "console":
            return None
        return self._probe_all({name: self.targets[name]}).get(name)

    def run(self, name, action, token):
        """-> (status, body)."""
        if name == "console":
            return self.own.act(action)
        if name not in self.targets:
            return 404, {"error": f"no component {name!r}"}
        return component.run(self.targets[name], action, component.action_token(name, token))
