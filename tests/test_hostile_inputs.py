"""Hostile or unusual inputs from providers and from external sources."""
import http.server
import itertools
import json
import socketserver
import threading

import pytest
import yaml

from modeldrift import providers as P
from modeldrift import run as R
from modeldrift.policy import trusted_points
from modeldrift.providers import _MOCK_ANSWERS
from modeldrift.suite import SUITE

T = {t.id: t for t in SUITE}


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("K", "sk-test-dummy-0000000000")


# ── provider safety blocks and empty replies: unavailable, never wrong ─────────

BLOCKS = {
    "openai content_filter, content ''": ("openai", {"choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}]}),
    "openai structured refusal": ("openai", {"choices": [{"message": {"content": None, "refusal": "I can't help"}, "finish_reason": "stop"}]}),
    "openai empty stop": ("openai", {"choices": [{"message": {"content": ""}, "finish_reason": "stop"}]}),
    "gemini SAFETY, parts []": ("gemini", {"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]}),
    "gemini SAFETY, no content": ("gemini", {"candidates": [{"finishReason": "SAFETY"}]}),
    "gemini prompt blocked": ("gemini", {"promptFeedback": {"blockReason": "SAFETY"}}),
    "anthropic refusal, content []": ("anthropic", {"content": [], "stop_reason": "refusal"}),
    "anthropic refusal with text": ("anthropic", {"content": [{"type": "text", "text": "23"}], "stop_reason": "refusal"}),
}


@pytest.mark.parametrize("name", sorted(BLOCKS))
def test_a_block_is_counted_as_a_refusal_not_a_wrong_answer(name, monkeypatch):
    prov, raw = BLOCKS[name]
    monkeypatch.setitem(P._PROVIDERS_RAW, prov, lambda m, p, raw=raw: raw)
    m = P.Model(id="x:y", label="x", provider=prov, model="y", key_env="K")
    r = R.probe(m)
    assert r["metrics"]["graded_total"] == 0, name        # nothing graded as wrong
    assert r["_blocks"] == len(SUITE)
    assert r["_refusal_rate"] == 1.0
    assert r["_reliability"] == 0.0                       # unavailable, so never trusted


# ── an outage majority never becomes a trusted point ───────────────────────────

def test_one_clean_run_out_of_three_is_not_a_trusted_point(monkeypatch):
    calls = itertools.count()
    ids = [t.id for t in SUITE]

    def fake(m, prompt):
        sample, k = divmod(next(calls), len(SUITE))
        if sample == 0:
            return {"choices": [{"message": {"content": _MOCK_ANSWERS[ids[k]]}, "finish_reason": "stop"}]}
        if sample == 1 and k == 0:
            return {"choices": [{"message": {"content": "green"}, "finish_reason": "stop"}]}
        raise P.ProviderError("503: provider outage")
    monkeypatch.setitem(P._PROVIDERS_RAW, "openai", fake)
    m = P.Model(id="openai:gpt-5", label="GPT-5", provider="openai", model="gpt-5", key_env="K")
    r = R.probe_repeated(m, 3)
    pt = {"acc": r["metrics"]["faithfulness"], "reliability": r["_reliability"]}
    assert r["_qualified_runs"] == 1
    assert not trusted_points([pt]), pt


def test_two_clean_runs_out_of_three_are_trusted(monkeypatch):
    calls = itertools.count()
    ids = [t.id for t in SUITE]

    def fake(m, prompt):
        sample, k = divmod(next(calls), len(SUITE))
        if sample < 2:
            return {"choices": [{"message": {"content": _MOCK_ANSWERS[ids[k]]}, "finish_reason": "stop"}]}
        raise P.ProviderError("503: provider outage")
    monkeypatch.setitem(P._PROVIDERS_RAW, "openai", fake)
    m = P.Model(id="openai:gpt-5", label="GPT-5", provider="openai", model="gpt-5", key_env="K")
    r = R.probe_repeated(m, 3)
    assert r["_qualified_runs"] == 2
    assert trusted_points([{"acc": r["metrics"]["faithfulness"], "reliability": r["_reliability"]}])
    assert r["metrics"]["faithfulness"] == 1.0


# ── keys never leave the run ───────────────────────────────────────────────────

class _Echo(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
        b = ("invalid credential: " + self.headers.get("Authorization", "")
             + " x-api-key=" + self.headers.get("Authorization", "")[7:]).encode()
        self.send_response(401)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


def test_a_key_echoed_by_an_endpoint_is_redacted_everywhere(monkeypatch):
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Echo)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        secret = "sk-test-dummy-SECRET-123456"
        monkeypatch.setenv("STUB_KEY", secret)
        m = P.Model(id="stub:echo", label="echo", provider="openai-compatible", model="m",
                    key_env="STUB_KEY", base_url=f"http://127.0.0.1:{srv.server_address[1]}/v1",
                    temperature=None)
        r = R.probe(m)
    finally:
        srv.shutdown()
        srv.server_close()
    blob = json.dumps(r, default=str)
    assert secret not in blob and "SECRET-123456" not in blob
    assert "invalid credential" in r["_first_error"]           # the useful part survives


@pytest.mark.parametrize("text", [
    "Authorization: Bearer abcdefghijklmnop1234",
    "api_key=AIzaSyA1234567890abcdefghijklmnop",
    "token: gsk_abcdefghijklmnopqrstuv",
    "xai-abcdefghijklmnopqrstuvwxyz0123",
    "postgres://user:hunter2hunter2@db.example/x",
])
def test_redact_removes_common_credential_shapes(text):
    out = P.redact(text)
    for secret in ("abcdefghijklmnop1234", "AIzaSyA1234567890", "gsk_abcdefghij",
                   "xai-abcdefghij", "hunter2hunter2"):
        assert secret not in out


# ── plaintext endpoints ────────────────────────────────────────────────────────

@pytest.mark.parametrize("url,ok", [
    ("https://api.example.com/v1", True), ("http://127.0.0.1:8000/v1", True),
    ("http://localhost:8000/v1", True), ("http://api.example.com/v1", False),
    ("http://127.0.0.1.evil.com/v1", False), ("ftp://x/v1", False), ("file:///etc/passwd", False),
])
def test_a_key_is_only_sent_over_https_or_to_loopback(url, ok):
    if ok:
        P._check_scheme(url)
    else:
        with pytest.raises(P.ProviderError):
            P._check_scheme(url)


# ── exact-JSON tasks are exact ─────────────────────────────────────────────────

@pytest.mark.parametrize("tid,reply,want", [
    ("if-json", '{"ok": True}', False), ("if-json", '{"OK": TRUE}', False),
    ("if-json", '{"ok": true}', True), ("vowel-json", '{"VOWELS": 5}', False),
    ("json-word-count", '{"N": 4}', False),
])
def test_json_tasks_are_case_sensitive(tid, reply, want):
    assert bool(T[tid].grade(reply)) is want


@pytest.mark.parametrize("reply,want", [
    ("Not 23.", False), ("It is definitely not 23", False), ("23rd", False), ("v23", False),
    ("...23", True), ("2\u200b3", True), ("23", True), ("**23**", True),
])
def test_number_grading_edge_cases(reply, want):
    assert bool(T["math-order"].grade(reply)) is want


def test_an_en_dash_minus_is_a_minus():
    assert T["compare-negatives"].grade("\u20130.05")


# ── external findings: nothing reaches YAML, Markdown or HTML unescaped ────────

def _payload(**over):
    from modeldrift.external import SCHEMA
    f = {"kind": "coverage-gap", "about": "harness", "subject": "s", "headline": "fine headline",
         "run_key": ["r"], "evidence": [{"claim": "c", "how": "h"}], "when": "2026-12-04"}
    f.update(over)
    return {"schema": SCHEMA, "findings": [f]}


def _render(**over):
    from modeldrift.draft import render
    from modeldrift.external import parse
    fs = parse(_payload(**over), "evalmut")
    return render(fs[0], [], "2026-12-04", "2026-07-v3", [])


@pytest.mark.parametrize("field,value", [
    ("kind", "status: published"), ("kind", "{status: published}"), ("kind", "!!binary aGk="),
    ("subject", "x # hidden"), ("kind", "&a [1]"), ("subject", "a\"b'c"),
])
def test_external_fields_cannot_break_or_rewrite_front_matter(field, value):
    from modeldrift.external import RefusedPayload
    try:
        md = _render(**{field: value})
    except RefusedPayload:
        return
    fm = yaml.safe_load(md.split("---\n")[1])
    assert fm["status"] == "draft"
    assert isinstance(fm["kind"], str) and isinstance(fm["subject"], str)
    if field == "kind":
        assert fm["kind"] == value
    else:
        assert fm["subject"].endswith(value)


@pytest.mark.parametrize("headline", [
    "fine\ufe0f headline", "fine\U000E0100\U000E0101 headline", "fine \u3164 headline",
    "fine\u2800headline", "fi\u034fne headline", "fine he\u0430dline", "fine\u200bheadline",
])
def test_invisible_and_confusable_characters_are_refused(headline):
    from modeldrift.external import RefusedPayload, parse
    with pytest.raises(RefusedPayload):
        parse(_payload(headline=headline), "evalmut")


def test_evidence_html_and_markdown_are_escaped():
    md = _render(evidence=[{"claim": "<img src=x onerror=alert(1)>",
                            "how": "a | b | [click](javascript:alert(1))"}])
    assert "<img" not in md and "](javascript:" not in md
    row = next(ln for ln in md.splitlines() if "onerror" in ln)
    assert row.count(" | ") == 1 or row.count("|") - row.count("\\|") == 3


def test_github_output_values_are_single_line_printable_ascii():
    from modeldrift.findings import _output_value
    v = _output_value("a\nb\u2028c\ufe0fd$`e")
    assert v.isascii() and "\n" not in v and "$" not in v and "`" not in v
