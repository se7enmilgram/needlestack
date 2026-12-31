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
DEFAULT_PORTS = {"web-api": 8080, "catalog": 8081, "intake": 8085, "prints": 8087, "console": 8090, "public": 8094, "hls": 8097, "relay": 8098, "publisher": 8099}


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
