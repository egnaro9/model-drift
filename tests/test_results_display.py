"""What the public table prints: truncated numbers, and noise not shown as news."""
import json

import pytest

from modeldrift import report as R
from modeldrift.board import statuses_from_series
from modeldrift.report import ModelStatus


@pytest.mark.parametrize("frac,shown", [(0.82857, "82.8"), (0.58, "58.0"), (0.999, "99.9"),
                                        (0.9999, "99.9"), (1.0, "100.0"), (0.0, "0.0")])
def test_percentages_truncate_never_round_up(frac, shown):
    assert R.pct1(frac) == shown


def test_point_moves_truncate_toward_zero():
    assert R.pts1(-0.02857) == "-2.8" and R.pts1(0.02857) == "+2.8" and R.pts1(0.0) == "+0.0"


def test_a_one_item_drop_inside_the_spread_is_within_noise_not_regressed():
    s = ModelStatus("m:a", "A", 0.9428, -0.0286, "regressed", "2026-07-18", graded=35, noise_pts=5.7)
    md = R.results_md([s])
    assert "within noise" in md and "regressed" not in md.split("| A |")[1]


def test_the_same_one_item_move_flags_the_same_whatever_its_rounding():
    for d in (-0.0286, -0.0285, -0.02857):
        assert R.below_floor(d, 100 / 35) is False
    assert R.below_floor(-0.01, 100 / 35) is True


def _pt(t, acc, rel=1.0):
    return {"t": t, "acc": acc, "reliability": rel, "graded": 35, "acc_spread": 0.0, "latency_ms": 100,
            "runs": 3, "fails": [], "grader_hash": "0123456789ab"}


def test_a_regression_alerts_once_not_every_day_after(tmp_path, monkeypatch):
    """Newer runs below the reliability floor keep the same floored standing. The
    alert belongs to the run that produced the trusted point, not to every day the
    model stays dark after it."""
    good = [_pt(f"2026-07-0{i}T00:00:00Z", 1.0) for i in range(1, 8)]
    drop = _pt("2026-07-08T00:00:00Z", 0.6)
    dark = [_pt("2026-07-09T00:00:00Z", 0.1, rel=0.1), _pt("2026-07-10T00:00:00Z", 0.1, rel=0.1)]
    out = []
    for series in (good + [drop], good + [drop] + dark[:1], good + [drop] + dark):
        board = tmp_path / "b.json"
        board.write_text(json.dumps({"series": {"mock:stable": series}}))
        gh = tmp_path / "gh_out"
        gh.write_text("")
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        R.main(["--metrics", str(board), "--results", str(tmp_path / "R.md"),
                "--standings", str(tmp_path / "s.json"), "--run-stamp", series[-1]["t"]])
        out.append(gh.read_text().strip())
    assert out == ["regressed=true", "regressed=false", "regressed=false"]
