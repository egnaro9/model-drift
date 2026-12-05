"""The public dashboard and RESULTS.md state the same accuracy verdicts.

The page's own script is executed (node, with a minimal DOM stub in
tests/js/dashboard_rows.js) against the committed board and standings, and every
row it renders is compared with the row RESULTS.md prints for the same model.
"""
import copy
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from modeldrift import report as R

ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "tests/js/dashboard_rows.js"
NODE = shutil.which("node")

if NODE is None:
    if os.environ.get("MD_REQUIRE_NODE") == "1":
        raise RuntimeError("node is required for the dashboard agreement test (MD_REQUIRE_NODE=1)")
    pytestmark = pytest.mark.skip(reason="node not installed")


def _page_rows(data_dir: Path, metric: str = None):
    args = [NODE, str(HARNESS), str(ROOT / "dashboard/index.html"), str(data_dir)]
    if metric:
        args.append(metric)
    out = subprocess.run(args, capture_output=True, text=True, timeout=60, check=True).stdout
    return {r[0]: r for r in json.loads(out)}


def _results_rows(md: str):
    rows = {}
    for line in md.splitlines():
        if not line.startswith("| ") or line.startswith("| Model") or line.startswith("| ---"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        label, acc, delta, _floor, status = cells
        rows[label] = (acc, delta, status.split(" ", 1)[1])
    return rows


def _agree(page, results):
    page_labels = set(page)
    res_labels = {k for k in results if k != "Mock (stable)"}
    assert page_labels == res_labels, (page_labels ^ res_labels)
    for label in res_labels:
        acc, delta, verdict = results[label]
        row = page[label]
        assert row[1] == acc, (label, row, results[label])
        assert row[2] == delta, (label, row, results[label])
        assert row[3].lstrip("▼▲= ").strip() == verdict, (label, row, results[label])


def test_the_committed_dashboard_agrees_with_results_md_for_every_model():
    _agree(_page_rows(ROOT / "dashboard"), _results_rows((ROOT / "RESULTS.md").read_text()))


def _render_into(tmp: Path, board: dict):
    (tmp / "drift_board.json").write_text(json.dumps(board))
    rc = R.main(["--metrics", str(tmp / "drift_board.json"), "--results", str(tmp / "R.md"),
                 "--standings", str(tmp / "standings.json")])
    assert rc == 0
    return _results_rows((tmp / "R.md").read_text())


def _with_new_revision(board: dict, model: str, acc: float, gh="9f2d3f377cfa", t="2026-12-05T00:00:00Z"):
    b = copy.deepcopy(board)
    p = dict(b["series"][model][-1])
    p.update(t=t, acc=acc, grader_hash=gh)
    b["series"][model].append(p)
    return b


def test_a_first_point_under_new_grading_is_a_baseline_on_both_surfaces(tmp_path):
    board = json.loads((ROOT / "dashboard/drift_board.json").read_text())
    board = _with_new_revision(board, "openai:gpt-5", 0.9429)
    results = _render_into(tmp_path, board)
    page = _page_rows(tmp_path)
    assert results["GPT-5"] == ("94.2%", "n/a", "baseline")
    assert page["GPT-5"][2] == "n/a" and page["GPT-5"][3] == "baseline"
    _agree(page, results)


def test_a_one_item_move_is_within_noise_on_both_surfaces(tmp_path):
    board = json.loads((ROOT / "dashboard/drift_board.json").read_text())
    last = board["series"]["openai:gpt-5"][-1]
    board = _with_new_revision(board, "openai:gpt-5", round(last["acc"] - 1 / 35, 4),
                               gh=last.get("grader_hash"))
    if board["series"]["openai:gpt-5"][-1]["grader_hash"] is None:
        del board["series"]["openai:gpt-5"][-1]["grader_hash"]
    results = _render_into(tmp_path, board)
    page = _page_rows(tmp_path)
    assert results["GPT-5"][2] == "within noise"
    assert "regressed" not in page["GPT-5"][3]
    _agree(page, results)


def test_standings_from_another_board_are_not_shown(tmp_path):
    board = json.loads((ROOT / "dashboard/drift_board.json").read_text())
    _render_into(tmp_path, board)
    newer = _with_new_revision(board, "openai:gpt-5", 0.5, gh="0123456789ab")
    (tmp_path / "drift_board.json").write_text(json.dumps(newer))   # standings now stale
    page = _page_rows(tmp_path)
    assert all(r[3] == "no verdict" and r[2] == "n/a" for r in page.values() if len(r) == 5), page


def test_missing_standings_show_numbers_without_verdicts(tmp_path):
    shutil.copy(ROOT / "dashboard/drift_board.json", tmp_path / "drift_board.json")
    page = _page_rows(tmp_path)
    assert page and all(r[3] == "no verdict" for r in page.values() if len(r) == 5)


def test_a_capability_delta_never_spans_two_grading_revisions(tmp_path):
    board = json.loads((ROOT / "dashboard/drift_board.json").read_text())
    board = _with_new_revision(board, "openai:gpt-5", 0.9429)
    p = board["series"]["openai:gpt-5"][-1]
    p["by_kind"] = {k: 0.0 for k in (p.get("by_kind") or {"arithmetic": 1.0})}
    _render_into(tmp_path, board)
    page = _page_rows(tmp_path, "kind:arithmetic")
    assert page["GPT-5"][2] == "n/a" and page["GPT-5"][3] == "baseline", page["GPT-5"]
    # and no capability move is ever painted as good or bad news
    assert not any("regressed" in r[3] or "improved" in r[3] for r in page.values() if len(r) == 5)
