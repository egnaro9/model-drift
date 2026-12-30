import json, pathlib
from modeldrift import report
from modeldrift.board import results_md_offline

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_report_main_renders_what_the_offline_rerender_renders(tmp_path, monkeypatch):
    # track.yml publishes RESULTS.md through report.main; ci.yml and rederive check it
    # with results_md_offline over the raw models.json. Both must see the same registry
    # fields (retired, funding), or retired and paused models publish as "unchanged".
    monkeypatch.chdir(ROOT)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    out = tmp_path / "RESULTS.md"
    report.main(["--results", str(out)])
    series = json.loads((ROOT / "dashboard/drift_board.json").read_text())["series"]
    registry = json.loads((ROOT / "modeldrift/models.json").read_text())
    assert out.read_text() == results_md_offline(series, registry)
