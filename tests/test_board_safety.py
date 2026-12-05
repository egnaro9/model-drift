"""The committed board: never silently reset, never torn, never trimmed."""
import json
import os

import pytest

from modeldrift import run as R
from modeldrift.providers import Model

STABLE = Model("mock:stable", "Mock", "mock", "mock", "NONE")

CORRUPT = {
    "truncated JSON": '{"series": {"mock:stable": [',
    "series is a list": '{"series": []}',
    "points not a list": '{"series": {"mock:stable": {"t": "x"}}}',
    "string accuracy": '{"series": {"mock:stable": [{"t": "2026-01-01T00:00:00Z", "acc": "N/A"}]}}',
    "null accuracy": '{"series": {"mock:stable": [{"t": "2026-01-01T00:00:00Z", "acc": null}]}}',
    "NaN accuracy": '{"series": {"mock:stable": [{"t": "2026-01-01T00:00:00Z", "acc": NaN}]}}',
    "accuracy above 1": '{"series": {"mock:stable": [{"t": "2026-01-01T00:00:00Z", "acc": 7}]}}',
    "missing t": '{"series": {"mock:stable": [{"acc": 0.5}]}}',
    "top level list": '[]',
    "negative latency": '{"series": {"mock:stable": [{"t": "2026-01-01T00:00:00Z", "acc": 1.0, "latency_ms": -3}]}}',
}


@pytest.mark.parametrize("name", sorted(CORRUPT))
def test_a_corrupt_board_is_refused_and_left_untouched(name, tmp_path):
    board = tmp_path / "board.json"
    board.write_text(CORRUPT[name])
    before = board.read_bytes()
    r = R.probe(STABLE)
    with pytest.raises(Exception) as e:
        R.update_metrics_file(str(board), [r], "2026-07-18T00:00:00Z")
    assert type(e.value).__name__ == "BoardCorrupt"
    assert board.read_bytes() == before


def test_main_refuses_a_corrupt_board_before_probing(tmp_path, monkeypatch):
    board = tmp_path / "board.json"
    board.write_text(CORRUPT["truncated JSON"])
    before = board.read_bytes()
    probed = []
    monkeypatch.setattr(R, "probe_repeated", lambda m, runs=3: probed.append(m))
    rc = R.main(["--metrics", str(board), "--narrative", str(tmp_path / "n.json")])
    assert rc == 2 and probed == []
    assert board.read_bytes() == before


def test_a_crash_during_the_write_leaves_the_previous_board(tmp_path, monkeypatch):
    board = tmp_path / "board.json"
    r = R.probe(STABLE)
    R.update_metrics_file(str(board), [r], "2026-07-18T00:00:00Z")
    before = board.read_bytes()

    def boom(*a, **k):
        raise OSError("killed mid-write")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        R.update_metrics_file(str(board), [r], "2026-07-19T00:00:00Z")
    assert board.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["board.json"]   # no temp left


def test_history_is_never_trimmed(tmp_path):
    board = tmp_path / "board.json"
    r = R.probe(STABLE)
    pts = [{"t": f"2026-01-01T{i // 60:02d}:{i % 60:02d}:00Z", "acc": 1.0, "reliability": 1.0,
            "latency_ms": 1.0} for i in range(150)]
    board.write_text(json.dumps({"series": {"mock:stable": pts}}))
    R.update_metrics_file(str(board), [r], "2026-07-18T00:00:00Z")
    kept = json.loads(board.read_text())["series"]["mock:stable"]
    assert len(kept) == 151 and kept[0] == pts[0]


def test_the_committed_board_passes_validation():
    data = R.load_board("dashboard/drift_board.json")
    assert data["series"]
