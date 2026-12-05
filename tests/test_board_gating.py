"""Nothing is rendered, alerted or committed from a board that would be refused,
and an alert belongs to the run that produced it."""
import copy
import json
from pathlib import Path

import pytest

from modeldrift import report as R
from modeldrift.run import BoardCorrupt, load_board

ROOT = Path(__file__).resolve().parent.parent
BASE = json.loads((ROOT / "dashboard/drift_board.json").read_text())

EDITS = {
    "graded='abc'": ("graded", "abc"),
    "graded=999": ("graded", 999),
    "graded=-1": ("graded", -1),
    "fails_runs='xyz'": ("fails_runs", "xyz"),
    "fails=[1]": ("fails", [1]),
    "acc_spread=-3": ("acc_spread", -3),
    "by_kind='oops'": ("by_kind", "oops"),
    "by_kind rate 7": ("by_kind", {"arithmetic": 7}),
    "t in the future": ("t", "9999-12-31T00:00:00Z"),
    "t not a date": ("t", "not a date"),
    "t impossible date": ("t", "2026-02-30T00:00:00Z"),
    "grader_hash=123": ("grader_hash", 123),
    "grader_hash not hex": ("grader_hash", "zzzzzzzzzzzz"),
    "runs='three'": ("runs", "three"),
    "acc=True": ("acc", True),
    "acc=-0.4": ("acc", -0.4),
    "reliability missing": ("reliability", None),
}


def _write(tmp_path, board):
    p = tmp_path / "b.json"
    p.write_text(json.dumps(board))
    return p


def _corrupt(name):
    b = copy.deepcopy(BASE)
    field, value = EDITS[name]
    pt = b["series"]["openai:gpt-5"][-1]
    if value is None:
        pt.pop(field, None)
    else:
        pt[field] = value
    return b


def test_the_committed_board_is_accepted():
    load_board(str(ROOT / "dashboard/drift_board.json"))


@pytest.mark.parametrize("name", sorted(EDITS))
def test_load_board_refuses_a_malformed_point(name, tmp_path):
    with pytest.raises(BoardCorrupt):
        load_board(str(_write(tmp_path, _corrupt(name))))


@pytest.mark.parametrize("name", ["acc=-0.4", "graded='abc'", "t in the future"])
def test_report_refuses_a_corrupt_board_and_writes_nothing(name, tmp_path, monkeypatch, capsys):
    board = _write(tmp_path, _corrupt(name))
    gh = tmp_path / "gh"
    gh.write_text("")
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
    notes = tmp_path / "notes.json"
    notes.write_text("[]\n")
    rc = R.main(["--metrics", str(board), "--results", str(tmp_path / "R.md"),
                 "--standings", str(tmp_path / "s.json"), "--alert-dir", str(tmp_path / "al"),
                 "--draft", str(tmp_path / "d.md"), "--notes", str(notes),
                 "--run-stamp", "2026-12-04T08:17:00Z"])
    assert rc == 2 and "REFUSED" in capsys.readouterr().out
    for f in ("R.md", "s.json", "al", "d.md"):
        assert not (tmp_path / f).exists(), f
    assert notes.read_text() == "[]\n" and gh.read_text() == ""


def test_rederive_refuses_a_corrupt_board(tmp_path):
    from modeldrift.rederive import main
    board = _write(tmp_path, _corrupt("acc=-0.4"))
    rc = main(["--board", str(board), "--results", str(tmp_path / "R.md"),
               "--narrative", str(tmp_path / "n.json"), "--standings", str(tmp_path / "s.json")])
    assert rc == 2 and not (tmp_path / "R.md").exists()


# ── alerts: only this run's points, one per model, findable among closed issues ─

def _pt(t, acc, rel=1.0):
    return {"t": t, "acc": acc, "reliability": rel, "graded": 35, "acc_spread": 0.0,
            "latency_ms": 100, "runs": 3, "fails": [], "grader_hash": "0123456789ab"}


GOOD = [_pt(f"2026-07-0{i}T00:00:00Z", 1.0) for i in range(1, 8)]
DROP = "2026-07-08T00:00:00Z"


def _report(tmp_path, series, stamp):
    b = _write(tmp_path, {"series": series})
    alerts = tmp_path / "alerts"
    if alerts.exists():
        for f in alerts.iterdir():
            f.unlink()
    args = ["--metrics", str(b), "--results", str(tmp_path / "R.md"),
            "--standings", str(tmp_path / "s.json"), "--alert-dir", str(alerts)]
    if stamp:
        args += ["--run-stamp", stamp]
    assert R.main(args) == 0
    return sorted(p.read_text() for p in alerts.glob("*.md")) if alerts.exists() else []


def test_an_alert_fires_once_on_the_run_that_measured_it(tmp_path):
    series = {"mock:stable": GOOD + [_pt(DROP, 0.6)]}
    first = _report(tmp_path, series, DROP)
    assert len(first) == 1 and "<!-- model-drift-event: mock:stable@" + DROP + " -->" in first[0]
    # the next day the model wrote no point (dark), and a manual re-run: same newest point
    assert _report(tmp_path, series, "2026-07-09T00:00:00Z") == []
    assert _report(tmp_path, series, "2026-07-09T05:00:00Z") == []
    # no stamp at all (a probe that died before stamping): never an alert
    assert _report(tmp_path, series, None) == []


def test_two_models_regressing_the_same_run_are_two_events(tmp_path):
    series = {"mock:stable": GOOD + [_pt(DROP, 0.6)],
              "openai:gpt-5": GOOD + [_pt(DROP, 0.5)]}
    alerts = _report(tmp_path, series, DROP)
    assert len(alerts) == 2
    assert len({a.splitlines()[0] for a in alerts}) == 2
    assert any("openai:gpt-5@" in a for a in alerts) and any("mock:stable@" in a for a in alerts)


def test_a_corrupt_notes_file_is_left_untouched(tmp_path, capsys):
    series = {"mock:stable": GOOD + [_pt(DROP, 0.6)]}
    b = _write(tmp_path, {"series": series})
    notes = tmp_path / "notes.json"
    notes.write_text("{not json")
    rc = R.main(["--metrics", str(b), "--results", str(tmp_path / "R.md"),
                 "--standings", str(tmp_path / "s.json"), "--notes", str(notes),
                 "--run-stamp", DROP])
    assert rc == 0 and notes.read_text() == "{not json"
    assert "notes not updated" in capsys.readouterr().out
    assert (tmp_path / "R.md").exists()
