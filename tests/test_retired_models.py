"""A model id the provider withdrew is retired, not dark.

OpenAI withdrew gpt-5, gpt-5-mini and gpt-5-nano; by 2026-12-17 every call to
them came back 404 "has been deprecated". Probing them only adds dead calls to
every run, and the board should say what happened rather than show them as
paused for credit or quietly stale.
"""
from modeldrift import run as R
from modeldrift.board import statuses_from_series
from modeldrift.providers import Model, load_registry
from modeldrift.report import regressions, results_md


def pt(day, acc=0.9):
    return {"t": f"2026-12-{day:02d}T08:17:00Z", "acc": acc, "reliability": 1.0, "graded": 35}


def test_withdrawn_openai_models_are_retired_in_the_registry():
    reg = {m.id: m for m in load_registry()}
    for pid in ("openai:gpt-5", "openai:gpt-5-mini", "openai:gpt-5-nano"):
        assert reg[pid].retired, pid
    assert not reg["openai:gpt-4o-mini"].retired


def test_a_retired_model_is_never_available(monkeypatch):
    monkeypatch.setenv("K", "test-key")
    assert Model("a", "A", "openai", "a", "K").available
    assert not Model("a", "A", "openai", "a", "K", retired="2026-12-17").available


def test_board_shows_retired_with_last_number_and_no_delta():
    reg = [{"id": "a", "label": "A", "funding": "prepaid", "retired": "2026-12-17"},
           {"id": "b", "label": "B", "funding": "prepaid"}]
    series = {"a": [pt(10), pt(11, 0.8)], "b": [pt(10), pt(16)]}
    a, b = statuses_from_series(series, reg)
    assert a.verdict == "retired" and a.delta is None and a.latest == 0.8
    assert b.verdict == "unchanged"
    assert regressions([a, b]) == []
    assert "⏹ retired by provider (last run 2026-12-11)" in results_md([a, b])


def test_a_retired_model_does_not_set_the_boards_today():
    # If a retired model were newest, every live prepaid model would read as paused.
    reg = [{"id": "a", "label": "A", "funding": "prepaid", "retired": "2026-12-17"},
           {"id": "b", "label": "B", "funding": "prepaid"}]
    series = {"a": [pt(10), pt(18)], "b": [pt(10), pt(16)]}
    assert statuses_from_series(series, reg)[1].verdict == "unchanged"


def test_probe_skips_retired_models(monkeypatch, tmp_path, capsys):
    ms = [Model("r1", "Gone", "openai", "r1", "OPENAI_API_KEY", retired="2026-12-17"),
          Model("c1", "Live", "openai", "c1", "OPENAI_API_KEY")]
    probed = []
    monkeypatch.setattr(R, "load_registry", lambda *_a, **_k: ms)

    def probe(m, runs):
        probed.append(m.id)
        return {"metrics": {"faithfulness": 1.0, "graded_total": 35},
                "_latency_ms": None, "_out_chars": None, "_acc_spread": 0.0,
                "_errors": 0, "_first_error": None}
    monkeypatch.setattr(R, "probe_repeated", probe)
    monkeypatch.setattr(R, "per_kind", lambda r: {})
    monkeypatch.setattr(R, "update_metrics_file", lambda *a, **k: None)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    for k in ("DATABASE_URL", "EVAL_HISTORY_WRITE_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("sys.argv", ["run", "--metrics", str(tmp_path / "m.json"),
                                     "--narrative", str(tmp_path / "n.json")])
    assert R.main() == 0
    assert probed == ["c1"]
    assert "1 retired by the provider (Gone)" in capsys.readouterr().out
