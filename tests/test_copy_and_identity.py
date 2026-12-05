"""Public copy, served-id matching and the archive check's skip rule."""
import io
import json
import re
import urllib.error
from pathlib import Path

import pytest

from modeldrift.identity import _consistent

ROOT = Path(__file__).resolve().parent.parent
DASHES = re.compile("[\u2013\u2014]")


def _strings(o):
    if isinstance(o, dict):
        for v in o.values():
            yield from _strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from _strings(v)
    elif isinstance(o, str):
        yield o


@pytest.mark.parametrize("path", ["RESULTS.md", "dashboard/narrative.json",
                                  "dashboard/standings.json", "vac/vac.json"])
def test_generated_public_copy_has_no_em_or_en_dashes(path):
    p = ROOT / path
    text = p.read_text(encoding="utf-8")
    if path.endswith(".json"):
        text = "\n".join(_strings(json.loads(text)))
    assert not DASHES.search(text), DASHES.findall(text)[:3]


def test_narrative_sentences_never_use_em_dashes_or_a_plural_verb_after_every():
    from modeldrift.narrative import narrate
    board = json.loads((ROOT / "dashboard/drift_board.json").read_text())
    reg = json.loads((ROOT / "modeldrift/models.json").read_text())
    out = narrate(board, reg)
    assert not DASHES.search(out["html"] + out["text"])
    assert not re.search(r"every cheaper tier (match|beat)\b", out["text"])


def test_narrative_escapes_registry_labels():
    from modeldrift.narrative import narrate
    board = json.loads((ROOT / "dashboard/drift_board.json").read_text())
    reg = json.loads((ROOT / "modeldrift/models.json").read_text())
    for m in reg:
        m["label"] = m["label"] + " <img src=x onerror=alert(1)>"
        m["group"] = "<b>" + str(m.get("group")) + "</b>"
    out = narrate(board, reg)
    assert "onerror" in out["html"]                    # the labels are in there...
    assert "<img" not in out["html"] and "<b>" not in out["html"]   # ...inert
    assert "<img src=x onerror=alert(1)>" in out["text"]          # and readable as text


def test_the_tests_badge_states_the_real_count():
    import subprocess
    import sys
    m = re.search(r"badge/tests-(\d+)-", (ROOT / "README.md").read_text())
    got = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q",
                          "-p", "no:cacheprovider", str(ROOT / "tests")],
                         capture_output=True, text=True, cwd=ROOT).stdout
    n = re.search(r"(\d+) tests? collected", got)
    assert m and n and int(m.group(1)) == int(n.group(1)), (m and m.group(1), n and n.group(1))


@pytest.mark.parametrize("asked,served,ok", [
    ("gpt-4", "gpt-4-1106-preview", False),
    ("gpt-4", "gpt-4-0125-preview", False),
    ("gpt-4-1106-preview", "gpt-4", False),
    ("gemini-2.5-flash", "gemini-2.5-flash-preview-09-2025", True),
    ("claude-3-5-sonnet-latest", "claude-3-5-sonnet-20241022", True),
    ("claude-3-5-sonnet-latest", "claude-3-5-haiku-20241022", False),
    ("gpt-4o", "gpt-4o-2024-08-06", True),
    ("gpt-5", "gpt-5-mini", False),
])
def test_served_id_matching(asked, served, ok):
    assert _consistent(asked, served) is ok


def _tb():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_tb_for_l3", ROOT / "tests/test_board.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Opener:
    def __init__(self, code):
        self.code = code

    def __call__(self, url, timeout=30):
        raise urllib.error.HTTPError(url, self.code, "x", {}, io.BytesIO(b""))


@pytest.mark.parametrize("code", [403, 404, 410, 500])
def test_an_archive_that_answers_with_an_error_fails_the_check(code):
    tb = _tb()
    with pytest.raises(AssertionError):
        tb.fetch_upstream_runs("http://127.0.0.1:9", opener=_Opener(code))


@pytest.mark.parametrize("code", [502, 503, 504])
def test_a_gateway_error_is_unreachability(code):
    tb = _tb()
    with pytest.raises(tb.UpstreamUnreachable):
        tb.fetch_upstream_runs("http://127.0.0.1:9", opener=_Opener(code))
