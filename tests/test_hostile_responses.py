"""Hostile and malformed provider responses: a per-call failure, never a crash.

One response shape nobody anticipated (choices: [], content: null, a Gemini safety
block, invalid UTF-8, a connection reset) used to escape probe() and kill the whole
nightly run, losing every model's point. Each shape below goes through the REAL
probe() with only the transport replaced, and must come back as a counted delivery
failure (or, for a cut-off answer, a truncation), never as an exception.
"""
import email.message
import http.client
import io
import json
import urllib.error

import pytest

from modeldrift import providers as P
from modeldrift import run as R
from modeldrift.providers import Model
from modeldrift.suite import SUITE

KEYS = {"openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


def _use(monkeypatch, transport):
    """Replace the transport. Both names are patched so this file exercises the
    real parsing code whichever entry point the module uses."""
    import urllib.request
    monkeypatch.setattr(P, "_urlopen", transport, raising=False)
    monkeypatch.setattr(urllib.request, "urlopen", transport)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _body(obj):
    data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    return lambda req, timeout=None: _Resp(data)


def _raise(make):
    def f(req, timeout=None):
        raise make()
    return f


def _http(code, retry_after=None, body=b"{}"):
    h = email.message.Message()
    if retry_after is not None:
        h["Retry-After"] = retry_after
    return lambda: urllib.error.HTTPError("https://x.test", code, "err", h, io.BytesIO(body))


# The 26 shapes. (provider, transport, expected): expected is "error" (every call a
# delivery failure) or "truncated" (every call a truncation).
SHAPES = {
    "oa choices []": ("openai", _body({"choices": []}), "error"),
    "oa choices null": ("openai", _body({"choices": None}), "error"),
    "oa content null": ("openai", _body({"choices": [{"message": {"content": None}, "finish_reason": "stop"}]}), "error"),
    "oa content list of parts": ("openai", _body({"choices": [{"message": {"content": [{"type": "text", "text": "x"}]}, "finish_reason": "stop"}]}), "graded"),
    "oa content number": ("openai", _body({"choices": [{"message": {"content": 144}, "finish_reason": "stop"}]}), "error"),
    "body {}": ("openai", _body({}), "error"),
    "body null": ("openai", _body(None), "error"),
    "body []": ("openai", _body([]), "error"),
    "body string": ("openai", _body("hi"), "error"),
    "empty body": ("openai", _body(b""), "error"),
    "invalid utf8 200": ("openai", _body(b"\xff\xfe\xfa"), "error"),
    "finish_reason number": ("openai", _body({"choices": [{"message": {"content": "x"}, "finish_reason": 5}]}), "graded"),
    "gemini no candidates (blocked)": ("gemini", _body({"promptFeedback": {"blockReason": "SAFETY"}}), "error"),
    "gemini MAX_TOKENS no parts": ("gemini", _body({"candidates": [{"content": {"role": "model"}, "finishReason": "MAX_TOKENS"}]}), "truncated"),
    "gemini SAFETY no content": ("gemini", _body({"candidates": [{"finishReason": "SAFETY"}]}), "error"),
    "anthropic content null": ("anthropic", _body({"content": None}), "error"),
    "anthropic content string": ("anthropic", _body({"content": "hi"}), "error"),
    "429 Retry-After nan": ("openai", _raise(_http(429, "nan")), "error"),
    "429 Retry-After -5": ("openai", _raise(_http(429, "-5")), "error"),
    "429 Retry-After http-date": ("openai", _raise(_http(429, "Wed, 21 Oct 2015 07:28:00 GMT")), "error"),
    "429 Retry-After 1e9": ("openai", _raise(_http(429, "1e9")), "error"),
    "500 with invalid utf8 body": ("openai", _raise(_http(500, None, b"\xff\xfe")), "error"),
    "RemoteDisconnected": ("openai", _raise(lambda: http.client.RemoteDisconnected("closed")), "error"),
    "ConnectionResetError": ("openai", _raise(lambda: ConnectionResetError(104, "reset")), "error"),
    "IncompleteRead": ("openai", _raise(lambda: http.client.IncompleteRead(b"ab", 10)), "error"),
    "socket timeout": ("openai", _raise(lambda: TimeoutError("timed out")), "error"),
}


@pytest.fixture
def quiet(monkeypatch):
    slept = []

    def sleep(s):
        # time.sleep raises on NaN and negatives; a header that reaches it unvalidated
        # crashes the run, which is exactly what this guards.
        if s != s or s < 0:
            raise ValueError(f"sleep length must be non-negative and finite, got {s!r}")
        slept.append(s)

    monkeypatch.setattr(P.time, "sleep", sleep)
    for k in KEYS.values():
        monkeypatch.setenv(k, "sk-test-dummy")
    return slept


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_every_hostile_shape_is_a_per_call_failure_never_a_crash(name, monkeypatch, quiet):
    prov, transport, expected = SHAPES[name]
    _use(monkeypatch, transport)
    m = Model(id="t:" + prov, label="t", provider=prov, model="m", key_env=KEYS[prov])
    r = R.probe(m)                      # must not raise
    n = len(SUITE)
    if expected == "error":
        assert r["_errors"] == n and r["metrics"]["graded_total"] == 0
        assert r["_reliability"] == 0.0
    elif expected == "truncated":
        assert r["_truncations"] == n and r["metrics"]["graded_total"] == 0
    else:
        assert r["_errors"] == 0 and r["metrics"]["graded_total"] == n
    # sleeps that did happen were finite, non-negative and capped
    assert all(0 <= s <= 30 for s in quiet)


def test_retry_after_garbage_falls_back_to_backoff():
    for bad in ("nan", "inf", "-inf", "-5", "garbage", ""):
        e = _http(429, bad)()
        v = P._retry_after(e, 1)
        assert v == v and 0 <= v <= 30, (bad, v)


def test_an_oversized_body_is_refused_not_read(monkeypatch, quiet):
    big = b'{"choices": [{"message": {"content": "' + b"a" * (P.MAX_BODY_BYTES + 10) + b'"}}]}'
    _use(monkeypatch, _body(big))
    with pytest.raises(P.ProviderError, match="larger than"):
        P._post("https://x.test/v1", {}, {"a": 1})


def test_a_non_http_base_url_is_refused_before_any_request(monkeypatch):
    called = []
    _use(monkeypatch, lambda *a, **k: called.append(1))
    for url in ("file:///etc/passwd", "ftp://x.test/v1", "javascript:alert(1)",
                "https://user:pw@x.test/v1", "http:///nohost"):
        with pytest.raises(P.ProviderError, match="refusing"):
            P._post(url, {"Authorization": "Bearer sk-test-dummy"}, {"a": 1})
    assert called == []


def test_redirects_are_never_followed():
    """urllib re-sends Authorization to whatever host a 3xx names."""
    h = P._NoRedirect()
    import urllib.request
    r = urllib.request.Request("https://api.test/v1", headers={"Authorization": "Bearer k"})
    assert h.redirect_request(r, None, 302, "Found", {}, "https://evil.test/") is None
    assert any(isinstance(x, P._NoRedirect) for x in P._OPENER.handlers)


def test_one_crashing_model_does_not_cost_the_others_their_point(monkeypatch, tmp_path):
    """End to end through run.main: the mock plus a model whose probe raises an
    unexpected exception. The mock's point must still reach the board."""
    reg = tmp_path / "reg.json"
    reg.write_text(json.dumps([
        {"id": "mock:stable", "label": "Mock", "provider": "mock", "model": "mock", "key_env": "NONE"},
        {"id": "x:boom", "label": "Boom", "provider": "openai-compatible", "model": "a",
         "key_env": "OPENAI_API_KEY", "base_url": "https://stub.test/v1"},
    ]))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("EVAL_HISTORY_WRITE_KEY", raising=False)
    real = R.probe_repeated

    def flaky(m, runs=3):
        if m.id == "x:boom":
            raise TypeError("object of type 'NoneType' has no len()")
        return real(m, 1)

    monkeypatch.setattr(R, "probe_repeated", flaky)
    board = tmp_path / "board.json"
    rc = R.main(["--registry", str(reg), "--metrics", str(board),
                 "--narrative", str(tmp_path / "n.json"), "--runs", "1"])
    assert rc == 1                                       # the job goes red...
    series = json.loads(board.read_text())["series"]
    assert len(series["mock:stable"]) == 1               # ...but nothing else is lost
    assert "x:boom" not in series


def test_a_dark_credential_still_writes_every_other_models_point(monkeypatch, tmp_path):
    """Every call of one key failing turns the run red (exit 1) AFTER the board is
    written, so the workflow can commit the other models' points."""
    reg = tmp_path / "reg.json"
    reg.write_text(json.dumps([
        {"id": "mock:stable", "label": "Mock", "provider": "mock", "model": "mock", "key_env": "NONE"},
        {"id": "x:dark", "label": "Dark", "provider": "openai-compatible", "model": "a",
         "key_env": "OPENAI_API_KEY", "base_url": "https://stub.test/v1"},
    ]))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("EVAL_HISTORY_WRITE_KEY", raising=False)
    _use(monkeypatch, _raise(_http(401)))
    board = tmp_path / "board.json"
    rc = R.main(["--registry", str(reg), "--metrics", str(board),
                 "--narrative", str(tmp_path / "n.json"), "--runs", "1"])
    assert rc == 1
    assert len(json.loads(board.read_text())["series"]["mock:stable"]) == 1


def test_no_key_appears_in_any_error_text(monkeypatch, quiet):
    secret = "sk-test-SECRET-123"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    echo = b'{"error": "bad key"}'
    _use(monkeypatch, _raise(_http(401, None, echo)))
    m = Model(id="t:o", label="t", provider="openai", model="m", key_env="OPENAI_API_KEY")
    r = R.probe(m)
    assert secret not in json.dumps(r, default=str)
