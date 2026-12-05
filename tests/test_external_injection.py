"""A cross-repo headline must not be able to become a command or a new output."""
import pytest

from modeldrift.external import SCHEMA, RefusedPayload, parse

HOSTILE = {
    "newline": "ok\nconfirmable=[\"x\"]",
    "carriage return": "ok\rcount=9",
    "command substitution": "x $(id) y",
    "backtick": "x `id` y",
    "double quote": 'x" ; id ; "',
    "backslash": "x \\ y",
    "angle brackets": "<script>alert(1)</script>",
    "NUL": "x\x00y",
    "ESC": "x\x1b[31my",
    "zero width space": "x\u200by",
    "right to left override": "x\u202ey",
    "line separator": "x\u2028y",
}


def _with(headline):
    return {"schema": SCHEMA, "findings": [{
        "kind": "coverage-gap", "about": "harness", "subject": "s",
        "headline": headline, "run_key": ["r"],
        "evidence": [{"claim": "c", "how": "h"}]}]}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_a_hostile_headline_is_refused(name):
    with pytest.raises(RefusedPayload):
        parse(_with(HOSTILE[name]), "evalmut")


@pytest.mark.parametrize("field", ["subject", "kind"])
def test_control_characters_are_refused_in_every_text_field(field):
    p = _with("fine headline")
    p["findings"][0][field] = "a\nb"
    with pytest.raises(RefusedPayload):
        parse(p, "evalmut")


def test_an_ordinary_headline_with_an_apostrophe_still_parses():
    assert parse(_with("2 of promptfoo's new assertions pass a planted defect"), "evalmut")


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_github_output_values_are_one_inert_line(name):
    from modeldrift.findings import _output_value
    v = _output_value(HOSTILE[name])
    assert "\n" not in v and "\r" not in v
    assert not any(ch in v for ch in '"`$\\<>')
    assert all(ch.isprintable() for ch in v)


def test_draft_workflow_reads_outputs_through_env_and_validates_paths():
    import pathlib
    import yaml
    root = pathlib.Path(__file__).resolve().parents[1]
    d = yaml.safe_load((root / ".github/workflows/draft.yml").read_text())
    pr = next(s for s in d["jobs"]["draft"]["steps"]
              if s.get("name", "").startswith("Open a pull request"))
    assert {"HEADLINE", "DRAFTS", "CONFIRMED"} <= set(pr.get("env", {}))
    assert "${{" not in pr["run"]
    assert "^posts/[A-Za-z0-9._-]+\\.md$" in pr["run"] or "[A-Za-z0-9._-]" in pr["run"]
