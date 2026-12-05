"""Regenerate every derived file from the board.

RESULTS.md, dashboard/standings.json and dashboard/narrative.json are pure functions of
dashboard/drift_board.json and modeldrift/models.json. That matters for more
than tidiness: it means a merge conflict in either of them has a deterministic
resolution that is neither side of the conflict.

On 2026-09-22 a probe finished after 47 minutes and ~1,800 API calls, and its
commit hit exactly that. The board merged cleanly; the two renderings of the
board conflicted; the rebase stopped; the run's data was never pushed. The
retry loop above it was written for a non-fast-forward push and handled that
correctly, but a content conflict is a different failure and text-merging a
generated file is the wrong operation for it.

So: never merge a derived file. Take the merged inputs and derive it again.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from .board import results_md_offline
from .fsutil import atomic_write_text
from .narrative import narrate


def _differs(path: str, text: str) -> bool:
    p = Path(path)
    return not p.exists() or p.read_text(encoding="utf-8") != text


def rederive(board_path: str, registry_path: str,
             results_path: str, narrative_path: str,
             standings_path: Optional[str] = None) -> List[str]:
    from .board import statuses_from_series
    from .report import board_newest_t, standings_json
    from .run import load_board
    # Validated exactly as the probe and the report validate it (BoardCorrupt
    # propagates): nothing is derived from a board that would be refused.
    board = load_board(board_path)
    registry = json.loads(Path(registry_path).read_text(encoding="utf-8"))

    written = []
    results = results_md_offline(board.get("series") or {}, registry)
    if _differs(results_path, results):
        atomic_write_text(results_path, results)
        written.append(results_path)

    if standings_path:
        series = board.get("series") or {}
        st = standings_json(statuses_from_series(series, registry), board_newest_t(series))
        if _differs(standings_path, st):
            atomic_write_text(standings_path, st)
            written.append(standings_path)

    story = json.dumps(narrate(board, registry), indent=1) + "\n"
    if _differs(narrative_path, story):
        atomic_write_text(narrative_path, story)
        written.append(narrative_path)
    return written


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--board", default="dashboard/drift_board.json")
    ap.add_argument("--registry", default="modeldrift/models.json")
    ap.add_argument("--results", default="RESULTS.md")
    ap.add_argument("--narrative", default="dashboard/narrative.json")
    ap.add_argument("--standings", default="dashboard/standings.json")
    a = ap.parse_args(argv)

    from .run import BoardCorrupt
    try:
        changed = rederive(a.board, a.registry, a.results, a.narrative, a.standings)
    except BoardCorrupt as e:
        print(f"REFUSED: {e}\n  Nothing was derived from this board.")
        return 2
    if changed:
        print("rederived from the board: " + ", ".join(changed))
    else:
        print("derived files already match the board")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
