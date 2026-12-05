"""The grading rules are fingerprinted, pinned, recorded per point, and never
compared across a revision."""
import dataclasses
import json
import pathlib

from modeldrift import suite as S
from modeldrift.board import statuses_from_series
from modeldrift.flips import flips_for_model

ROOT = pathlib.Path(__file__).resolve().parents[1]
LOCK = json.loads((ROOT / "modeldrift/suite.lock.json").read_text())


def test_the_grader_hash_matches_the_reviewed_lock():
    """Editing a grader, the answer extraction or the normalisation without
    updating the lock fails here, on every Python, so a grading change is always a
    deliberate, visible change in review."""
    import unicodedata
    assert S.grader_rules_hash() == LOCK["grader_rules_hash"]
    assert S.grader_hash(LOCK["unidata_version"]) == LOCK["grader_hash"]
    if unicodedata.unidata_version == LOCK["unidata_version"]:
        assert S.grader_hash() == LOCK["grader_hash"]
    assert S.suite_hash() == LOCK["suite_hash"]
    assert S.SUITE_VERSION == LOCK["suite_version"]
    assert len(S.SUITE) == LOCK["tasks"]


def test_the_lock_is_pinned_to_the_python_the_probe_runs_on():
    """The probe runner's Python decides the Unicode database the board's points
    are graded under. The lock names that Python, and track.yml must use it."""
    import yaml
    wf = yaml.safe_load((ROOT / ".github/workflows/track.yml").read_text())
    pys = [s["with"]["python-version"] for s in wf["jobs"]["probe"]["steps"]
           if "setup-python" in str(s.get("uses", ""))]
    assert pys == [LOCK["runner_python"]]


def test_the_unicode_database_is_part_of_the_fingerprint():
    assert S.grader_hash("14.0.0") != S.grader_hash("15.0.0") != S.grader_hash("15.1.0")


def test_answer_extraction_and_normalisation_are_fingerprinted(monkeypatch):
    """The text a grader sees is produced by the provider adapters and by
    grade_call. Changing either changes what is graded, so it changes the hash."""
    from modeldrift import providers as P
    from modeldrift import run as R
    before = S.grader_rules_hash()
    # joining a reply's parts differently
    monkeypatch.setattr(P, "_parts_text", lambda parts: " ".join(str(p) for p in parts))
    assert S.grader_rules_hash() != before
    monkeypatch.undo()
    assert S.grader_rules_hash() == before
    # stripping the reply before grading
    orig = R.grade_call
    def stripped(task, out, finish=None):
        return orig(task, out.strip() if isinstance(out, str) else out, finish)
    monkeypatch.setattr(R, "grade_call", stripped)
    assert S.grader_rules_hash() != before
    monkeypatch.undo()
    # the number normalisation
    monkeypatch.setattr(S, "_numbers", lambda s: [])
    assert S.grader_rules_hash() != before


def test_every_task_has_a_fingerprintable_grader():
    assert all(isinstance(t.grade, S.Grader) for t in S.SUITE)


def test_changing_a_graders_arguments_changes_the_hash(monkeypatch):
    before = S.grader_hash()
    t0 = S.SUITE[0]
    swapped = dataclasses.replace(t0, grade=S.Grader(t0.grade.name, t0.grade.args + ("x",)))
    monkeypatch.setattr(S, "SUITE", [swapped] + list(S.SUITE[1:]))
    assert S.grader_hash() != before


def test_changing_a_grading_function_changes_the_hash(monkeypatch):
    before = S.grader_hash()
    monkeypatch.setitem(S._IMPL, "exact", lambda out, exp: True)
    assert S.grader_hash() != before


def _pt(t, acc, gh, fails=()):
    return {"t": t, "acc": acc, "reliability": 1.0, "graded": 35, "grader_hash": gh,
            "fails": list(fails), "acc_spread": 0.0, "runs": 3}


def test_no_delta_across_a_grading_revision():
    series = {"m:a": [_pt("2026-01-01T00:00:00Z", 0.9, "old"), _pt("2026-01-02T00:00:00Z", 0.5, "new")]}
    s = statuses_from_series(series, [{"id": "m:a", "label": "A"}])[0]
    assert s.verdict == "baseline" and s.delta is None


def test_no_task_flip_across_a_grading_revision():
    pts = [_pt("2026-01-01T00:00:00Z", 1.0, "old"),
           _pt("2026-01-02T00:00:00Z", 0.97, "new", ["math-order"])]
    assert flips_for_model(pts) == []
    # control: the same pair under ONE revision is a flip
    same = [dict(p, grader_hash="new") for p in pts]
    assert flips_for_model(same) != []


def test_the_lock_ships_with_the_package():
    """An installed copy must carry the reviewed lock it is checked against."""
    import tomllib
    pd = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]
    assert "suite.lock.json" in pd["modeldrift"]
