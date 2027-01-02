"""compose.yml: the public deployment. Every service runs a real component module, publishes the port its config
URL implies, mounts config read-only, and takes secrets from the env file (never inline)."""
import urllib.parse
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
    "recorder": "records the audio input: on the turntable machine (setup role turntable)",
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
    assert any(re.fullmatch(rf"\$\{{NEEDLESTACK_[A-Z_]+_BIND:-127\.0\.0\.1:\}}\$\{{NEEDLESTACK_[A-Z_]+_PORT:-{port}\}}:{port}", p)
               for p in SERVICES[name]["ports"])


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_every_published_port_defaults_to_loopback(name):
    """Opening a port is a choice (NEEDLESTACK_<NAME>_BIND=<address>:), never the default."""
    env = name.upper().replace("-", "_")
    for p in SERVICES[name]["ports"]:
        m = re.fullmatch(r"\$\{(NEEDLESTACK_[A-Z_]+)_BIND:-127\.0\.0\.1:\}\$\{(NEEDLESTACK_[A-Z_]+)_PORT:-(\d+)\}:(\d+)", p)
        assert m and m.group(3) == m.group(4), p
        assert m.group(1) == m.group(2) and m.group(1).startswith(f"NEEDLESTACK_{env}"), p


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_config_read_only_and_no_inline_secrets(name):
    s = SERVICES[name]
    assert any(v.endswith(":/config/needlestack.toml:ro") for v in s["volumes"])
    assert s["environment"] == {"NEEDLESTACK_CONFIG": "/config/needlestack.toml",
                                **({"NEEDLESTACK_TRUST_GATEWAY": "${NEEDLESTACK_PUBLIC_TRUST_GATEWAY:-1}"}
                                   if name == "public" else {})}
    assert [f["path"] for f in s["env_file"]] == (["${NEEDLESTACK_PUBLIC_SECRETS:-./public.env}"] if name == "public"
                                                   else ["${NEEDLESTACK_SECRETS:-./secrets.env}"])
    assert all(f["required"] is False for f in s["env_file"])


def _target(volume):
    """'${NEEDLESTACK_DATA:-./data}/public:/data/public:ro' -> '/data/public'."""
    return re.sub(r"\$\{[^}]*\}", "X", volume).split(":")[1]


def test_public_sees_only_its_own_data_and_secrets():
    """The internet-facing component: its own env file (not the install's secrets), its data read-write, the site
    and the HLS segments read-only, nothing else of /data."""
    vols = {_target(v): v for v in SERVICES["public"]["volumes"]}
    assert set(vols) == {"/config/needlestack.toml", "/data/public", "/data/site", "/hls"}
    assert vols["/data/public"].endswith("/public:/data/public")
    assert vols["/data/site"].endswith(":ro") and vols["/hls"].endswith(":ro")
    import needlestack.contracts as vc
    assert vc.load_config({})["public"]["data"] == "/data/public"


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_service_runs_unprivileged(name):
    s = SERVICES[name]
    assert s["user"] == "${NEEDLESTACK_UID:-1000}"
    assert s["build"]["args"] == {"NEEDLESTACK_UID": "${NEEDLESTACK_UID:-1000}"}
    assert s["read_only"] is True and s["tmpfs"] == ["/tmp"]
    assert s["cap_drop"] == ["ALL"] and s["security_opt"] == ["no-new-privileges:true"]
    assert s["restart"] == "unless-stopped"
    # every write goes to a mount: /data (or part of it), /hls, or the tmpfs
    assert all(_target(v).startswith(("/data", "/hls", "/config/")) for v in s["volumes"])


def test_the_hls_volume_is_writable_by_the_services_user():
    assert "uid=${NEEDLESTACK_UID:-1000}" in DOC["volumes"]["hls"]["driver_opts"]["o"]


def test_the_image_runs_as_a_fixed_non_root_uid_in_every_stage():
    text = (ROOT / "Dockerfile").read_text()
    stages = re.split(r"(?m)^FROM ", text)[1:]
    assert len(stages) == 4
    for st in stages:
        users = re.findall(r"(?m)^USER (\S+)", st)
        assert not users or users[-1] == "${NEEDLESTACK_UID}", st.splitlines()[0]   # root only for apt, then back
    assert "useradd -u ${NEEDLESTACK_UID}" in stages[0] and re.search(r"(?m)^ARG NEEDLESTACK_UID=1000$", stages[0])
    assert "PUBLISHER_UID" not in text


def _status_url(name):
    run = MANIFESTS[name]["run"]
    if name == "console":                                   # no /component/status of its own
        return f"http://127.0.0.1:{run['port']}/health"
    return f"http://127.0.0.1:{run.get('url_port', run['port'])}/component/status"


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_healthcheck_asks_the_component_itself(name):
    test = SERVICES[name]["healthcheck"]["test"]
    assert test[:3] == ["CMD", "python", "-c"]                # no curl in the image
    assert f"urlopen('{_status_url(name)}'" in test[3]
    compile(test[3], "healthcheck", "exec")


def test_depends_on_waits_for_a_healthy_dependency():
    deps = {n: s.get("depends_on", {}) for n, s in SERVICES.items()}
    assert deps["catalog"] == {"web-api": {"condition": "service_healthy"}}
    assert deps["public"] == {"web-api": {"condition": "service_healthy"}}
    assert deps["publisher"] == {"catalog": {"condition": "service_healthy", "required": False}}   # another profile
    for n, d in deps.items():
        for dep, how in d.items():
            assert dep in SERVICES and how["condition"] == "service_healthy"
            if not set(SERVICES[dep]["profiles"]) <= set(SERVICES[n]["profiles"]):
                assert how.get("required") is False, (n, dep)


def test_default_ports_match_the_config_defaults():
    import needlestack.contracts as vc
    urls = vc.load_config({})["urls"]
    for name, port in DEFAULT_PORTS.items():
        if name.replace("-", "_") in urls:                   # the console is nobody's dependency: no URL
            status = MANIFESTS[name]["run"].get("url_port", port)    # public: its status port (/component/*)
            assert urllib.parse.urlsplit(urls[name.replace("-", "_")]).port == status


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


def test_the_header_makes_every_folder_a_service_writes_to():
    """A bind mount Docker makes itself is root's: the image's user couldn't write there (the console's plan.json)."""
    text = (ROOT / "compose.yml").read_text()
    made = set(re.search(r"^#   mkdir -p (.+?)\s+#", text, re.M).group(1).split())
    owned = set(re.search(r"^#   sudo chown -R 1000 (.+?)\s+#", text, re.M).group(1).split())
    writable = set()
    for svc in SERVICES.values():
        for v in svc.get("volumes", []):
            m = re.match(r"\$\{[A-Z_]+:-\./([^}]+)\}([^:]*):[^:]+$", v)       # a relative default, not :ro
            if m and "." not in m.group(1):
                writable.add(m.group(1) + m.group(2))
    assert writable and all(any(m == w or m.startswith(w + "/") for m in made) for w in writable), writable - made
    assert all(any(w == o or w.startswith(o + "/") for o in owned) for w in writable)
