"""Structural checks on the workflows. These read the YAML, so editing a workflow
edits what is asserted."""
import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WF = sorted((ROOT / ".github/workflows").glob("*.yml"))


def _load(p):
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def _steps():
    for p in WF:
        for jn, job in _load(p)["jobs"].items():
            for st in job.get("steps", []):
                yield p.name, jn, st


def test_no_expression_is_interpolated_into_a_shell_script():
    """`${{ ... }}` inside run: is pasted into the script before bash parses it, so
    any value an attacker can influence (a cross-repo headline, a dispatch input, a
    file name) becomes code. Values reach scripts only through env."""
    bad = [f"{w}:{j}:{s.get('name')}: {m}"
           for w, j, s in _steps()
           for m in re.findall(r"\$\{\{[^}]*\}\}", s.get("run") or "")]
    assert not bad, "\n".join(bad)


def test_every_workflow_runs_bash_with_pipefail():
    for p in WF:
        d = _load(p)
        assert d.get("defaults", {}).get("run", {}).get("shell") == "bash", p.name
    for w, j, s in _steps():
        assert s.get("shell") in (None, "bash"), (w, s.get("name"))


def test_every_job_has_a_timeout():
    for p in WF:
        for jn, job in _load(p)["jobs"].items():
            assert isinstance(job.get("timeout-minutes"), int), (p.name, jn)


def test_every_action_is_pinned_to_a_commit_sha():
    for w, j, s in _steps():
        if "uses" in s:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", s["uses"]), (w, s["uses"])


def test_eval_history_is_pinned_to_a_commit_everywhere():
    pins = re.findall(r"eval-history@([0-9a-f]+)", (ROOT / "pyproject.toml").read_text())
    assert pins and all(len(p) == 40 for p in pins)
    for p in WF:
        for line in p.read_text().splitlines():
            if "git+https://github.com/egnaro9/eval-history" in line:
                assert re.search(r"eval-history@[0-9a-f]{40}", line), (p.name, line)


def test_track_commits_the_board_even_when_the_probe_exits_nonzero():
    """A dark credential makes the probe exit 1 after writing every other model's
    point. Report and commit must still run, or the whole board freezes."""
    steps = _load(ROOT / ".github/workflows/track.yml")["jobs"]["probe"]["steps"]
    by = {s.get("name", ""): s for s in steps}
    probe = next(s for n, s in by.items() if n.startswith("Probe the models"))
    report = next(s for n, s in by.items() if n.startswith("Report"))
    commit = next(s for n, s in by.items() if n.startswith("Commit"))
    assert probe.get("id") == "probe"
    assert "!cancelled()" in report.get("if", "") and "failure" in report["if"]
    assert "!cancelled()" in commit.get("if", "") and "steps.report.outcome == 'success'" in commit["if"]


def test_the_alert_step_does_not_open_a_duplicate_issue():
    steps = _load(ROOT / ".github/workflows/track.yml")["jobs"]["probe"]["steps"]
    alert = next(s for s in steps if s.get("name", "").startswith("Open a regression alert"))
    assert "gh issue list" in alert["run"] and "grep -Fx" in alert["run"]


def test_ci_mock_checks_cannot_pass_on_a_substring():
    run = "\n".join(s.get("run") or "" for w, j, s in _steps() if w == "ci.yml")
    assert 'grep -q "0 mismatch"' not in run
    assert "0 mismatch\\(es\\) · 0 unverified · 0 failed$" in run
    assert "| tee /dev/stderr | grep" not in run


def test_no_personal_address_or_local_path_is_committed():
    hits = []
    for p in list(WF) + sorted((ROOT / "tools").glob("*.py")) + sorted((ROOT / "modeldrift").glob("*.py")) \
            + [ROOT / "posts/cadence_test_readings.json"]:
        t = p.read_text(encoding="utf-8")
        for pat in ("@gmail.com", "Desktop/", "/home/", "/Users/"):
            if pat in t:
                hits.append(f"{p.relative_to(ROOT)}: {pat}")
    assert not hits, hits
