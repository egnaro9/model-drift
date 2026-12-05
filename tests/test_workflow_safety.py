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


def _track_steps():
    return _load(ROOT / ".github/workflows/track.yml")["jobs"]["probe"]["steps"]


def _step(prefix):
    return next(s for s in _track_steps() if s.get("name", "").startswith(prefix))


def test_nothing_is_published_after_the_probe_refuses_the_board():
    """Exit 2 is the probe refusing a board it could not validate. The probe step
    records its exit code before failing, and report, commit and alert are all
    gated on it, so a refused board is never rendered, committed or alerted on."""
    probe = _step("Probe the models")
    assert 'echo "rc=$rc" >> "$GITHUB_OUTPUT"' in probe["run"] and "set +e" in probe["run"]
    for name in ("Report, update standings", "Commit the updated standings",
                 "Open a regression alert"):
        assert "steps.probe.outputs.rc != '2'" in _step(name)["if"], name


def test_the_run_budget_leaves_room_for_report_and_commit():
    from modeldrift.run import RUN_BUDGET_S
    job = _load(ROOT / ".github/workflows/track.yml")["jobs"]["probe"]
    probe = _step("Probe the models")
    after = sum(_step(n)["timeout-minutes"] for n in
                ("Report, update standings", "Commit the updated standings", "Open a regression alert"))
    before = _step("Verify each provider")["timeout-minutes"]
    assert RUN_BUDGET_S / 60 + 10 <= probe["timeout-minutes"]
    assert before + probe["timeout-minutes"] + after + 5 <= job["timeout-minutes"]


def test_report_gets_this_runs_stamp_and_writes_per_model_alerts():
    rep = _step("Report, update standings")
    assert rep["env"]["RUN_STAMP"] == "${{ steps.probe.outputs.stamp }}"
    assert '--run-stamp "$RUN_STAMP"' in rep["run"] and "--alert-dir" in rep["run"]
    assert "python -m modeldrift.rederive" in rep["run"]
    assert "dashboard/standings.json" in _step("Commit the updated standings")["run"]


def _fake_gh(tmp_path, bodies, fail_list=False):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (tmp_path / "bodies.txt").write_text("\n".join(bodies) + ("\n" if bodies else ""))
    gh = bin_ / "gh"
    gh.write_text(f"""#!/bin/bash
case "$1 $2" in
  "issue list") {"exit 1" if fail_list else 'cat "' + str(tmp_path / "bodies.txt") + '"'} ;;
  "label create") exit 0 ;;
  "issue create") shift 2; printf '%s\\n' "$*" >> "{tmp_path / 'created.txt'}" ;;
  *) exit 9 ;;
esac
""")
    gh.chmod(0o755)
    return bin_


def _replay_alert_step(tmp_path, alerts, bodies, fail_list=False):
    import os
    import subprocess
    run = _step("Open a regression alert")["run"]
    temp = tmp_path / "runner"
    (temp / "alerts").mkdir(parents=True)
    for i, (title, body) in enumerate(alerts):
        (temp / "alerts" / f"{i:02d}.md").write_text(title + "\n\n" + body + "\n")
    env = {"PATH": f"{_fake_gh(tmp_path, bodies, fail_list)}:{os.environ['PATH']}",
           "RUNNER_TEMP": str(temp), "GH_TOKEN": "x"}
    p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", run],
                       env=env, capture_output=True, text=True, timeout=30)
    created = (tmp_path / "created.txt")
    issues = [ln for ln in created.read_text().splitlines() if ln.startswith("--title ")] \
        if created.exists() else []
    return p.returncode, issues


def _alert(model, t, label="GPT-5"):
    from modeldrift.report import ModelStatus, alert_issue_for
    s = ModelStatus(model, label, 0.6, -0.4, "regressed", t[:10], 35)
    return alert_issue_for(s, f"{model}@{t}")


def test_the_alert_step_opens_one_issue_per_model_and_skips_closed_duplicates(tmp_path):
    a = _alert("openai:gpt-5", "2026-12-05T08:17:00Z")
    b = _alert("xai:grok-4.5", "2026-12-05T08:17:00Z", "Grok 4.5")
    # the gpt-5 event was already reported (in an issue that has since been CLOSED)
    rc, created = _replay_alert_step(tmp_path, [a, b], [a[1]])
    assert rc == 0
    assert len(created) == 1 and "Grok 4.5" in created[0]


def test_the_alert_step_fails_closed_when_issues_cannot_be_listed(tmp_path):
    rc, created = _replay_alert_step(tmp_path, [_alert("openai:gpt-5", "2026-12-05T08:17:00Z")],
                                     [], fail_list=True)
    assert rc != 0 and created == []


def test_secret_holding_jobs_install_exact_versions():
    cons = (ROOT / ".github/constraints/secret-jobs.txt").read_text().splitlines()
    pins = [c for c in cons if c.strip() and not c.startswith("#")]
    assert pins and all(re.fullmatch(r"[A-Za-z0-9_.\-]+==[0-9][A-Za-z0-9_.]*", c) for c in pins), pins
    for wf in ("track.yml", "publish.yml"):
        assert "-c .github/constraints/secret-jobs.txt" in (ROOT / ".github/workflows" / wf).read_text(), wf


def test_devto_file_list_is_never_glob_expanded():
    t = (ROOT / ".github/workflows/devto-drafts.yml").read_text()
    assert not re.search(r"devto_push\.py[^\n]*[^\"{]\$FILES", t)
    assert '"${files[@]}"' in t


def test_drafting_continues_while_a_credential_is_dark():
    cond = _load(ROOT / ".github/workflows/draft.yml")["jobs"]["draft"]["if"]
    assert "conclusion == 'failure'" in cond and "conclusion == 'success'" in cond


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
