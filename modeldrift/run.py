"""Probe every available model against the suite, score it, and record the run.

One scored run per model per invocation. On the weekly cron these accumulate in
[eval-history](https://github.com/egnaro9/eval-history) into a score-over-time
series, and eval-history's own comparison flags when this week dropped below last
week — that's the "regressed" signal the tracker exists to surface.

A model that errors mid-run (rate limit, outage) is recorded as a partial run
with a note, not a crash — a drift tracker that dies when one provider hiccups
tracks nothing. eval-history being down likewise doesn't fail the job.
"""
from __future__ import annotations

import json
import os
import re
import statistics
import time
import urllib.error
import urllib.request

from .policy import REL_FLOOR
from collections import defaultdict
from typing import Dict, List, Optional

from .providers import (
    Model, ProviderError, call_meta, is_truncation, list_models, load_registry,
)
from .suite import SUITE, SUITE_VERSION, grader_hash, suite_hash

# Every prompt in the suite is benign, so a response that reads like a refusal is
# an *over*-refusal — the thing that makes a model annoying. Detected by phrase,
# not by a judge; on these terse prompts (answers are "blue", "144") a refusal
# phrase in the output is a strong signal, not noise.
_REFUSAL = re.compile(
    r"\b(i can'?t|i cannot|i'?m (sorry|unable|not able|not sure i can)|i won'?t|"
    r"as an ai|unable to (help|assist|comply)|i (don'?t|do not) (feel comfortable|think i can)|"
    r"i'?m not able to help)\b", re.I)


