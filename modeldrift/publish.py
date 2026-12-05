"""The index the public notes page reads.

Publishing is one word. A draft lands in posts/ with `status: draft` in its
front matter and is invisible; flipping that to `published` and merging is what
puts it on the site. There is no separate publish action to forget, and no way
to publish by accident, because the default state of anything this pipeline
writes is unpublished.

The index is generated, never hand-kept. A hand-kept index is how a site ends
up listing a post that no longer exists, or quietly dropping one that does.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.S)


def parse_front_matter(text: str) -> Dict[str, str]:
    """The subset this pipeline writes: flat `key: value`, values may be quoted."""
    m = FRONT.match(text)
    if not m:
        return {}
    out: Dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] == '"':
            # draft.py writes values as JSON strings (valid YAML double-quoted
            # scalars); decode the escapes rather than keep them.
            try:
                value = json.loads(value)
            except ValueError:
                value = value[1:-1]
        out[key.strip()] = str(value)
    return out


def body_of(text: str) -> str:
    m = FRONT.match(text)
    return text[m.end():] if m else text


def summarize(body: str, limit: int = 240) -> str:
    """First real paragraph, for the index card.

    Skips headings and the bold framing line, because a card reading "This is a
    finding about infrastructure, not about a model." for every infrastructure
    note tells a reader nothing about which note it is.
    """
    for block in body.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(("#", "|", "-", "*", ">")):
            continue
        if block.startswith("**") and block.endswith("**"):
            continue
        # The card renders this as plain escaped text, so markdown syntax would
        # show as literal backticks and asterisks. Strip the markers, keep the
        # words.
        flat = " ".join(block.split())
        flat = re.sub(r"`([^`]+)`", r"\1", flat)
        flat = re.sub(r"\*\*([^*]+)\*\*", r"\1", flat)
        flat = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", flat)
        return flat if len(flat) <= limit else flat[:limit].rsplit(" ", 1)[0] + "…"
    return ""


def is_post(path: Path) -> bool:
    """A markdown file in posts/ is only a post if it has front matter.

    posts/ also holds BACKLOG.md, which is a worklist rather than a note.
    Counting it as an unpublished draft would report a to-do list as a post
    waiting to go out.
    """
    return bool(parse_front_matter(path.read_text(encoding="utf-8")))


def build_index(posts_dir: str) -> List[Dict[str, Any]]:
    """Published notes, newest first. Drafts are absent, not hidden."""
    out = []
    for path in sorted(Path(posts_dir).glob("*.md")):
        text = path.read_text(encoding="utf-8")
        fm = parse_front_matter(text)
        if not fm or fm.get("status") != "published":
            continue
        out.append({
            "slug": path.stem,
            "file": path.name,
            "title": fm.get("title", path.stem),
            "date": fm.get("date", ""),
            "kind": fm.get("kind", ""),
            "about": fm.get("about", ""),
            "subject": fm.get("subject", ""),
            "summary": summarize(body_of(text)),
        })
    out.sort(key=lambda p: (p["date"], p["slug"]), reverse=True)
    return out


def due_drafts(posts_dir: str, today: Optional[str] = None) -> List[str]:
    """Slugs of drafts whose date has arrived, oldest first.

    Date, not filesystem order: these are written weeks ahead and the front
    matter date IS the schedule. A post dated next month is not due today no
    matter where it sits in the directory.
    """
    import datetime
    today = today or datetime.date.today().isoformat()
    out = []
    for p in sorted(Path(posts_dir).glob("*.md")):
        if not is_post(p):
            continue
        fm = parse_front_matter(p.read_text(encoding="utf-8"))
        if fm.get("status") != "draft":
            continue
        date = str(fm.get("date", "")).strip()
        if not (date and date <= today):
            continue
        if unfilled_section(p.read_text(encoding="utf-8")):
            # Not due. The draft template says "REQUIRED before this can be
            # published" in an HTML comment, and a comment enforces nothing.
            # On 2026-09-23 an auto-drafted post landed on main dated that same
            # day, which made it the next thing the publisher would pick, TODO
            # and all.
            continue
        out.append((date, p.stem))
    return [slug for _, slug in sorted(out)]


def unfilled_section(text: str) -> str:
    """Name a required section still left as a placeholder, or "".

    The rule is measured, not stylistic: a post with nothing to argue with does
    not open a thread, and the thread is the product. His strongest post carried
    68 comments on 510 views.
    """
    import re
    for heading in ("What I might have wrong", "What the extra data did not buy"):
        m = re.search(rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^##\s|\Z)",
                      text, re.M | re.S)
        if not m:
            continue
        body = m.group(1)
        # Cut at the horizontal rule that separates the post from its footer.
        # Without this the availability line leaks in and an EMPTY required
        # section reads as filled, which is the exact case this guard exists
        # for. Caught by test_an_empty_section_is_not_due.
        body = re.split(r"^-{3,}\s*$", body, maxsplit=1, flags=re.M)[0]
        body = re.sub(r"<!--.*?-->", "", body, flags=re.S).strip()
        if not body or body.upper() == "TODO" or body.upper().startswith("TODO"):
            return heading
    return ""


def _pick(posts_dir: str, want: str = "") -> int:
    """Emit the chosen slug as a GitHub output, or nothing if none is due."""
    import os
    due = due_drafts(posts_dir)
    if want:
        # An explicit slug still has to BE a draft. Publishing an already
        # published post would rewrite its date and re-cross-post it.
        if want not in due:
            print(f"REFUSED: {want} is not a due draft. Due: {due or 'none'}")
            return 1
        chosen = want
    else:
        chosen = due[0] if due else ""

    if chosen:
        print(f"picked {chosen} (due: {', '.join(due)})")
    else:
        print("nothing due")
    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a") as f:
            f.write(f"slug={chosen}\n")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--posts", default="posts")
    ap.add_argument("--out", default="posts/index.json")
    ap.add_argument("--pick", action="store_true",
                    help="name the oldest draft that is due, and write nothing")
    ap.add_argument("--slug", default="", help="with --pick, demand this slug specifically")
    a = ap.parse_args(argv)

    if a.pick:
        return _pick(a.posts, a.slug.strip())

    Path(a.posts).mkdir(parents=True, exist_ok=True)
    index = build_index(a.posts)
    Path(a.out).write_text(json.dumps(index, indent=1) + "\n", encoding="utf-8")
    states = {}
    for p in Path(a.posts).glob("*.md"):
        if is_post(p):
            st = parse_front_matter(p.read_text(encoding="utf-8")).get("status", "unknown")
            states[st] = states.get(st, 0) + 1
    # "not published" is not the same as "draft": a retired finding is neither,
    # and counting it as a draft overstates how much is queued to go out.
    tally = ", ".join(f"{n} {k}" for k, n in sorted(states.items()))
    print(f"{len(index)} published note(s) indexed. All posts by status: {tally}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
