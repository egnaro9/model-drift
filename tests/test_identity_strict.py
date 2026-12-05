"""Identity: a different model of the same family is a mismatch, and the summary
never reports a failed call as checked."""
import json

import pytest

from modeldrift import identity as I
from modeldrift.providers import Model, ProviderError

MISMATCH = [
    ("gpt-5", "gpt-5-mini"), ("gpt-5", "gpt-5-nano"), ("gpt-5", "gpt-5.1"),
    ("claude-sonnet-4-5", "claude-sonnet-4-5-haiku"), ("gemini-2.5-pro", "gemini-2.5-pro-lite"),
    ("grok-4", "grok-4-mini"), ("o3", "o3-mini"), ("gpt-4o", "gpt-4o-mini"),
    ("llama-3.3-70b", "llama-3.3-8b"),
]
MATCH = [
    ("gpt-5", "gpt-5-2025-08-07"), ("gpt-4o", "GPT-4o"), ("claude-sonnet-4-5", "claude-sonnet-4-5-20250929"),
    ("gemini-2.5-flash", "gemini-2.5-flash-preview-05-20"), ("grok-4", "grok-4-0709"),
    ("grok-4-fast-non-reasoning", "grok-4-fast"),
    ("gpt-5", "gpt-5-latest"),
]


@pytest.mark.parametrize("asked,served", MISMATCH)
def test_a_tier_swap_is_a_mismatch(asked, served):
    assert not I._consistent(asked, served)


@pytest.mark.parametrize("asked,served", MATCH)
def test_a_dated_or_qualified_id_is_consistent(asked, served):
    assert I._consistent(asked, served)


def _registry(tmp_path, n=2):
    p = tmp_path / "reg.json"
    p.write_text(json.dumps([
        {"id": f"x:m{i}", "label": f"M{i}", "provider": "openai-compatible", "model": "gpt-5",
         "key_env": "OPENAI_API_KEY", "base_url": "https://stub.test/v1"} for i in range(n)]))
    return str(p)


def test_every_call_failing_is_reported_as_failed_and_exits_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")

    def boom(m):
        raise ProviderError("HTTP 401")

    monkeypatch.setattr(I, "attest", boom)
    rc = I.main(["--registry", _registry(tmp_path)])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.strip().splitlines()[-1] == "2 attempted · 0 verified · 0 mismatch(es) · 0 unverified · 2 failed"


def test_a_crash_shaped_error_is_one_failed_model_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
    monkeypatch.setattr(I, "call_raw", lambda m, prompt: (_ for _ in ()).throw(TypeError("NoneType")))
    assert I.main(["--registry", _registry(tmp_path, 1)]) == 1


def test_a_non_object_response_is_unverified_not_a_crash():
    m = Model("x:a", "A", "openai", "gpt-5", "K")
    for raw in (None, [], "x", 3):
        assert I.check(m, raw).status == "unverified"


def test_ten_mismatches_cannot_read_as_zero(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
    monkeypatch.setattr(I, "attest", lambda m: I.Identity(m.id, m.model, "gpt-5-mini", True, False))
    assert I.main(["--registry", _registry(tmp_path, 10)]) == 1
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert " 0 mismatch" not in last and last.startswith("10 attempted · 10 verified · 10 mismatch(es)")


def test_a_hostile_served_id_is_shown_bounded_and_escaped(capsys):
    assert len(I._shown("x" * 5000)) <= 150
    assert "\n" not in I._shown("a\nb\x1b[31m")
