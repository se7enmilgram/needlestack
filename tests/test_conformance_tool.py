"""tools/conformance.py against local fixture files (no network)."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "contracts" / "examples"


def run(tmp_path, checks, *extra):
    t = tmp_path / "targets.toml"
    t.write_text(checks)
    return subprocess.run([sys.executable, str(ROOT / "tools" / "conformance.py"), str(t), *extra],
                          capture_output=True, text=True)


def doc(name, schema, path, extra=""):
    return f'[[check]]\nname = "{name}"\nkind = "document"\nschema = "{schema}"\npath = "{path}"\n{extra}'


def test_passes_on_valid_documents_and_config(tmp_path):
    r = run(tmp_path, doc("catalog", "catalog", EX / "catalog" / "small.json") + doc("now", "now", EX / "now" / "party.json"),
            "--config", str(ROOT / "needlestack.example.toml"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3/3 passed" in r.stdout


def test_now_without_v_and_seq_fails(tmp_path):
    r = run(tmp_path, doc("now", "now", EX / "now" / "invalid" / "without-v-seq.json"))
    assert r.returncode == 1 and "FAIL" in r.stdout


def test_fails_on_invalid_document(tmp_path):
    r = run(tmp_path, doc("c", "catalog", EX / "catalog" / "invalid" / "bad-kind.json"))
    assert r.returncode == 1 and "FAIL" in r.stdout


def test_fails_on_bad_config(tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text('[exposure]\npublic_operations = ["labelPlay"]\n')
    r = run(tmp_path, doc("now", "now", EX / "now" / "idle.json"), "--config", str(bad))
    assert r.returncode == 1 and "FAIL  config" in r.stdout


def test_status_check_on_an_endless_stream_returns(tmp_path):
    """content_type = "audio/" on a stream that never ends: the check reads the headers only (it hung before)."""
    import http.server
    import threading

    class Endless(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.end_headers()
            try:
                while True:
                    self.wfile.write(b"\xff\xfb" * 512)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Endless)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/live.mp3"
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "conformance.py"), str(_targets(tmp_path, url))],
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
    finally:
        srv.shutdown()


def _targets(tmp_path, url):
    t = tmp_path / "targets.toml"
    t.write_text(f'[[check]]\nname = "stream"\nkind = "status"\nurl = "{url}"\ncontent_type = "audio/"\n')
    return t


def test_an_sse_stream_that_only_pings_passes(tmp_path):
    """A quiet install: no events in the backlog, so the first line web-api sends is a ping comment."""
    import http.server
    import threading

    class Quiet(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                threading.Event().wait(5)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/events/stream"
        r = run(tmp_path, f'[[check]]\nname = "sse"\nkind = "sse"\nurl = "{url}"\n')
        assert r.returncode == 0 and "alive" in r.stdout, r.stdout + r.stderr
    finally:
        srv.shutdown()


def test_the_sse_default_timeout_outlasts_web_apis_ping():
    sys.path.insert(0, str(ROOT / "tools"))
    import conformance
    from needlestack.webapi.server import PING_S
    assert conformance.SSE_TIMEOUT_S > PING_S
