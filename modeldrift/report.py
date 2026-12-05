"""After a probe, read the stored history and report — but only *raise the alarm*
when something actually moved.

The discipline here is the same one the tracker is about: signal, not noise. Every
run updates `RESULTS.md` (the standings, committed to the repo). But an alert — a
GitHub issue, a ready-to-post writeup — is produced *only when a model regressed
against its previous run*. A daily "nothing changed" post is spam; the post worth
making is "Claude dropped 8 points", and this writes exactly that, only then.

Note the resolution limit this implies. Accuracy is graded_pass/graded_total and a
truncated call leaves the *denominator* rather than counting as wrong, so the smallest
measurable movement is 100/graded_total — about 2.9 points when all 35 tasks grade, and
coarser when they do not. It is not a constant, which is the trap: the board once showed
a model at -1.0 pts, and one point is not even a whole question. That delta was the
denominator moving, not the model. `min_detectable_change` computes the floor per run and
`results_md` prints it beside the delta, flagging any movement that falls beneath it.

Reads eval-history (no key needed). The per-model verdict is eval-history's own
`latest-comparison` — this doesn't recompute regressions, it asks the store that
already knows.
"""
from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import List, Optional

from .policy import REL_FLOOR

from .providers import load_registry
from .suite import SUITE_VERSION


@dataclass
class ModelStatus:
    id: str
    label: str
    latest: Optional[float]      # latest accuracy, or None if no runs
    delta: Optional[float]       # vs previous run
    verdict: str                 # regressed | improved | unchanged | baseline | no-data
    when: Optional[str]
    graded: Optional[int] = None  # calls actually graded in the latest run; sets the floor

    # THE LATEST RAW OBSERVATION, qualifying or not. The fields above are the
    # floored view: `latest` is the newest accuracy that CLEARED REL_FLOOR, so
    # on an outage they deliberately report a stale-but-honest number. That is
    # the fix for publishing a provider's bad morning as a regression.
    #
    # Reporting only that view has the opposite failure: the collapse becomes
    # invisible, and a reader cannot tell a stable model from an unreachable
    # one. So the raw point travels alongside its floored standing, and
    # `observed_qualified` says which of the two the reader is looking at.
    # Populated ONLY by board.statuses_from_series, the one function that sees
    # the series before and after the floor.
    observed_when: Optional[str] = None

    # The model's OWN run-to-run spread, in points, from its recent history.
    # Distinct from `graded`, which sets the arithmetic floor. See noise_floor.
    # Populated only by board.statuses_from_series, like observed_when.
    noise_pts: Optional[float] = None
    observed_acc: Optional[float] = None
    observed_reliability: Optional[float] = None
    observed_spread: Optional[float] = None
    observed_qualified: Optional[bool] = None


def _get(url: str):
    try:
        with urllib.request.urlopen(url, timeout=90) as r:
            return json.loads(r.read().decode())
    except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError):
        return None


def is_archive(api: str) -> bool:
    """eval-history's hosted instance is retired; its reads live as static files.

    The archive mirrors the API paths with a `.json` suffix and has no query
    string, so `/runs?name=...` has to become a filter over `runs.json` here.
    """
    u = api.rstrip("/")
    return u.endswith(".json") or "/eval-history" in u


_ARCHIVE_RUNS: dict = {}


def runs_for(api: str, name: str, limit: int = 2):
    """Newest-first runs for one suite, from a live deployment or the archive."""
    from urllib.parse import quote
    if not is_archive(api):
        return _get(f"{api.rstrip('/')}/runs?name={quote(name)}&limit={limit}") or []
    base = api.rstrip("/")
    if base.endswith("/runs.json"):
        base = base[: -len("/runs.json")]
    if base not in _ARCHIVE_RUNS:
        _ARCHIVE_RUNS[base] = _get(f"{base}/runs.json") or []
    rows = [r for r in _ARCHIVE_RUNS[base] if r.get("name") == name]
    rows.sort(key=lambda r: r.get("created_at", ""), reverse=True)
    return rows[:limit]


NOISE_WINDOW = 10


