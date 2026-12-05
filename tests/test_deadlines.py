"""One slow or rate-limited provider can never cost the run its time, or cost
another model its point. Loopback servers only: nothing leaves the machine."""
import http.server
import json
import socketserver
import threading
import time

import pytest

from modeldrift import providers as P
from modeldrift import run as R

GOOD = json.dumps({"choices": [{"message": {"content": "23"}, "finish_reason": "stop"}]}).encode()


class _Srv(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def _serve(handler):
    srv = _Srv(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/v1"


class _RateLimited(http.server.BaseHTTPRequestHandler):
    hits = 0

    def do_POST(self):
        type(self).hits += 1
        self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
        b = b'{"error":"rate limited"}'
        self.send_response(429)
        self.send_header("Retry-After", "30")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


class _SlowDrip(http.server.BaseHTTPRequestHandler):
    """A 200 that sends one byte every 0.2 s: never idle long enough for a
    per-read socket timeout to fire."""
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(GOOD)))
        self.end_headers()
        try:
            for b in GOOD:
                self.wfile.write(bytes([b]))
                self.wfile.flush()
                time.sleep(0.2)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *a):
        pass


@pytest.fixture
def servers():
    made = []

    def start(h):
        srv, url = _serve(h)
        made.append(srv)
        return url
    yield start
    for s in made:
        s.shutdown()
        s.server_close()


def _model(url, mid="stub:x"):
    return P.Model(id=mid, label=mid, provider="openai-compatible", model="m",
                   key_env="STUB_KEY", base_url=url, temperature=None)


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("STUB_KEY", "sk-test-dummy-000000")


def test_a_slow_drip_response_cannot_outlast_the_call_deadline(servers, monkeypatch):
    url = servers(_SlowDrip)
    monkeypatch.setattr(P, "CALL_DEADLINE_S", 1.0)
    t0 = time.monotonic()
    with pytest.raises(P.ProviderError):
        P.call_meta(_model(url), "Compute 3 + 4 * 5.")
    assert time.monotonic() - t0 < 2.5


def test_retry_after_is_capped_and_never_outlasts_the_deadline(servers, monkeypatch):
    url = servers(_RateLimited)
    monkeypatch.setattr(P, "CALL_DEADLINE_S", 2.0)
    t0 = time.monotonic()
    with pytest.raises(P.ProviderError):
        P.call_meta(_model(url), "hi")
    assert time.monotonic() - t0 < 3.0          # not 30 s, and not 5 x 30 s


def test_a_retry_after_header_is_honoured_only_up_to_the_cap():
    import email.message
    import urllib.error
    h = email.message.Message()
    h["Retry-After"] = "3600"
    e = urllib.error.HTTPError("http://127.0.0.1/", 429, "x", h, None)
    assert P._retry_after(e, 0) <= P.RETRY_AFTER_CAP_S


def test_a_rate_limited_model_stops_at_its_budget(servers, monkeypatch):
    url = servers(_RateLimited)
    monkeypatch.setattr(P, "CALL_DEADLINE_S", 0.5)
    t0 = time.monotonic()
    with P.budget(1.5):
        r = R.probe_repeated(_model(url), 3)
    assert time.monotonic() - t0 < 4.0
    assert r["_errors"] > 0 and r["metrics"]["graded_total"] == 0


def _registry(tmp_path, entries):
    p = tmp_path / "models.json"
    p.write_text(json.dumps(entries))
    return str(p)


def _entry(mid, url):
    return {"id": mid, "label": mid, "provider": "openai-compatible", "model": "m",
            "key_env": "STUB_KEY", "base_url": url, "temperature": None}


MOCK = {"id": "mock:stable", "label": "Mock (stable)", "provider": "mock", "model": "mock",
        "key_env": "NONE"}


def _board(tmp_path):
    b = tmp_path / "board.json"
    b.write_text(json.dumps({"series": {}}))
    return b


def _run(tmp_path, monkeypatch, registry, *extra):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("EVAL_HISTORY_WRITE_KEY", raising=False)
    gh = tmp_path / "gh_out"
    gh.write_text("")
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
    board = _board(tmp_path)
    t0 = time.monotonic()
    rc = R.main(["--registry", registry, "--metrics", str(board), "--runs", "1",
                 "--narrative", str(tmp_path / "n.json"), "--call-deadline", "0.5", *extra])
    return rc, time.monotonic() - t0, json.loads(board.read_text()), gh.read_text()


def test_a_slow_provider_does_not_cost_the_next_model_its_point(tmp_path, monkeypatch, servers):
    slow = servers(_SlowDrip)
    reg = _registry(tmp_path, [_entry("stub:slow", slow), MOCK])
    rc, took, board, gh = _run(tmp_path, monkeypatch, reg, "--model-budget", "2")
    assert rc == 1                                   # the slow model went dark
    assert took < 15
    assert "mock:stable" in board["series"] and len(board["series"]["mock:stable"]) == 1
    assert not board["series"].get("stub:slow")
    assert gh.startswith("stamp=")                   # published before the first call


def test_the_run_budget_stops_the_run_and_keeps_what_was_measured(tmp_path, monkeypatch, servers):
    rl = servers(_RateLimited)
    reg = _registry(tmp_path, [MOCK, _entry("stub:rl", rl), _entry("stub:rl2", rl)])
    rc, took, board, _ = _run(tmp_path, monkeypatch, reg, "--model-budget", "30",
                              "--run-budget", "2")
    assert rc == 1
    assert took < 8
    assert len(board["series"]["mock:stable"]) == 1  # written the moment it finished


def test_each_point_is_on_disk_before_the_next_model_starts(tmp_path, monkeypatch):
    """Kill-safety: the board is rewritten (atomically) after every model, so a
    run stopped mid-way keeps every point it already measured."""
    seen = []
    real = R.update_metrics_file

    def spy(path, results, stamp):
        real(path, results, stamp)
        seen.append(len(json.loads(open(path).read())["series"]))
    monkeypatch.setattr(R, "update_metrics_file", spy)
    reg = _registry(tmp_path, [MOCK, dict(MOCK, id="mock:two", label="Mock two")])
    _run(tmp_path, monkeypatch, reg)
    assert seen == [1, 2]
