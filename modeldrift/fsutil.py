"""Small file helpers shared by every writer of a committed artifact.

The board, the standings, the narrative and the notes are committed by a
scheduled job. A writer that is killed halfway (runner timeout, OOM, a crash in
a later line) must never leave a truncated file for that job to commit, so every
committed artifact is written to a temporary file in the same directory and
moved into place with os.replace, which is atomic on POSIX and Windows.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Union


def atomic_write_text(path: Union[str, Path], text: str, encoding: str = "utf-8") -> None:
    """Write `text` to `path` so readers see the old file or the new one, never half."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        # mkstemp creates 0600; keep the permissions a plain write would give.
        mode = 0o644
        try:
            mode = os.stat(p).st_mode & 0o777
        except FileNotFoundError:
            pass
        os.chmod(tmp, mode)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