def noise_floor(spreads: "list[Optional[float]]") -> Optional[float]:
    """The model's own run-to-run spread, in points, as a MEDIAN of recent runs.

    This is the number the resolution floor is not. min_detectable_change asks
    what the smallest difference ONE run can print is, given its denominator:
    pure arithmetic, about 2.86 points on 35 graded calls. It says nothing about
    how far the SAME model moves between runs of the identical frozen suite.

    Measured 2026-09-23, three probes of grok-4.3 half an hour apart: the spread
    was 8.57 points while the arithmetic floor was 2.94. A 4.30 point "drop" was
    drafted as a regression and published nowhere only because a human asked for
    a confirming run. Across the board, 10 of 20 models have a recorded spread
    larger than the arithmetic floor.

    MEDIAN, not max. grok-4.5's worst recorded spread is 91.43 points, which is
    an outage signature rather than sampling; its median is 1.43. Taking the max
    would suppress every finding on any model that ever had a bad morning.

    Returns None when no run has recorded a spread, in which case callers fall
    back to the arithmetic floor alone.
    """
    import statistics
    vals = [s for s in spreads[-NOISE_WINDOW:] if s is not None]
    if not vals:
        return None
    return round(statistics.median(vals) * 100, 3)


#: A pooled estimate needs more than one day's worth of runs to mean anything. Six is
#: two days at the usual three runs; below that, fall back and let the median decide.
MIN_POOLED_RUNS = 6


def pooled_noise_floor(points: "Sequence[dict]") -> Optional[float]:
    """The model's spread estimated from INDIVIDUAL RUNS, not from daily spreads.

    WHY THIS EXISTS. noise_floor takes a median of per-day spreads, and each of those
    spreads is itself computed from three runs. Three runs does not estimate this
    quantity. Measured on xai:grok-4-fast four days apart: 2.86 points on 2026-09-29
    and 8.58 on 2026-10-03, same model, same frozen suite. A median of such estimates
    inherits their instability and, on the days a model is actually unstable, comes in
    low. Across 937 trusted model-days the day's own spread exceeded the median floor
    21% of the time, concentrated in exactly the models that generate drafts.

    The runs are already on disk. Every point carries `runs` and `fails_runs`, so each
    run's accuracy is recoverable as (graded - len(fails)) / graded. Ten days is thirty
    samples instead of ten medians-of-three, at no additional cost in API calls.

    A 5 to 95 BAND, not the range. max(runs) - min(runs) grows with sample size by
    construction, so comparing a 30-sample range against a 3-sample one would credit
    the estimator for nothing but a bigger n. A quantile band estimates the width of
    the distribution and is stable as n grows.

    This does NOT replace noise_floor. board.py takes the max of both, so the floor can
    only ever rise. Backtested over 937 trusted model-days: 69 draft-days become 47,
    22 suppressed, and ZERO newly drafted. Both grok-4-fast drafts that prompted this,
    PR #83 at 8.57 and #90 at 5.71, are blocked by bands of 11.43 and 8.57.
    """
    import statistics
    runs: list[float] = []
    for p in list(points)[-NOISE_WINDOW:]:
        graded = p.get("graded")
        fails_runs = p.get("fails_runs")
        if not graded or not fails_runs:
            continue
        runs.extend((graded - len(f)) / graded * 100 for f in fails_runs)
    if len(runs) < MIN_POOLED_RUNS:
        return None
    q = statistics.quantiles(sorted(runs), n=100, method="inclusive")
    return round(q[94] - q[4], 3)


def reportable_threshold(graded: Optional[int],
                         noise_pts: Optional[float] = None) -> Optional[float]:
    """How large a move has to be before it is worth reporting, in points.

    A move must clear BOTH floors: the arithmetic one, below which the run
    could not have resolved it at all, and the model's own measured spread,
    below which it is not distinguishable from taking the sample again.
    """
    floor = min_detectable_change(graded)
    if floor is None:
        return noise_pts
    if noise_pts is None:
        return floor
    return max(floor, noise_pts)


# The board stores `acc` rounded to 4 decimal places, so a move never arrives as an
# exact fraction. 31/35 and 32/35 are stored 0.8857 and 0.9143, whose difference is
# 0.0286, or 2.860 points against an exact floor of 2.857142. That is why the floor
# test cannot be a comparison of points at full precision.
ACC_DECIMALS = 4
# Half a stored unit on each of two values, expressed in points: 2 * 0.5e-4 * 100.
POINT_TOLERANCE = 10.0 ** (2 - ACC_DECIMALS)