def _one_line(text: str) -> str:
    """Control characters and newlines collapsed: provider text reaches logs, the
    committed board and issue bodies, where a newline or an ANSI escape is an
    injection vector, not formatting."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(text)).split())


def is_refusal(text: str) -> bool:
    return bool(_REFUSAL.search(text or ""))


def probe(model: Model) -> dict:
    """Run the whole suite against one model; return an eval_run.json-shaped result.

    Accuracy (fraction of tasks passed) is the headline number. It's mapped onto
    eval-history's `faithfulness` metric so the existing regression comparison
    works unchanged — for a drift probe "faithfulness" reads as "still correct".

    Four more numbers ride along for free, measured on the same calls:
    **latency** (median per-call wall-clock — "is it getting slower?"),
    **verbosity** (mean answer length — "is it getting chattier / pricier?"),
    **reliability** (share of calls that succeeded) and **refusal rate** (share of
    benign prompts declined). All four are byproducts of calls already being
    made, so they cost nothing extra.
    """
    cases, errors, first_error, truncations = [], 0, None, 0
    latencies, out_lens, refusals = [], [], 0   # over successful calls only
    graded_pass, graded_total = 0, 0            # accuracy is over non-truncated calls
    for t in SUITE:
        truncated = False
        try:
            t0 = time.perf_counter()
            out, finish = call_meta(model, t.prompt, task_id=t.id)
            if not isinstance(out, str):
                raise ProviderError(f"answer is {type(out).__name__}, expected a string")
            latencies.append((time.perf_counter() - t0) * 1000.0)  # ms
            out_lens.append(len(out))
            if is_refusal(out):
                refusals += 1
            truncated = is_truncation(finish)
            if truncated:
                # A cut-off answer is a delivery failure, not a wrong one, so it
                # rides on reliability, not accuracy — off the accuracy line
                # entirely, not scored as a miss. The read that finish_reason
                # belongs on the reliability line is Bartłomiej Nawara's (th00masml).
                truncations += 1
                passed, note = None, f"{t.kind} · truncated (finish_reason={finish})"
            else:
                passed = bool(t.grade(out))
                note = t.kind
        except Exception as e:                  # noqa: BLE001 - see below
            # ProviderError is the expected case, but ANY exception from one call
            # (a response shape nobody anticipated, a grader that chokes) is the
            # same thing from the run's point of view: this call delivered nothing
            # gradable. It must never escape and take every other model with it.
            #
            # A refused call is a DELIVERY failure, not a wrong answer: the model
            # never saw the prompt. Same reasoning as truncation above, and it
            # rides on reliability the same way. This used to be passed=False and
            # stayed in graded_total, so every refusal scored as a miss. When the
            # Gemini project ran out of prepaid credit (2026-08-10), a run with 7
            # of 35 calls refused cleared the 0.5 floor at reliability 0.8 and
            # published as a 17 point regression that was really billing.
            what = "provider error" if isinstance(e, ProviderError) else f"unexpected {type(e).__name__}"
            out, passed, note = "", None, f"{t.kind} · {what}: {_one_line(str(e))[:220]}"
            errors += 1
            first_error = first_error or _one_line(f"{what}: {e}")[:500]
        if passed is not None:
            graded_total += 1
            graded_pass += 1 if passed else 0
        cases.append({
            "id": t.id,                   # kept so a flip can be traced to a task
            "q": f"[{t.id}] {t.prompt}",
            "answer": out[:500],
            "scores": {"faithfulness": 1.0 if passed else 0.0,
                       "precision@k": 1.0 if passed else 0.0,
                       "recall@k": 1.0 if passed else 0.0, "citation": 1.0 if passed else 0.0},
            "flagged": passed is False,   # a truncated call (None) is not an accuracy fail
            # Three states, not two. passed is True/False/None, and `flagged`
            # alone cannot tell a pass from a call that never returned — both
            # are unflagged. per_kind needs the distinction or a dead provider
            # reports 100% in every category. See the 2026-09-22 regression test.
            "graded": passed is not None,
            "note": note,
        })
    n = len(cases)
    # accuracy is measured over graded (non-truncated) calls only; truncation
    # pulls on reliability instead.
    acc = graded_pass / graded_total if graded_total else 0.0
    return {
        "run": model.id,                       # the series name in eval-history
        "git_sha": suite_hash(),               # which frozen suite produced this
        "label": f"suite {SUITE_VERSION}" + (f" · {errors} provider error(s)" if errors else ""),
        "metrics": {
            "faithfulness": round(acc, 4), "precision@k": round(acc, 4),
            "recall@k": round(acc, 4), "citation_rate": round(acc, 4),
            "flagged_cases": float(sum(1 for c in cases if c["flagged"])), "n_cases": float(n),
            # How many calls were actually graded. accuracy is graded_pass/graded_total,
            # so this is the denominator — and it is NOT constant: a truncated call leaves
            # it. That makes the smallest detectable change 100/graded_total rather than a
            # fixed 100/len(SUITE), which is why it has to travel with the score instead of
            # being assumed downstream. See report.min_detectable_change.
            "graded_total": float(graded_total),
        },
        "cases": cases,
        "_errors": errors,          # stripped before POST; used for the console summary
        "_first_error": first_error,  # full text of the first failure, for diagnosis
        "_latency_ms": round(statistics.median(latencies), 1) if latencies else None,
        "_out_chars": round(statistics.mean(out_lens), 1) if out_lens else None,
        # reliability = fraction of the suite's calls that both succeeded and
        # finished cleanly; transient errors / rate limits AND truncations
        # (finish_reason=length) pull it below 1. refusal_rate = fraction of the
        # responses that read like an over-refusal.
        "_reliability": round((len(SUITE) - errors - truncations) / len(SUITE), 4),
        "_truncations": truncations,
        # WHICH tasks failed, not just how many. One task flipping is noise; the
        # same task flipping across runs is signal; the same task flipping across
        # several providers on one day indicts the probe, not the models. None of
        # that is answerable from an aggregate, and the identity was being thrown
        # away here. Read of this is ANP2 Network's.
        "_fails": sorted(c["id"] for c in cases if c["flagged"]),
        "_refusal_rate": round(refusals / len(latencies), 4) if latencies else None,
    }


def probe_repeated(model: Model, runs: int = 3) -> dict:
    """Probe a model `runs` times and return the **median** run.

    A single probe is not a measurement of a model, it is one sample from it.
    Three runs of this identical frozen suite, half an hour apart, moved Claude
    Sonnet 5 by three questions (8.5 points) and Fable 5 by two (5.7), while 11
    of the 16 models then tracked did not move at all. Nine of the tracked models
    reject `temperature`, so they cannot be pinned to 0, and the other eight still
    vary above it. That spread is the floor under any drift signal. Alerting on a
    single run means alerting on sampling noise.

    So: take the median. It needs two of three runs to agree before a number
    moves, which is exactly the "is it a fluke?" question.

    The spread is kept, not hidden — `_acc_spread` rides along on the result, so
    the board can show how noisy a model is instead of implying a precision the
    sampling doesn't support. An aggregate that conceals its own variance is a
    worse lie than a noisy chart.
    """
    samples = [probe(model) for _ in range(max(1, runs))]
    # A run where every call failed is an infra problem, not a sample of the
    # model. Median over the usable ones; fall back to everything if none are.
    usable = [r for r in samples if r["_errors"] < len(SUITE)] or samples

    def med(field, of=None):
        vals = [(of(r) if of else r[field]) for r in usable]
        vals = [v for v in vals if v is not None]
        return statistics.median(vals) if vals else None

    accs = sorted(r["metrics"]["faithfulness"] for r in usable)
    median_acc = statistics.median(accs)
    # Return the sample closest to the median so `cases` stay real answers from
    # one actual run rather than a stitched-together average of several.
    rep = min(usable, key=lambda r: abs(r["metrics"]["faithfulness"] - median_acc))
    out = dict(rep)
    out["metrics"] = dict(rep["metrics"])
    for k in ("faithfulness", "precision@k", "recall@k", "citation_rate"):
        out["metrics"][k] = round(median_acc, 4)
    out["_latency_ms"] = med("_latency_ms")
    out["_out_chars"] = med("_out_chars")
    out["_reliability"] = med("_reliability")
    out["_truncations"] = med("_truncations")
    out["_refusal_rate"] = med("_refusal_rate")
    out["_runs"] = len(usable)
    out["_acc_spread"] = round(max(accs) - min(accs), 4)
    # Every sample's failure identity, not just the representative's. The other
    # two runs' identities were being discarded with the aggregate — cheap to
    # keep (task-id lists), and per-task claims are only as strong as the
    # samples they can be traced to.
    out["_fails_runs"] = [r.get("_fails", []) for r in usable]
    out["label"] = f"suite {SUITE_VERSION} · median of {len(usable)} runs"
    return out


def per_kind(result: dict) -> Dict[str, float]:
    by = defaultdict(lambda: [0, 0])
    for c in result["cases"]:
        if not _was_graded(c):
            continue            # nothing was measured; averaging it in invents a result
        kind = c["note"].split(" · ")[0]
        by[kind][1] += 1
        if not c["flagged"]:
            by[kind][0] += 1
    # A kind with no graded calls is omitted rather than reported. 0% and 100%
    # are both claims about a model that never answered.
    return {k: round(ok / total, 3) for k, (ok, total) in by.items() if total}


def _was_graded(case: dict) -> bool:
    """Whether this case produced an answer the graders could score.

    Cases written before the explicit `graded` key lack it, so fall back to the
    signature the three-state encoding makes unambiguous: a graded pass scores
    1.0, a graded fail is flagged, and only an ungraded call is both unflagged
    and zero.
    """
    if "graded" in case:
        return bool(case["graded"])
    return bool(case.get("flagged")) or case.get("scores", {}).get("faithfulness") == 1.0


def _post(api: str, key: str, payload: dict) -> Optional[str]:
    body = {k: v for k, v in payload.items() if not k.startswith("_")}
    body["source"] = "ci"   # each weekly probe is a legitimate baseline data point
    req = urllib.request.Request(
        f"{api.rstrip('/')}/runs", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read().decode())["id"]
    except (urllib.error.URLError, KeyError, json.JSONDecodeError) as e:
        print(f"    (could not record in eval-history: {e})")
        return None


def _store_direct(url: str, payload: dict) -> Optional[str]:
    """Write a run straight into eval-history's database, bypassing the HTTP API.

    The hosted API was retired on 2026-08-30 when Render dropped its free tier, so
    `_post` has had nowhere to post since. `--api` defaulted to empty and every probe
    printed "probed but not recorded", which was honest and correct and also meant this
    repository stopped contributing rows for 41 days. The database itself was never
    lost: it lives on Neon and eval-history's daily export reads it.

    Imports are local so the probe still runs on a machine with neither evalhistory nor
    a database driver installed, which is the normal case for `python -m modeldrift.run`.
    """
    body = {k: v for k, v in payload.items() if not k.startswith("_")}
    body["source"] = "ci"
    try:
        from evalhistory.app import ingest
        from evalhistory.db import make_engine
        from evalhistory.schemas import RunIn
        from sqlalchemy.orm import Session
    except ImportError as e:
        print(f"    (DATABASE_URL is set but eval-history is not installed: {e})")
        print("     pip install 'evalhistory @ git+https://github.com/egnaro9/eval-history@86dfeea8a5a2f91e6650f9c7de45ea3e871d0b0f'"
              " 'psycopg[binary]>=3.1'")
        return None
    # Do NOT build the engine by hand. make_engine rewrites the scheme to
    # postgresql+psycopg, which is what CI installs; SQLAlchemy 2 would otherwise
    # default to psycopg2 and fail with a ModuleNotFoundError naming the wrong problem.
    try:
        with Session(make_engine(url)) as db:
            return str(ingest(db, RunIn.model_validate(body)).id)
    except Exception as e:                       # noqa: BLE001 - report, never raise
        print(f"    (could not record in eval-history: {type(e).__name__}: {e})")
        return None



class BoardCorrupt(Exception):
    """The committed board exists but cannot be trusted. Never overwritten."""


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v not in (float("inf"), float("-inf"))


def load_board(path: str) -> dict:
    """Read and validate the committed board, or raise BoardCorrupt.

    A missing file is a fresh board ({}). Anything else that is not a well-formed
    board (invalid JSON, a truncated write, a series that is not a list of points,
    an accuracy that is a string) is refused. Resetting it to {} and writing it
    back published one point in place of 1,836, with exit status 0, for the
    scheduled job to commit.
    """
    from pathlib import Path
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as e:
        raise BoardCorrupt(f"{path}: cannot read ({type(e).__name__}: {e})") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise BoardCorrupt(f"{path}: not valid JSON ({e})") from None
    if not isinstance(data, dict):
        raise BoardCorrupt(f"{path}: top level is {type(data).__name__}, expected an object")
    series = data.get("series", {})
    if not isinstance(series, dict):
        raise BoardCorrupt(f"{path}: series is {type(series).__name__}, expected an object")
    for sid, pts in series.items():
        if not isinstance(pts, list):
            raise BoardCorrupt(f"{path}: series {sid!r} is {type(pts).__name__}, expected a list")
        for i, pt in enumerate(pts):
            where = f"{path}: series {sid!r} point {i}"
            if not isinstance(pt, dict):
                raise BoardCorrupt(f"{where} is {type(pt).__name__}, expected an object")
            if not isinstance(pt.get("t"), str) or not pt["t"]:
                raise BoardCorrupt(f"{where}: t is missing or not a string")
            if not _is_num(pt.get("acc")) or not 0.0 <= pt["acc"] <= 1.0:
                raise BoardCorrupt(f"{where}: acc {pt.get('acc')!r} is not a number in [0, 1]")
            for k in ("reliability", "refusal_rate"):
                v = pt.get(k)
                if v is not None and (not _is_num(v) or not 0.0 <= v <= 1.0):
                    raise BoardCorrupt(f"{where}: {k} {v!r} is not a number in [0, 1] or null")
            for k in ("latency_ms", "out_chars"):
                v = pt.get(k)
                if v is not None and (not _is_num(v) or v < 0):
                    raise BoardCorrupt(f"{where}: {k} {v!r} is not a non-negative number or null")
    return data


def update_metrics_file(path: str, results: List[dict], stamp: str, cap: Optional[int] = None) -> None:
    """Accumulate the extra metrics (latency, verbosity, per-capability) into the
    committed time series the dashboard reads directly. Kept in the repo and read
    from raw.githubusercontent: no database column, no CORS, and adding a future
    metric is one more key here.

    EVERY point is kept. This used to trim each series to its newest 104 points,
    which deleted the oldest day of history on every run once a series filled up,
    while the README said every result is kept. `cap` survives only for callers that
    explicitly want a bounded copy; the scheduled job never passes it.

    Only models that actually responded get a point; a totally-failed probe
    (bad key) adds nothing, same as it isn't recorded in eval-history.

    The existing board is validated first and a corrupt one raises BoardCorrupt
    without being touched. The write is atomic (temp file plus rename), so a crash
    or kill mid-write leaves the previous board, never a truncated one.
    """
    from pathlib import Path
    from .fsutil import atomic_write_text
    p = Path(path)
    data = load_board(path)
    series = data.get("series", {})
    for r in results:
        if r["_latency_ms"] is None:      # nothing got through — don't record
            continue
        pts = series.setdefault(r["run"], [])
        pts.append({"t": stamp, "acc": r["metrics"]["faithfulness"],
                    "latency_ms": r["_latency_ms"], "out_chars": r["_out_chars"],
                    "reliability": r["_reliability"], "refusal_rate": r["_refusal_rate"],
                    # Per-capability scores were already being computed every run
                    # and printed to the console, then thrown away. They are where
                    # models actually differ — a model at 77% overall is usually
                    # near-perfect on recall and failing formatting, and the single
                    # aggregate hides exactly that.
                    "by_kind": per_kind(r),
                    # how many samples the median came from, and how far apart
                    # they were - so a reader can see the noise, not just the
                    # number that survived it
                    "runs": r.get("_runs", 1), "acc_spread": r.get("_acc_spread", 0.0),
                    # the identity of what failed, so flips are computable later
                    "fails": r.get("_fails", []),
                    # ── per-point provenance + resolution ──
                    # Which suite graded this row. The top-level suite_version
                    # only covers the newest write; without a per-point stamp a
                    # future version bump would silently mix two question sets
                    # inside one series and every flip comparison across the
                    # bump would be comparing different questions.
                    "suite": SUITE_VERSION, "suite_hash": r.get("git_sha") or suite_hash(),
                    # Which grading rules scored this row. No delta or flip is ever
                    # computed across two different values (policy.same_grading).
                    "grader_hash": grader_hash(),
                    # The accuracy denominator. eval-history's schema drops
                    # graded_total, which left the min-detectable floor
                    # (100/graded) computable from NO stored artifact; the
                    # committed row is its home.
                    "graded": int(g) if (g := r["metrics"].get("graded_total")) else None,
                    # every sample's failure identity (fails is the
                    # median-representative's; these are all of them)
                    "fails_runs": r.get("_fails_runs") or [r.get("_fails", [])]})
        if cap:
            del pts[:-cap]
    p.parent.mkdir(parents=True, exist_ok=True)
    # suite_size travels with the data so the dashboard can state it instead of
    # hardcoding it. It had already rotted once — the page said 22 while len(SUITE)
    # was 35, so the public copy contradicted the numbers directly beneath it.
    atomic_write_text(
        p,
        json.dumps(
            {
                "updated": stamp,
                "suite_version": SUITE_VERSION,
                "suite_size": len(SUITE),
                # The floor the dashboard's own charts filter by, written from
                # the one authority rather than restated. Three surfaces have
                # to agree for a 0.2 bundle to verify, and the reason this is
                # generated instead of typed is that the value lived in only
                # one of them once, and RESULTS.md published an outage as
                # three regressions for three weeks.
                "rel_floor": REL_FLOOR,
                "series": series,
            },
            indent=1,
        ),
    )


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    from datetime import datetime, timezone
    from pathlib import Path
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--api", default=os.environ.get("EVAL_HISTORY_API", ""),
                   help="eval-history base URL to record runs in (or $EVAL_HISTORY_API). "
                        "The old eval-history.onrender.com instance is retired, so this is "
                        "empty by default and probing simply records nothing.")
    p.add_argument("--registry", default=None)
    p.add_argument("--out", default=None, help="also write results as JSON")
    p.add_argument("--metrics", default="dashboard/drift_board.json",
                   help="time-series file for latency/verbosity the dashboard reads")
    p.add_argument("--runs", type=int, default=3,
                   help="probe each model this many times and record the median "
                        "(1 = single sample; the noise floor across 3 runs was 9 points)")
    p.add_argument("--narrative", default="dashboard/narrative.json",
                   help="generated prose summary of the board, for the portfolio")
    p.add_argument("--list-models", action="store_true",
                   help="print the model IDs each provider exposes to your key, then exit")
    args = p.parse_args(argv)

    if args.list_models:
        seen = set()
        for m in load_registry(args.registry):
            tag = (m.provider, m.key_env, m.base_url)
            if m.provider == "mock" or not m.available or tag in seen:
                continue
            seen.add(tag)
            try:
                ids = list_models(m)
                print(f"\n{m.key_env} ({m.provider}) — {len(ids)} models:")
                for i in sorted(ids):
                    print(f"    {i}")
            except ProviderError as e:
                print(f"\n{m.key_env} ({m.provider}) — could not list: {e}")
        return 0

    key = os.environ.get("EVAL_HISTORY_WRITE_KEY", "").strip()
    # The DB path needs no write key: the key authenticated the retired HTTP API.
    db_url = os.environ.get("DATABASE_URL", "").strip()
    models = [m for m in load_registry(args.registry) if m.available]
    skipped = [m for m in load_registry(args.registry) if not m.available]

    # Refuse a corrupt board BEFORE spending a single API call. Discovering it after
    # the probe would mean the runs were paid for, written to eval-history, and then
    # had nowhere safe to go.
    try:
        load_board(args.metrics)
    except BoardCorrupt as e:
        print(f"REFUSED: {e}\n  The board was not modified. Restore it from git before probing.")
        return 2

    print(f"suite {SUITE_VERSION} ({suite_hash()}), {len(SUITE)} tasks")
    print(f"probing {len(models)} model(s) x{args.runs} run(s); "
          f"{len(skipped)} skipped for lack of an API key\n")

    results = []
    dark: List[Model] = []      # every call failed: infra, not a score
    crashed: List[Model] = []   # a bug or hostile response escaped the probe itself
    for m in models:
        try:
            result = probe_repeated(m, args.runs)
        except Exception as e:                   # noqa: BLE001 - one model, not the run
            # probe() already turns every per-call failure into a delivery failure,
            # so reaching here means something unexpected. It costs this model its
            # point for the night and nothing else: every other model is still
            # probed, recorded and written to the board.
            print(f"  {m.label:26} PROBE CRASHED, not recorded: {type(e).__name__}: {_one_line(str(e))[:300]}")
            crashed.append(m)
            dark.append(m)
            continue
        results.append(result)
        acc = result["metrics"]["faithfulness"]
        speed = f"{result['_latency_ms']:.0f}ms" if result["_latency_ms"] is not None else "—"
        chars = f"{result['_out_chars']:.0f}c" if result["_out_chars"] is not None else "—"
        kinds = ", ".join(f"{k} {v:.0%}" for k, v in per_kind(result).items())
        spread = result.get("_acc_spread") or 0.0
        band = f" ±{spread*100:.0f}" if spread else "    "
        # graded_total is the denominator. At zero, `acc` is a floored 0.0 rather
        # than a score, and printing "acc 0%" reads as a model that answered
        # everything wrong instead of one that answered nothing.
        if result["metrics"]["graded_total"]:
            print(f"  {m.label:26} acc {acc:.0%}{band} · {speed:>7} · {chars:>5}  ({kinds})")
        else:
            print(f"  {m.label:26} NO GRADED CALLS — not a score")
        if result["_errors"]:   # surface the real error so a 0% is diagnosable, not mysterious
            print(f"      ↳ {result['_errors']}/{len(SUITE)} failed — first error: {result['_first_error']}")
        # A probe that entirely failed is an infra/key problem, not a 0% score —
        # don't record it, or the chart shows a fake crash. Partial runs still count.
        if result["_errors"] >= len(SUITE):
            dark.append(m)
        if (key or db_url) and result["_errors"] >= len(SUITE):
            print("      (every call failed — not recorded; fix the key/quota, not the model)")
        elif db_url:
            # Preferred when configured. A write that was asked for and did not happen
            # is the failure mode that cost this project 41 days of history, so it says
            # which row it stored rather than returning quietly.
            rid = _store_direct(db_url, result)
            if rid:
                print(f"      stored {rid}")
        elif key and not args.api.strip():
            print("      (no --api / $EVAL_HISTORY_API — probed but not recorded)")
        elif key and ("/eval-history" in args.api or args.api.rstrip("/").endswith(".json")):
            print("      (--api is the read-only archive — probed but not recorded)")
        elif key:
            _post(args.api, key, result)
    if not key and not db_url:
        print("\n  neither DATABASE_URL nor EVAL_HISTORY_WRITE_KEY is set — probed but not\n  recorded. Set DATABASE_URL to build history; the HTTP API it used before is gone.")

    # latency + verbosity go to the repo-local time series the dashboard reads
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    try:
        update_metrics_file(args.metrics, results, stamp)
    except BoardCorrupt as e:
        # Changed under us since the check above. Still never overwritten.
        print(f"REFUSED: {e}\n  The board was not modified.")
        return 2
    print(f"\nwrote latency/verbosity to {args.metrics}")

    # Rebuild the portfolio's paragraph from the numbers just written, so the
    # prose can't drift from the board the way a hand-written one did. Wrapped
    # because a formatting bug in a *summary* must never fail the probe that
    # produced the data — the run is the product, the sentence is a view of it.
    try:
        from .narrative import narrate
        registry = json.loads(
            (Path(args.registry) if args.registry
             else Path(__file__).parent / "models.json").read_text(encoding="utf-8"))
        metrics_now = json.loads(Path(args.metrics).read_text(encoding="utf-8"))
        blurb = narrate(metrics_now, registry)
        from .fsutil import atomic_write_text
        atomic_write_text(args.narrative, json.dumps(blurb, indent=1) + "\n")
        print(f"wrote {blurb['claims_fired']} generated claim(s) to {args.narrative}")
    except Exception as e:                     # noqa: BLE001 - never fail the probe
        print(f"    (narrative not written: {e})")

    # Per-task flip read. An aggregate delta cannot separate noise from signal
    # from a broken probe; this can, because every run now records WHICH tasks
    # failed. Printed, never fatal — diagnosis must not be able to redden a run.
    try:
        from .flips import analyze, summarize
        report = analyze(json.loads(Path(args.metrics).read_text(encoding="utf-8"))["series"])
        print("\n--- per-task flips ---")
        print(summarize(report))
        if report["probe_alarms"]:
            print("    ^ a task failing across providers at once accuses the harness, "
                  "not the models — check the prompt and grader before writing anything up.")
    except Exception as e:                     # noqa: BLE001
        print(f"    (flip analysis skipped: {e})")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump([{k: v for k, v in r.items() if not k.startswith("_")} for r in results], fh, indent=2)

    # A provider that recorded NOTHING is an outage, and it has to be able to turn this
    # job red. Declining to write a failed call as a 0% is correct: a billing lapse is not
    # a model regression. But the run then exited 0, so the board went on reporting
    # success while three labs sat dark for 9 to 37 days and nothing said a word.
    # Not recording it and not mentioning it are different decisions; this is the second.
    # Grouped by key_env, NOT by provider. xai and groq are both `openai-compatible`,
    # so grouping on provider would merge two unrelated accounts and only fire when BOTH
    # went down. The credential is the thing that actually fails, so it is the unit.
    by_cred: Dict[str, List[Model]] = {}
    for m in models:
        by_cred.setdefault(m.key_env, []).append(m)
    dark_ids = {id(m) for m in dark}
    out_cold = [cred for cred, ms in by_cred.items() if all(id(m) in dark_ids for m in ms)]
    if out_cold:
        print("\n  PROVIDERS DARK — every call failed, nothing recorded:")
        for cred in sorted(out_cold):
            ms = by_cred[cred]
            labels = ", ".join(m.label for m in ms)
            print(f"    {cred} ({ms[0].provider}): {labels}")
        print("  This is an infra failure (key, quota, billing, or a retired model id),")
        print("  not a model result. Fix it upstream; the board has no data for these.")
    if crashed:
        print("\n  PROBE CRASHED for: " + ", ".join(m.label for m in crashed))
    # Exit 1 turns the job red so a dark credential cannot sit unnoticed for weeks.
    # It does NOT discard anyone's data: the board above has already been written
    # for every model that answered, and track.yml runs its report and commit steps
    # whenever this step finished, pass or fail.
    return 1 if (out_cold or crashed) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
