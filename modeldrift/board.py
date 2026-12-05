"""Recompute the published board from the stored rows — pure, offline, no API.

`report.py` writes RESULTS.md from the live eval-history API, which means the
generator itself cannot be replayed by a stranger: the API is a mutable store on
someone else's disk. But every number it publishes is *also* derivable from the
repo-committed rows in `dashboard/drift_board.json` — the last two stored points of
a series are exactly the "latest vs previous" comparison the API answers. This
module is that derivation: the same standings, recomputed as a pure function of
the committed file, so the published table can be re-earned offline.

Two functions matter:

  * `statuses_from_series` — mirrors `report.status_for` point-for-point over
    the stored rows. It must stay in lockstep with the live path; the byte
    compare of `results_md_offline` against the committed RESULTS.md (enforced
    by emit_vac.py and tests) is the gate that catches drift between the two.
    The stores skip failed probes under slightly different rules (eval-history
    drops only total failures; the metrics file drops latency-less runs), so a
    divergence is possible — and must fail red, never be papered over.
  * `coherence` — the per-point invariants a stored row must satisfy before any
    claim is derived from it. Returns violations, never raises: "checked and
    clean" is an empty list, distinguishable from never having checked.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

# trusted_points moved to policy.py when flips.py became a second consumer.
# Re-exported here because callers and tests import it from board.
from .policy import REL_FLOOR, same_grading, trusted_points  # noqa: F401
from .report import (ModelStatus, min_detectable_change, noise_floor,
                     pooled_noise_floor, results_md)




def statuses_from_series(series: Dict[str, List[dict]],
                         registry: Sequence[dict]) -> List[ModelStatus]:
    """One ModelStatus per registry entry, in registry order, from stored rows.

    Verdict semantics are report.status_for's, verbatim: no points → no-data,
    one point → baseline, else the delta between the last two points with the
    same ±1e-9 thresholds. `graded` comes from the newest point (null on rows
    that predate per-point emission), same as report's metrics join.

    Points below REL_FLOOR are dropped first, so an outage reads as no-data or
    a stale-but-honest number rather than a regression.
    """
    out = []
    for m in registry:
        label = m.get("label") or m["id"]
        raw = series.get(m["id"]) or []
        pts = trusted_points(raw)
        # The latest RAW point, carried whether or not it qualified. This is
        # the only place both views exist, so it is the only place that may
        # decide what "observed" means; standings_rows serializes it and
        # applies no eligibility of its own.
        obs = raw[-1] if raw else None
        seen = {} if obs is None else {
            "observed_when": (obs.get("t") or "")[:10] or None,
            "observed_acc": obs.get("acc"),
            "observed_reliability": obs.get("reliability"),
            "observed_spread": obs.get("acc_spread"),
            "observed_qualified": (obs.get("reliability") is None
                                   or obs.get("reliability") >= REL_FLOOR),
        }
        # The model's own run-to-run spread, from TRUSTED points only. An
        # outage run's spread is not sampling noise, it is the outage, and
        # trusted_points has already removed those.
        # BOTH estimators, and the floor is the larger. noise_floor is a median of
        # per-day spreads; pooled_noise_floor is a band over the individual runs behind
        # them. Taking the max means this can only ever raise a floor, never lower one,
        # so no move that the previous gate blocked can start drafting. Verified by
        # backtest over 937 trusted model-days: 22 suppressed, 0 newly drafted.
        _med = noise_floor([p.get("acc_spread") for p in pts])
        _pooled = pooled_noise_floor(pts)
        _both = [v for v in (_med, _pooled) if v is not None]
        seen["noise_pts"] = max(_both) if _both else None

        if not pts:
            out.append(ModelStatus(m["id"], label, None, None, "no-data",
                                   None, None, **seen))
            continue
        last = pts[-1]
        g = last.get("graded")
        graded = int(g) if g else None
        when = (last.get("t") or "")[:10] or None
        # A new grading revision starts a new baseline: the previous point was
        # scored by different rules, so the difference would measure the grader.
        if len(pts) < 2 or not same_grading(pts[-2], last):
            out.append(ModelStatus(m["id"], label, last["acc"], None, "baseline",
                                   when, graded, **seen))
            continue
        delta = round(last["acc"] - pts[-2]["acc"], 4)
        verdict = ("regressed" if delta < -1e-9
                   else "improved" if delta > 1e-9 else "unchanged")
        out.append(ModelStatus(m["id"], label, last["acc"], delta, verdict,
                               when, graded, **seen))
    return out


def standings_rows(statuses: Sequence[ModelStatus]) -> List[dict]:
    """The standings as data: every column of the published table plus the
    floor it is measured against. `min_detectable_pts` = round(100/graded, 3);
    `below_floor` uses the unrounded floor with results_md's exact inequality,
    so the flag here is the flag the table prints."""
    rows = []
    for s in statuses:
        floor = min_detectable_change(s.graded)
        rows.append({
            "id": s.id, "label": s.label, "when": s.when,
            "acc": s.latest, "delta": s.delta, "verdict": s.verdict,
            "graded": s.graded,
            "min_detectable_pts": round(floor, 3) if floor is not None else None,
            "below_floor": (floor is not None and s.delta is not None
                            and 1e-9 < abs(s.delta * 100) < floor),
            # Serialized, not decided. Eligibility was settled in
            # statuses_from_series; this function must not re-apply it, or
            # the bundle's view could drift from the canonical status.
            "latest_observed": None if s.observed_when is None else {
                "when": s.observed_when,
                "acc": s.observed_acc,
                "reliability": s.observed_reliability,
                "acc_spread": s.observed_spread,
                "qualified": s.observed_qualified,
            },
        })
    return rows


def results_md_offline(series: Dict[str, List[dict]],
                       registry: Sequence[dict]) -> str:
    """The published RESULTS.md, re-rendered entirely from the stored rows —
    same renderer, offline statuses. Byte-identical to the committed file
    whenever the two stores agree; the emitter refuses to bundle when not."""
    return results_md(statuses_from_series(series, registry))


def _bad_num(v: Any, lo: float, hi: float) -> bool:
    return isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi


def coherence(metrics: dict, suite_version: str, suite_hash: str,
              task_ids: Sequence[str]) -> List[str]:
    """Per-point invariants of the stored rows; violations, or [] when clean.

    Everything here is checkable offline by a stranger holding only the file:
    rates in [0,1], at least one sample, non-negative spread, failure ids that
    name real suite tasks, a graded count inside the suite, timestamps that
    never run backwards within a series, and — on points that carry the stamp —
    exactly the pinned suite. A future suite bump that appended points to an
    old series would mix two different question sets under one line on the
    chart; the stamp check is what makes that loud instead of silent.
    """
    import re as _re
    from datetime import datetime, timedelta, timezone
    ids, n = set(task_ids), len(task_ids)
    bad: List[str] = []
    if not isinstance(metrics, dict):
        return [f"board is {type(metrics).__name__}, expected an object"]
    series = metrics.get("series") or {}
    if not isinstance(series, dict):
        return [f"series is {type(series).__name__}, expected an object"]
    horizon = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for mid, pts in series.items():
        if not isinstance(pts, list):
            bad.append(f"{mid}: series is {type(pts).__name__}, expected a list")
            continue
        prev_t = ""
        for i, p in enumerate(pts):
            w = f"{mid}[{i}]"
            if not isinstance(p, dict):
                bad.append(f"{w}: point is {type(p).__name__}, expected an object")
                continue
            # TYPES FIRST. Every check below assumes them, and a point that fails
            # one is reported here instead of raising a TypeError further down.
            t = p.get("t")
            if not isinstance(t, str) or not _re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", t):
                bad.append(f"{w}: t {t!r} is not a UTC timestamp YYYY-MM-DDTHH:MM:SSZ")
                continue
            try:
                datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                bad.append(f"{w}: t {t!r} is not a real date and time")
                continue
            if t > horizon:
                bad.append(f"{w}: t {t!r} is in the future")
            for k in ("runs", "qualified_runs"):
                v = p.get(k)
                if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
                    bad.append(f"{w}: {k} {v!r} is not an integer")
            if p.get("qualified_runs") is not None and isinstance(p.get("runs"), int) \
                    and isinstance(p["qualified_runs"], int) and not 0 <= p["qualified_runs"]:
                bad.append(f"{w}: qualified_runs {p['qualified_runs']!r} < 0")
            if p.get("acc_spread") is not None and _bad_num(p["acc_spread"], 0, 1):
                bad.append(f"{w}: acc_spread {p['acc_spread']!r} outside [0,1]")
            if p.get("out_chars") is not None and _bad_num(p["out_chars"], 0, float("inf")):
                bad.append(f"{w}: out_chars {p['out_chars']!r} not a number >= 0")
            bk = p.get("by_kind")
            if bk is not None and (not isinstance(bk, dict) or any(
                    not isinstance(k, str) or _bad_num(v, 0, 1) for k, v in bk.items())):
                bad.append(f"{w}: by_kind is not a map of capability to a rate in [0,1]")
            for k in ("fails",):
                v = p.get(k)
                if v is not None and (not isinstance(v, list) or not all(isinstance(x, str) for x in v)):
                    bad.append(f"{w}: {k} is not a list of task ids")
            fr = p.get("fails_runs")
            if fr is not None and (not isinstance(fr, list) or not all(
                    isinstance(s, list) and all(isinstance(x, str) for x in s) for s in fr)):
                bad.append(f"{w}: fails_runs is not a list of lists of task ids")
                continue
            for k in ("suite", "suite_hash", "grader_hash"):
                v = p.get(k)
                if v is not None and not isinstance(v, str):
                    bad.append(f"{w}: {k} {v!r} is not a string")
            gh = p.get("grader_hash")
            if isinstance(gh, str) and not _re.fullmatch(r"[0-9a-f]{12}", gh):
                bad.append(f"{w}: grader_hash {gh!r} is not 12 hex digits")
            if bad and bad[-1].startswith(w):
                continue
            if t < prev_t:
                bad.append(f"{w}: t {t!r} precedes {prev_t!r}")
            prev_t = t
            if _bad_num(p.get("acc"), 0, 1):
                bad.append(f"{w}: acc {p.get('acc')!r} outside [0,1]")
            if _bad_num(p.get("reliability"), 0, 1):
                bad.append(f"{w}: reliability {p.get('reliability')!r} outside [0,1]")
            if p.get("refusal_rate") is not None and _bad_num(p["refusal_rate"], 0, 1):
                bad.append(f"{w}: refusal_rate {p['refusal_rate']!r} outside [0,1]")
            if _bad_num(p.get("latency_ms"), 0, float("inf")):
                bad.append(f"{w}: latency_ms {p.get('latency_ms')!r} not a number >= 0")
            if p.get("runs", 1) < 1:
                bad.append(f"{w}: runs {p['runs']!r} < 1")
            if p.get("acc_spread", 0) < 0:
                bad.append(f"{w}: acc_spread {p['acc_spread']!r} < 0")
            unknown = sorted(set(p.get("fails") or []) - ids)
            if unknown:
                bad.append(f"{w}: fails name tasks outside the suite: {unknown}")
            g = p.get("graded")
            if g is not None and (isinstance(g, bool) or not isinstance(g, int)
                                  or not 1 <= g <= n):
                bad.append(f"{w}: graded {g!r} outside 1..{n}")
            if p.get("suite") not in (None, suite_version):
                bad.append(f"{w}: suite {p['suite']!r} is not {suite_version!r}")
            if p.get("suite_hash") not in (None, suite_hash):
                bad.append(f"{w}: suite_hash {p['suite_hash']!r} is not {suite_hash!r}")
            fr = p.get("fails_runs")
            if fr is not None:
                for j, sample in enumerate(fr):
                    unknown = sorted(set(sample) - ids)
                    if unknown:
                        bad.append(f"{w}: fails_runs[{j}] names tasks outside "
                                   f"the suite: {unknown}")
                if (p.get("fails") or []) not in fr:
                    bad.append(f"{w}: fails is not one of its own fails_runs samples")
    return bad