def clears_floor(move_pts: float, floor: Optional[float]) -> bool:
    """Whether a move is big enough to report. It must EXCEED the floor, not reach it.

    The floor is the smallest move the run could possibly print, so a move equal to it
    carries no information. On 35 graded calls that is one single item flipping: 1/35
    is 2.857 points and so is the arithmetic floor. The old test was
    `move_pts < floor`, which admitted them. Three drafts on 2026-09-28 (Opus 4.8,
    GPT-OSS 20B, Gemini 3.5 Flash) were each one item moving, each published under the
    claim that the move was "larger than this run could print by accident".

    Two rounding traps, and the second is why this counts items instead of points.

    Full-precision fractions disagree with the floor in the last bits: 32/35 - 31/35
    is 2.857142857142858 against a floor of 2.857142857142857, which a bare `>` admits,
    while 30/35 - 29/35 is 2.857142857142847, which it rejects. Same physical event,
    opposite verdicts, decided by float noise.

    Worse, the board rounds `acc` to 4 dp before anyone subtracts, which inflates a
    one-item move to 2.860 and floats it a full 0.003 above the floor. So the margin
    has to be the storage precision, not float epsilon: POINT_TOLERANCE is half a
    stored unit on each of the two accuracies, in points.

    Counting graded items instead was tried and rejected. It looks exact, but `graded`
    VARIES between runs (see min_detectable_change: a run that grades 33 of 35 has a
    coarser floor than one grading 35), so a real move is not a whole number of items.
    Grok 4.3's retired regression was 4.28 points on 34 graded, which is 1.46 items;
    an item-count rule suppresses it, and that move was real enough to need a
    confirming run to retire it.
    """
    if floor is None:
        return True
    return move_pts > floor + POINT_TOLERANCE


def min_detectable_change(graded: Optional[int]) -> Optional[float]:
    """Smallest movement this run could possibly show, in points.

    Accuracy is graded_pass/graded_total, and a truncated call leaves the denominator
    rather than counting as wrong (see run.probe). So the floor is 100/graded_total, and
    it is *not* a constant: a run that grades 33 of 35 has a coarser floor than one that
    grades all 35. Any delta smaller than this is the denominator moving, not the model.

    Returns None when the run predates graded_total being emitted.
    """
    if not graded:
        return None
    return 100.0 / graded


def status_for(api: str, model) -> ModelStatus:
    runs = runs_for(api, model.id, limit=2)
    if not runs:
        return ModelStatus(model.id, model.label, None, None, "no-data", None, None)
    latest = runs[0]
    acc = latest["faithfulness"]
    when = (latest.get("created_at") or "")[:10]
    graded = latest.get("graded_total")
    graded = int(graded) if graded else None
    if len(runs) < 2:
        return ModelStatus(model.id, model.label, acc, None, "baseline", when, graded)
    delta = round(acc - runs[1]["faithfulness"], 4)
    verdict = "regressed" if delta < -1e-9 else "improved" if delta > 1e-9 else "unchanged"
    return ModelStatus(model.id, model.label, acc, delta, verdict, when, graded)


def gather(api: str, registry: Optional[str] = None) -> List[ModelStatus]:
    return [status_for(api, m) for m in load_registry(registry)]


def fill_graded_from_metrics(statuses: List[ModelStatus], metrics: dict) -> None:
    """Join the accuracy denominator from the committed rows.

    run.py posts graded_total to eval-history, but eval-history's schema has no
    such column — it is dropped on write, `status_for` always got None back, and
    every published Min-detectable cell printed "—": the floor was structurally
    unpublishable from any stored artifact. The committed metrics file is its
    real home now (each point carries `graded`), so take the denominator from
    the model's newest stored point — written by the same probe run this report
    reads — and the column fills in as points carry it. Points that predate the
    field leave the status untouched, and the cell keeps printing "—"; visible
    absence, never a guessed constant.
    """
    series = (metrics or {}).get("series") or {}
    for s in statuses:
        pts = series.get(s.id)
        g = pts[-1].get("graded") if pts else None
        if s.graded is None and g:
            s.graded = int(g)


