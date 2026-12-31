"""compose.yml: the public deployment. Every service runs a real component module, publishes the port its config
URL implies, mounts config read-only, and takes secrets from the env file (never inline)."""
import importlib.util
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
ROOT = Path(__file__).resolve().parents[1]
DOC = yaml.safe_load((ROOT / "compose.yml").read_text())
SERVICES = DOC["services"]
from needlestack import setup as S

# Decision 101: a component is described once, in its setup manifest. Compose services must run what it says.
MANIFESTS = {c["name"]: c for c in S.manifests() if c.get("run")}
DEFAULT_PORTS = {n: c["run"]["port"] for n, c in MANIFESTS.items()}
# Runnable components with no service in compose.yml, and why. Adding one here is a decision, not a default.
NOT_IN_COMPOSE = {
    "capture": "the audio input: runs on the turntable machine (setup role turntable)",
    "identifier": "listens on the turntable machine (setup role turntable)",
    "panel": "a serial screen by the turntable (setup role turntable)",
    "archive": "not ported to compose yet (a site runs it from its own compose or setup)",
    "sessions": "not ported to compose yet",
    "outputs": "not ported to compose yet",
    "ha": "not ported to compose yet",
    "mqtt": "not ported to compose yet",
}


def test_every_service_is_in_a_profile():
    assert SERVICES and all(s.get("profiles") for s in SERVICES.values())


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_service_runs_a_real_component(name):
    cmd = SERVICES[name]["command"]
    assert cmd[:2] == ["python", "-m"] and importlib.util.find_spec(cmd[2]) is not None
    listen = cmd[cmd.index("--listen") + 1]
    port = int(listen.rsplit(":", 1)[1])
    assert port == DEFAULT_PORTS[name]
    assert any(re.fullmatch(rf"(\$\{{NEEDLESTACK_[A-Z_]+_BIND:-\}})?\$\{{NEEDLESTACK_[A-Z_]+_PORT:-{port}\}}:{port}", p)
               for p in SERVICES[name]["ports"])


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_config_read_only_and_no_inline_secrets(name):
    s = SERVICES[name]
    assert any(v.endswith(":/config/needlestack.toml:ro") for v in s["volumes"])
    assert s["environment"] == {"NEEDLESTACK_CONFIG": "/config/needlestack.toml"}
    assert s["env_file"][0]["path"].endswith("secrets.env}")


def test_default_ports_match_the_config_defaults():
    import needlestack.contracts as vc
    urls = vc.load_config({})["urls"]
    for name, port in DEFAULT_PORTS.items():
        if name.replace("-", "_") in urls:                   # the console is nobody's dependency: no URL
            assert urls[name.replace("-", "_")].endswith(f":{port}")


def test_the_console_never_sees_the_components_data_and_has_its_own_profile():
    c = SERVICES["console"]
    data = [v for v in c["volumes"] if ":/data" in v]
    assert c["profiles"] == ["console"] and len(data) == 1                    # only its own planner directory
    assert data[0].split(":")[-1].split()[0] == "/data/console" and "NEEDLESTACK_DATA" not in data[0]



@pytest.mark.parametrize("name", sorted(SERVICES))
def test_service_matches_its_setup_manifest(name):
    """The same command as the systemd unit setup writes: module, --listen port and arguments ({data} = /data)."""
    run = MANIFESTS[name]["run"]
    cmd = SERVICES[name]["command"]
    assert cmd[2] == run["module"]
    rest = cmd[3:]
    if run.get("listen_arg", True):
        assert rest[:2] == ["--listen", f"0.0.0.0:{run['port']}"]
        rest = rest[2:]
    assert rest == [a.replace("{data}", "/data").replace("{port}", str(run["port"])) for a in run.get("args", [])]


def test_every_runnable_component_is_in_compose_or_says_why_not():
    assert set(MANIFESTS) == set(SERVICES) | set(NOT_IN_COMPOSE)
    assert not set(SERVICES) & set(NOT_IN_COMPOSE)
