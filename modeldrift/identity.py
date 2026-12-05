"""Known-answer model-identity check — catch a silently-swapped backend.

Seven (dev.to, on the harness thread) named the failure this guards against: the
config says model X, every surface reports healthy, but the provider is actually
serving model Y — a cheaper alias, a routing-layer downgrade, a proxy pointed at
the wrong backend. Accuracy alone can't see it; a small quality drop looks like
ordinary drift, which is exactly what this repo would otherwise *mislabel* as the
model getting worse.

The observable a swapped backend can't fake for free is the model id it **echoes
back** in its own response. OpenAI (and the OpenAI-compatible xAI/Groq) and
Anthropic return `model`; Gemini returns `modelVersion`. We assert the served id
is consistent with the one we asked for.

What this does and does not prove — stated plainly, because overclaiming a check
is worse than not having it:

- It CATCHES the common, undramatic cases: an alias that resolves elsewhere, a
  mismatched deploy, a router that downgraded the model without telling you, a
  base URL pointed at the wrong service. All of those change the echoed id.
- It does NOT prove the weights. A provider that lies in *both* the label and the
  echoed id defeats it — and no cheap check catches that, so we don't pretend to.

A behavioural fingerprint ("only model X answers this canary correctly") is
deliberately NOT used: model outputs are not unique enough to make it reliable,
and a check that false-alarms is worse than one that occasionally can't decide —
so an id the provider simply doesn't echo is reported as *unverified*, never as a
mismatch.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

from .providers import Model, ProviderError, call_raw, load_registry

# A trivial prompt: we only need a valid response whose metadata we can read, so
# keep it tiny — one short call per model is the whole cost of the check.
_PING = "Reply with the single word: ok"

# What a provider may legitimately add to (or drop from) the id we asked for: a
# date or build stamp, nothing that names a different model. `gpt-5` served as
# `gpt-5-mini` is the cheaper-alias downgrade this check exists to catch, so a tier
# word (mini, nano, lite, fast, turbo...) is never accepted as a "version suffix".
# A '.' is not a separator here: `grok-4` -> `grok-4.5` is a different model.
_VERSION_TOKEN = r"(?:\d{8}|\d{4}(?:[-_]\d{2}){0,2}|\d{2}[-_]\d{4}|\d{2}[-_]\d{2}|\d{3}|v\d+(?:\.\d+)*|latest|preview|exp)"
# `gpt-4-1106-preview` and `gpt-4-0125-preview` are GPT-4 Turbo, a different model
# from `gpt-4`, named as a bare four-digit build followed by "preview". That one
# shape is never a version stamp, in either direction.
_TURBO_PREVIEW = re.compile(r"(?:^|[-_])\d{4}[-_]preview(?:$|[-_])")
_VERSION_SUFFIX = re.compile(rf"{_VERSION_TOKEN}(?:[-_@:]{_VERSION_TOKEN})*")
# Mode qualifiers some providers drop when they echo the id. Only ever accepted as a
# DROPPED suffix (we asked for the qualified id and got the base one back): xAI
# serves `grok-4-fast-non-reasoning` as `grok-4-fast`.
_DROPPABLE_QUALIFIER = re.compile(r"(?:non[-_])?(?:reasoning|thinking)")
_SEPARATORS = ("-", "_", "@", ":")


def served_model_id(provider: str, raw: dict) -> Optional[str]:
    """The model id the provider echoed back in its own response, or None if this
    provider/response doesn't carry one. OpenAI, the OpenAI-compatible providers
    (xAI, Groq) and Anthropic all return `model`; Gemini returns `modelVersion`.
    A missing or blank value is None — 'we couldn't read it', not 'it's wrong'."""
    if not isinstance(raw, dict):
        return None
    if provider in ("openai", "openai-compatible", "anthropic", "mock"):
        v = raw.get("model")
    elif provider == "gemini":
        v = raw.get("modelVersion") or raw.get("model")
    else:
        v = None
    return v.strip() if isinstance(v, str) and v.strip() else None


def _consistent(requested: str, served: str) -> bool:
    """Whether the requested and served ids agree.

    Agree means: identical (case-insensitive), or the served id is the requested one
    plus a date or version stamp (`gpt-4o` -> `gpt-4o-2024-08-06`,
    `claude-opus-4-8` -> `claude-opus-4-8-20260514`), or the served id drops such a
    stamp or a reasoning-mode qualifier from the requested one
    (`grok-4-fast-non-reasoning` served as `grok-4-fast`).

    Everything else is a mismatch, deliberately including every tier change in
    either direction: `gpt-5` served as `gpt-5-mini`, `gpt-5-mini` served as
    `gpt-5`, `grok-4.5` served as `grok-4.5-mini`. A bare prefix is not enough
    either: `gpt-4` must not match `gpt-4o`.
    """
    a, b = requested.strip().lower(), served.strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    # `-latest` on the REQUESTED id is an alias for whichever dated snapshot is
    # current (`claude-3-5-sonnet-latest` -> `claude-3-5-sonnet-20241022`).
    if a.endswith("-latest") and _consistent(a[: -len("-latest")], b):
        return True
    if b.startswith(a) and b[len(a):len(a) + 1] in _SEPARATORS:
        added = b[len(a) + 1:]
        return (_VERSION_SUFFIX.fullmatch(added) is not None
                and not _TURBO_PREVIEW.search(added))
    if a.startswith(b) and a[len(b):len(b) + 1] in _SEPARATORS:
        dropped = a[len(b) + 1:]
        if _TURBO_PREVIEW.search(dropped):
            return False
        return (_VERSION_SUFFIX.fullmatch(dropped) is not None
                or _DROPPABLE_QUALIFIER.fullmatch(dropped) is not None)
    return False


def _shown(value: Optional[str], limit: int = 120) -> str:
    """A served id as printed: control characters escaped, length bounded. The
    value comes from a provider response and goes straight into public logs."""
    if value is None:
        return "None"
    r = repr(value)
    return r if len(r) <= limit else r[:limit] + f"...(+{len(r) - limit} chars)"


@dataclass(frozen=True)
class Identity:
    model_id: str          # our registry id, e.g. "openai:gpt-5"
    requested: str         # the model we asked the provider for
    served: Optional[str]  # the model the provider says it served (None = not echoed)
    verified: bool         # we actually read a served id to compare against
    ok: bool               # served is consistent with requested (True when unverified)

    @property
    def status(self) -> str:
        if not self.verified:
            return "unverified"          # provider didn't echo an id — can't tell
        return "match" if self.ok else "MISMATCH"


def check(model: Model, raw: dict) -> Identity:
    """Compare the model we asked for against the one the provider says it served.
    Pure: no network — hand it a response dict (real or canned)."""
    served = served_model_id(model.provider, raw)
    verified = served is not None
    ok = True if not verified else _consistent(model.model, served)
    return Identity(model.id, model.model, served, verified, ok)


def attest(model: Model) -> Identity:
    """Make one cheap call and verify the provider served the model we asked for.

    Raises ProviderError if the call itself fails — an unreachable or rate-limited
    provider is a reliability problem for the caller to report, not a mismatch. A
    mismatch means the call *succeeded* and returned the wrong model's id.
    """
    return check(model, call_raw(model, _PING))


def attest_registry(path: Optional[str] = None) -> List[Identity]:
    """Attest every available model in the registry (skips those without a key,
    same rule as the probe). Unreachable providers are skipped, not failed."""
    out: List[Identity] = []
    for m in load_registry(path):
        if not m.available:
            continue
        try:
            out.append(attest(m))
        except Exception:                         # noqa: BLE001 - skipped, not failed
            continue
    return out


def main(argv: Optional[List[str]] = None) -> int:
    """CLI: verify each provider serves the model it was asked for.

    Exit 1 on any mismatch or any failed call, so neither can pass silently;
    `--strict` also fails on an unverified model (a provider that doesn't echo an
    id at all). The daily job runs this as a non-blocking step.
    """
    import argparse

    p = argparse.ArgumentParser(description="Verify each provider serves the model it was asked for.")
    p.add_argument("--registry", default=None)
    p.add_argument("--strict", action="store_true",
                   help="exit non-zero if any model is unverified, not only on a mismatch")
    args = p.parse_args(argv)

    attempted = verified = mismatches = unverified = failed = 0
    for m in load_registry(args.registry):
        if not m.available:
            continue
        attempted += 1
        try:
            ident = attest(m)
        except Exception as e:                    # noqa: BLE001 - one model, not the run
            # A call that failed verified NOTHING. It is counted as failed, never as
            # checked, so the summary cannot read "0 mismatch(es)" over a run in which
            # every call returned 401. 400 chars: at 110 the url ate the budget and
            # the provider's own message was cut off exactly where it started.
            failed += 1
            msg = " ".join("".join(c if c.isprintable() else " " for c in str(e)).split())
            print(f"  {m.label:26} call failed, identity NOT verified: {type(e).__name__}: {msg[:400]}")
            continue
        if ident.status == "MISMATCH":
            verified += 1
            mismatches += 1
            print(f"  {m.label:26} MISMATCH, asked {_shown(ident.requested)}, served {_shown(ident.served)}")
        elif ident.status == "unverified":
            unverified += 1
            print(f"  {m.label:26} unverified, provider did not echo a model id")
        else:
            verified += 1
            print(f"  {m.label:26} ok, served {_shown(ident.served)}")

    print(f"\n{attempted} attempted · {verified} verified · {mismatches} mismatch(es) · "
          f"{unverified} unverified · {failed} failed")
    if attempted == 0:
        print("nothing was attempted: no model has a key set")
    if mismatches or failed:
        return 1
    if unverified and args.strict:
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