def pct1(fraction: float) -> str:
    """A fraction as a percentage to one decimal, TRUNCATED, never rounded up.

    82.857% prints as 82.8%, not 82.9%. The narrative already truncated; the
    standings table and the dashboard rounded, so the same score read higher in
    the table than in the prose beside it. The epsilon absorbs binary floating
    point (0.58 * 100 is 57.99999999999999) without reaching the next tenth from
    a value genuinely below it.
    """
    return f"{math.floor(fraction * 1000 + 1e-6) / 10:.1f}"


def pts1(delta: float) -> str:
    """A signed move in points to one decimal, truncated toward zero."""
    v = math.floor(abs(delta) * 1000 + 1e-6) / 10
    sign = "-" if delta < 0 and v else "+"
    return f"{sign}{v:.1f}"


def _trunc1(v: float) -> str:
    """A non-negative number to one decimal, truncated."""
    return f"{math.floor(v * 10 + 1e-6) / 10:.1f}"


def below_floor(delta: Optional[float], floor: Optional[float]) -> bool:
    """Whether a nonzero move is smaller than the arithmetic floor.

    Compared with the board's storage tolerance, the same margin clears_floor uses,
    so a one-item move flags (or not) the same way whether it was stored as
    -0.0286 or -0.0285.
    """
    if floor is None or delta is None:
        return False
    move = abs(delta) * 100
    return 1e-9 < move < floor - POINT_TOLERANCE


def display_verdict(s: ModelStatus) -> str:
    """The verdict the PUBLIC table prints.

    The raw verdict calls any drop "regressed", including one item flipping inside
    the model's own run-to-run spread, which is exactly the move regressions() and
    the findings gate refuse to report. The table printed those in red anyway, so
    four single-item moves sat under "regressed" while no alert fired. A move that
    does not clear the reportable threshold is shown as "within noise".
    """
    if s.verdict in ("regressed", "improved") and s.delta is not None:
        if not clears_floor(abs(s.delta) * 100, reportable_threshold(s.graded, s.noise_pts)):
            return "within noise"
    return s.verdict


def results_md(statuses: List[ModelStatus]) -> str:
    icon = {"regressed": "🔴", "improved": "🟢", "unchanged": "⚪", "baseline": "🔵",
            "no-data": "⚫", "within noise": "⚪"}
    rows = []
    for s in statuses:
        if s.latest is None:
            rows.append(f"| {s.label} | n/a | n/a | n/a | ⚫ no runs yet |")
            continue
        d = "n/a" if s.delta is None else f"{pts1(s.delta)} pts"
        floor = min_detectable_change(s.graded)
        # Print the floor beside the delta so a movement smaller than one question cannot
        # be read as a result. Flag it explicitly when the delta is under the floor: that
        # is the denominator moving, not the model.
        # Truncated like every other number in the table: 100/35 = 2.857 prints
        # as 2.8, never rounded up to 2.9.
        if floor is None:
            f_txt = "n/a"
        elif below_floor(s.delta, floor):
            f_txt = f"±{_trunc1(floor)} ⚠ below floor"
        else:
            f_txt = f"±{_trunc1(floor)}"
        v = display_verdict(s)
        rows.append(
            f"| {s.label} | {pct1(s.latest)}% | {d} | {f_txt} | {icon[v]} {v} |"
        )
    return (
        f"# Latest standings, suite `{SUITE_VERSION}`\n\n"
        "_Auto-generated after each scheduled probe. Live chart: "
        "[egnaro9.github.io/model-drift](https://egnaro9.github.io/model-drift/)._\n\n"
        "Percentages are truncated to one decimal, never rounded up. A move that does not "
        "clear the model's reportable threshold (the larger of the arithmetic floor and its "
        "own recent run-to-run spread) is shown as *within noise*, not as a regression.\n\n"
        "**Min detectable** is the smallest movement a run could show: `100 / graded calls`. "
        "Accuracy is scored over graded calls only (a truncated call leaves the denominator "
        "rather than counting as wrong), so the floor is not a constant, and a delta beneath "
        "it is the denominator moving, not the model.\n\n"
        f"**Reliability floor** is {REL_FLOOR}: accuracy from runs below it "
        "is not scored, because a rate limit or outage makes a call absent "
        "rather than wrong. The disqualified run stays visible as a "
        "reliability event.\n\n"
        "| Model | Accuracy | Δ vs previous | Min detectable | Status |\n"
        "| --- | --- | --- | --- | --- |\n"
        + "\n".join(rows) + "\n"
    )


