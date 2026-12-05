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
    """Editing a grader without updating the lock fails here, so a grading change
    is always a deliberate, visible change in review."""
    assert S.grader_hash() == LOCK["grader_hash"]
    assert S.suite_hash() == LOCK["suite_hash"]
    assert S.SUITE_VERSION == LOCK["suite_version"]
    assert len(S.SUITE) == LOCK["tasks"]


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