def regressions(statuses: List[ModelStatus]) -> List[ModelStatus]:
    """Run-over-run drops that clear the model's own noise floor.

    A verdict of "regressed" only means the latest score is lower than the
    previous one. That includes a one-item flip, and it includes a drop that
    sits inside the same model's recent repeat-run spread. findings.py already
    refused to draft those as writeups. This gate uses the same test so GitHub
    issues and auto-logged field notes follow it too.
    """
    out: List[ModelStatus] = []
    for s in statuses:
        if s.verdict != "regressed" or s.delta is None:
            continue
        floor = reportable_threshold(s.graded, s.noise_pts)
        if not clears_floor(abs(s.delta) * 100, floor):
            continue
        out.append(s)
    return out


def new_regressions(statuses: List[ModelStatus], series: Optional[dict] = None,
                    run_stamp: Optional[str] = None) -> List[ModelStatus]:
    """regressions() that THIS run produced, and nothing else.

    A regression is news exactly once: on the run that wrote the trusted point
    that regressed. So a model qualifies only when its newest stored point carries
    this run's stamp (the run actually added a point for it) and that point
    cleared the reliability floor (so it IS the point the standing is computed
    from). A model that went dark, a manual re-run, or a run that crashed before
    writing all leave the newest point as it was and alert on nothing. Without a
    run stamp nothing is new: standings are still rendered, alerts are not.
    """
    if not run_stamp or series is None:
        return []
    out = []
    for s in regressions(statuses):
        raw = series.get(s.id) or []
        if raw and raw[-1].get("t") == run_stamp and s.observed_qualified is True:
            out.append(s)
    return out


def event_key(s: ModelStatus, series: dict) -> str:
    """The identity of one regression event: the model and the stamp of the point
    that regressed. Issues carry it as a marker, so a closed issue still counts."""
    raw = series.get(s.id) or []
    return f"{s.id}@{raw[-1].get('t') if raw else s.when}"


def standings_payload(statuses: List[ModelStatus], board_t: Optional[str] = None) -> dict:
    """The accuracy standings exactly as RESULTS.md states them, as data for the
    dashboard. The page renders these verdicts instead of computing its own, so
    the two public surfaces cannot disagree: the floors, the reliability gate and
    the grading-revision baseline are decided once, here."""
    rows = []
    for s in statuses:
        floor = min_detectable_change(s.graded)
        rows.append({
            "id": s.id, "label": s.label, "when": s.when,
            "acc": s.latest, "acc_text": None if s.latest is None else f"{pct1(s.latest)}%",
            "delta": s.delta, "delta_text": None if s.delta is None else f"{pts1(s.delta)} pts",
            "verdict": display_verdict(s) if s.latest is not None else "no-data",
            "floor_text": None if floor is None else f"±{_trunc1(floor)}",
        })
    # board_t is the newest stamp on the board these rows came from. The page
    # shows these verdicts only when its own copy of the board has the same
    # newest stamp, so a cached or half-deployed pair never mixes two runs.
    return {"suite_version": SUITE_VERSION, "source": "dashboard/drift_board.json",
            "board_t": board_t, "rows": rows}


def board_newest_t(series: dict) -> Optional[str]:
    ts = [p.get("t") for pts in (series or {}).values() for p in (pts or [])
          if isinstance(p, dict) and isinstance(p.get("t"), str)]
    return max(ts) if ts else None


def standings_json(statuses: List[ModelStatus], board_t: Optional[str] = None) -> str:
    return json.dumps(standings_payload(statuses, board_t), indent=1, ensure_ascii=False) + "\n"


def alert_issue_for(s: ModelStatus, key: str) -> tuple[str, str]:
    """(title, body) for ONE model's regression event. One issue per model and
    event, so a second model regressing the same day is its own issue rather
    than a retitled duplicate of the first, and the hidden marker lets the
    workflow find the event among closed issues too."""
    title = f"Drift: {s.label} regressed {pts1(s.delta)} pts ({s.when})"
    body = "\n".join([
        "A scheduled probe found a regression against the previous run that clears "
        "the model's reportable threshold:\n",
        f"- **{s.label}**: {pts1(s.delta)} pts, now {pct1(s.latest)}%",
        "\nChart: https://egnaro9.github.io/model-drift/ · A draft writeup is attached "
        "to the workflow run. Post it if it's worth saying.",
        f"\n<!-- model-drift-event: {key} -->",
    ])
    return title, body


def alert_issue(regs: List[ModelStatus]) -> tuple[str, str]:
    """(title, body) for a GitHub issue — the automatic 'go look' trigger."""
    worst = min(regs, key=lambda s: s.delta)
    title = f"Drift: {len(regs)} model(s) regressed: {worst.label} {pts1(worst.delta)} pts"
    body = ["A scheduled probe found a regression against the previous run:\n"]
    for s in regs:
        body.append(f"- **{s.label}**: {pts1(s.delta)} pts → now {pct1(s.latest)}%")
    body.append("\nChart: https://egnaro9.github.io/model-drift/ · A draft writeup is attached to the "
                "workflow run. Post it if it's worth saying.")
    return title, "\n".join(body)


def social_draft(regs: List[ModelStatus], all_statuses: List[ModelStatus]) -> str:
    """A ready-to-post writeup — you publish it, on news, by hand."""
    worst = min(regs, key=lambda s: s.delta)
    tracked = [s for s in all_statuses if s.latest is not None]
    lines = [
        f"Caught an LLM regression this week with my public drift tracker.\n",
        f"**{worst.label}** dropped **{pts1(worst.delta)} points** on a frozen, "
        "deterministically-graded suite: same questions, same grader, so it is the model "
        "that moved, not the test. The move clears both the arithmetic floor and the "
        "model's own run-to-run spread.\n",
    ]
    if len(regs) > 1:
        lines.append("Also down: " + ", ".join(f"{s.label} ({pts1(s.delta)})" for s in regs if s is not worst) + ".\n")
    lines += [
        "Providers ship silent updates; a prompt that worked can quietly get worse with no error. "
        "So I run a fixed suite against the live models daily and keep every score.\n",
        "Live chart + how it works: https://egnaro9.github.io/model-drift/",
        "Code (suite, graders, runner): https://github.com/egnaro9/model-drift",
        "",
        "#LLM #AIEngineering #Evals",
    ]
    return "\n".join(lines)


class NotesCorrupt(Exception):
    """dashboard/notes.json exists but is not a list of notes. Never overwritten."""


def append_stub_note(path: str, regs: List[ModelStatus], today: str) -> bool:
    """Log a stub Field Note when a regression fires, so the moment is captured
    automatically — a human writes the prose later. Automate the capture, not the
    story. Returns True if a new note was written (False if today's already logged)."""
    from pathlib import Path
    worst = min(regs, key=lambda s: s.delta if s.delta is not None else 0.0)
    # WHICH runs this regression compares. A model whose newer runs all fail the
    # reliability floor keeps the same floored standing, so the same comparison
    # re-derives every day. The calendar is not the identity of the event; the
    # runs are. Gemini 3.1 Pro -17.2 pts was logged 19 times before this.
    run_key = sorted(f"{s.id}@{s.when}" for s in regs)
    stub = {
        "date": today,
        "run_key": run_key,
        "title": f"Regression: {worst.label} {pts1(worst.delta)} pts",
        "metric": "accuracy",
        "models": [s.id for s in regs],
        "summary": (f"{len(regs)} model(s) regressed against the previous run; worst was "
                    f"{worst.label} at {pts1(worst.delta)} pts. Auto-logged; "
                    "confirm it's real before writing it up."),
        "body": [{"p": "Auto-logged when the scheduled probe flagged a run-over-run "
                       "regression. Before this becomes a post, check the run log and the "
                       "Reliability metric: a rate limit or provider outage can look exactly "
                       "like a regression. If it holds up, the written explanation goes here."}],
        "stub": True,
    }
    p = Path(path)
    try:
        notes = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        notes = []
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        # Never reset: resetting replaced every hand-written note with one stub,
        # and the scheduled job committed it.
        raise NotesCorrupt(f"{path}: {type(e).__name__}: {e}") from None
    if not isinstance(notes, list) or not all(isinstance(n, dict) for n in notes):
        raise NotesCorrupt(f"{path}: not a list of note objects")
    if notes and notes[0].get("stub") and notes[0].get("date") == today:
        return False   # newest-first; don't double-log the same day
    if any(n.get("stub") and n.get("run_key") == run_key for n in notes):
        return False   # same runs compared: a frozen standing, not a new event
    notes.insert(0, stub)
    from .fsutil import atomic_write_text
    atomic_write_text(p, json.dumps(notes, indent=2, ensure_ascii=False) + "\n")
    return True


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    import os
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--api", default=os.environ.get("EVAL_HISTORY_API", "https://erikhill.dev/eval-history"),
                   help="unused by the offline standings; kept for compatibility")
    p.add_argument("--results", default="RESULTS.md")
    p.add_argument("--standings", default="dashboard/standings.json",
                   help="the same standings as data, for the dashboard")
    p.add_argument("--metrics", default="dashboard/drift_board.json",
                   help="committed time-series file: the authority for every number")
    p.add_argument("--run-stamp", default=None,
                   help="the stamp of the probe run that just finished (run.py prints it "
                        "as `stamp=` to $GITHUB_OUTPUT). Only points with this stamp can "
                        "raise an alert; without it, standings are rendered and nothing alerts")
    p.add_argument("--alert-dir", default=None,
                   help="write one issue (title, blank line, body) per new regression here")
    p.add_argument("--draft", default=None, help="write a social draft here if any regression")
    p.add_argument("--notes", default=None, help="append a stub Field Note here on a regression")
    args = p.parse_args(argv)

    # The committed rows are the authority for what gets published. board.statuses_from_series
    # is the single implementation of the reliability floor and the grading-revision baseline;
    # report renders what it returns. Imported here: board imports this module.
    from .board import statuses_from_series
    from .fsutil import atomic_write_text
    from .run import BoardCorrupt, load_board
    from pathlib import Path
    if not Path(args.metrics).exists():
        raise SystemExit(f"report: {args.metrics} does not exist; it carries the reliability "
                         f"the trust floor needs, so the standings cannot be rendered without it")
    try:
        # The same validation the probe applies before it writes. A board the probe
        # refused is refused here too, and nothing is rendered, alerted or committed
        # from it.
        metrics = load_board(args.metrics)
    except BoardCorrupt as e:
        print(f"REFUSED: {e}\n  Nothing was rendered or published from this board.")
        return 2
    registry = [{"id": m.id, "label": m.label} for m in load_registry()]
    series = metrics.get("series") or {}
    statuses = statuses_from_series(series, registry)
    atomic_write_text(args.results, results_md(statuses))
    atomic_write_text(args.standings, standings_json(statuses, board_newest_t(series)))
    print(f"wrote {args.results} and {args.standings}")

    regs = new_regressions(statuses, series, args.run_stamp)
    if not args.run_stamp:
        print("no --run-stamp: standings only, no alert can fire")
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a") as fh:
            fh.write(f"regressed={'true' if regs else 'false'}\n")

    if regs:
        print(f"⚠ {len(regs)} new regression(s): writing one alert per model, and a draft")
        if args.alert_dir:
            d = Path(args.alert_dir)
            d.mkdir(parents=True, exist_ok=True)
            for i, s in enumerate(regs):
                title, body = alert_issue_for(s, event_key(s, series))
                (d / f"{i:02d}.md").write_text(title + "\n\n" + body + "\n", encoding="utf-8")
        if args.draft:
            with open(args.draft, "w", encoding="utf-8") as fh:
                fh.write(social_draft(regs, statuses))
        if args.notes:
            from datetime import datetime, timezone
            today = datetime.now(timezone.utc).date().isoformat()
            try:
                if append_stub_note(args.notes, regs, today):
                    print(f"logged a stub Field Note to {args.notes}")
            except NotesCorrupt as e:
                # The standings above are still right and still get committed; the
                # notes file is left exactly as it was, and the log says why.
                print(f"::error::notes not updated, the file was left untouched: {e}")
    else:
        print("no new regressions: standings updated, no alert (news, not schedule)")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
