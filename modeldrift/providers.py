"""Calling models — one small function per provider, each gated on its own API key.

A model is only probed if its key is present in the environment. That's the cost
control: set `OPENAI_API_KEY` and you track OpenAI; leave it unset and that row is
skipped, no spend, no error. Start with one model, add more when you want to fund
them. stdlib `urllib` only — no SDKs to pin.

**Temperature is per-model, and that matters.** The current flagships reject a
sampling parameter: Claude Opus 4.8 and GPT-5 return a 400 if you send
`temperature`, so a probe that hardcoded `temperature=0` would make every
flagship look 100% broken. Models that accept it are pinned to 0 for
reproducibility; models that reject it set `temperature=None` and it's omitted.

A `mock` provider (deterministic, no key, no network) exists so the whole
pipeline — probe → grade → store → chart — is testable without spending a cent.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Dict, Iterator, List, Optional
from urllib.parse import urlsplit

TIMEOUT = 60
# A HARD bound on one call, from the first byte sent to the last byte read,
# retries and backoff included. TIMEOUT above is a per-socket-read timeout, which
# a server dripping one byte every few seconds resets forever; this one is wall
# clock and cannot be reset by the server.
CALL_DEADLINE_S = 90.0
# The longest Retry-After this probe will honour. A provider asking for more is
# treated as unavailable for this call rather than allowed to stall the run.
RETRY_AFTER_CAP_S = 10.0
# Largest response body read from a provider, in bytes. The suite's answers are a
# few words; even a verbose reasoning model returns well under 100 KB. Reading an
# unbounded body let one hostile or broken endpoint exhaust the runner's memory.
MAX_BODY_BYTES = 4 * 1024 * 1024
# Some providers sit behind Cloudflare and reject urllib's default
# "Python-urllib/3.x" agent outright (Groq returns 403 code 1010). Identify
# ourselves like a normal client instead.
USER_AGENT = "model-drift/1.0 (+https://github.com/egnaro9/model-drift)"


@dataclass(frozen=True)
class Model:
    id: str            # the series id in the tracker, e.g. "openai:gpt-5"
    label: str         # display name
    provider: str      # openai | openai-compatible | anthropic | gemini | mock
    model: str         # the provider's model id
    key_env: str       # env var holding the api key
    base_url: Optional[str] = None      # for openai-compatible providers (xAI, Groq, …)
    temperature: Optional[float] = 0.0  # None → omit it (flagships that reject the param)
    # Presentation + comparison metadata. The registry is the source of truth. The
    # dashboard still carries its own MODELS array in dashboard/index.html (it is a
    # static page with no build step), and tests/test_registry_sync.py fails if that
    # array and this registry disagree on any model, label, group, tier or colour.
    group: str = ""                     # LEGEND ROW, not the lab: "OpenAI (Groq)" is a
                                        # separate row from "OpenAI" but the same lab.
                                        # Count labs with narrative._lab(), never len(set(group)).
    tier: str = ""                      # heavy | flagship | mid | mini | nano | mock
    color: str = "#8b8b8b"              # legend/series colour

    @property
    def available(self) -> bool:
        return self.provider == "mock" or bool(os.environ.get(self.key_env, "").strip())


def redact(text: object) -> str:
    """Remove credentials from text that may leave the run.

    Provider error bodies are untrusted and some endpoints echo the request back,
    Authorization header included. That text reached the console, every case note
    and the eval-history database, whose archive is public. Every value of an
    environment variable that looks like a credential is replaced, and so is
    anything shaped like a bearer token or a known key format, whether or not it
    is one of ours.
    """
    s = str(text)
    secrets = sorted({v.strip() for k, v in os.environ.items()
                      if re.search(r"(KEY|TOKEN|SECRET|PASSWORD|DATABASE_URL)", k)
                      and len(v.strip()) >= 8}, key=len, reverse=True)
    for v in secrets:
        s = s.replace(v, "[REDACTED]")
    s = re.sub(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}", r"\1 [REDACTED]", s)
    s = re.sub(r"\b(?:sk|pk|rk|gsk|xai|sk-ant|sk-proj)[-_][A-Za-z0-9_-]{6,}", "[REDACTED]", s)
    s = re.sub(r"\bAIza[0-9A-Za-z_-]{20,}", "[REDACTED]", s)
    s = re.sub(r"(?i)((?:api[-_]?key|x-api-key|x-goog-api-key|token|password)[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]{6,}",
               r"\1[REDACTED]", s)
    s = re.sub(r"(?i)(postgres(?:ql)?(?:\+\w+)?://)[^\s@/]+@", r"\1[REDACTED]@", s)
    return s


class ProviderError(RuntimeError):
    """Every provider failure. Its message is redacted on construction, so no
    caller can forget to: the text goes to logs, case notes and the database."""

    def __init__(self, msg: object = "") -> None:
        super().__init__(redact(msg))


class ProviderBlocked(ProviderError):
    """The provider withheld the answer: a safety or content filter, a structured
    refusal, or an empty reply. Nothing gradable was delivered, whatever the
    response shape, so it is never scored as a wrong answer."""


class DeadlineExceeded(ProviderError):
    """The call, the model or the run ran out of wall-clock time."""


# The wall-clock deadline of the enclosing budget (a model's or the run's), as a
# time.monotonic() value, or None. Set with `budget()`; every call honours it.
_budget_deadline: Optional[float] = None


@contextmanager
def budget(seconds: Optional[float]) -> Iterator[None]:
    """Bound every call made inside the block by `seconds` of wall clock in total.
    Nested budgets keep the tighter deadline."""
    global _budget_deadline
    prev = _budget_deadline
    if seconds is not None:
        d = time.monotonic() + max(0.0, float(seconds))
        _budget_deadline = d if prev is None else min(prev, d)
    try:
        yield
    finally:
        _budget_deadline = prev


def remaining_budget() -> Optional[float]:
    """Seconds left in the enclosing budget, or None when there is none."""
    if _budget_deadline is None:
        return None
    return _budget_deadline - time.monotonic()


def _call_deadline() -> float:
    d = time.monotonic() + CALL_DEADLINE_S
    return d if _budget_deadline is None else min(d, _budget_deadline)


def _safe(url: str) -> str:
    """A url with the secret taken out, for messages that end up in public logs.

    Second line of defence. Keys belong in headers (see _gemini_raw), but a url is
    interpolated into every ProviderError below, and this repo's Actions logs are public,
    so one careless `?key=` anywhere would publish a live credential on every failure.
    """
    return re.sub(r"([?&](?:key|api_key|access_token|token)=)[^&\s]+", r"\1REDACTED", url)


MAX_RETRIES = 4
# Retry these: 429 (rate limit) and 5xx (provider capacity/outage) are transient
# by definition. A 400/401/403/404 is deterministic — retrying just wastes the run.
_RETRYABLE = frozenset({429, 500, 502, 503, 504})
# Per-host request-rate caps (requests/min). Groq's free tier is 30 RPM shared
# across the whole org, so probing two Llama models back-to-back spent the budget
# and 34/35 calls 429'd — a rate limit that read on the board as a 0% "regression".
# Pacing turns that into a handful of retries instead of a wall of failures.
_HOST_RPM = {"api.groq.com": 30}
_last_call: Dict[str, float] = {}


def _throttle(url: str, deadline: Optional[float] = None) -> None:
    """Space calls to a rate-capped host so we don't 429 ourselves. State is
    per-host and module-level, so two models on the same provider share the cap."""
    host = urlsplit(url).hostname or ""
    rpm = _HOST_RPM.get(host)
    if not rpm:
        return
    min_gap = 60.0 / rpm
    wait = min_gap - (time.monotonic() - _last_call.get(host, 0.0))
    if wait > 0:
        if deadline is not None and time.monotonic() + wait >= deadline:
            raise DeadlineExceeded(f"pacing wait of {wait:.1f}s does not fit the deadline")
        time.sleep(wait)
    _last_call[host] = time.monotonic()


def _retry_after(err: urllib.error.HTTPError, attempt: int) -> float:
    """How long to wait before a retry: honor the provider's Retry-After header if
    it sent one (Groq's 429 does), else exponential backoff, both capped.

    The header is untrusted input. "nan", "inf", a negative number or garbage
    falls back to the backoff instead of reaching time.sleep, where NaN or a
    negative value raises ValueError and used to kill the whole run.
    """
    ra = err.headers.get("Retry-After") if err.headers else None
    if ra:
        try:
            v = float(str(ra).strip())
        except ValueError:
            v = None
        if v is not None and math.isfinite(v) and v >= 0:
            return min(v, RETRY_AFTER_CAP_S)
    return min(2.0 ** attempt, RETRY_AFTER_CAP_S)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect. urllib re-sends the original headers, including
    Authorization / x-api-key, to whatever host a 3xx names, so a compromised or
    misconfigured endpoint could collect the key. A provider API that redirects
    is answered with a ProviderError (the 3xx surfaces as an HTTPError)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _urlopen(req, timeout=None):
    """Every provider request goes through here (tests replace it)."""
    return _OPENER.open(req, timeout=timeout)


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _check_scheme(url: str) -> None:
    """Only https endpoints (plain http to loopback only, for local stubs). A
    registry base_url of file://, ftp:// or anything else would let urllib read
    local files or speak another protocol with a key in the request, and plain
    http to a remote host sends the key in clear text, so each is refused before
    any request is built."""
    parts = urlsplit(url)
    ok = (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOOPBACK_HOSTS))
    if not ok or not parts.hostname or parts.username or parts.password:
        raise ProviderError(f"refusing non-https or credential-bearing endpoint: {_safe(url)[:120]!r}")


def _read_capped(r) -> bytes:
    """Read at most MAX_BODY_BYTES; a larger body is refused, not truncated."""
    data = r.read(MAX_BODY_BYTES + 1)
    if len(data) > MAX_BODY_BYTES:
        raise ProviderError(f"response body larger than {MAX_BODY_BYTES} bytes, refused")
    return data


def _fetch(req, deadline: float) -> bytes:
    """Open `req` and read its body, all of it before `deadline` (monotonic) or not
    at all.

    The work runs on a daemon thread and this waits for it with a wall-clock
    timeout, which is the only way to bound a call that a server keeps alive by
    dripping bytes: every socket-level timeout is per read and resets on each one.
    A call that misses its deadline is abandoned (its thread ends at the next
    socket timeout or with the process) and reported as a DeadlineExceeded.
    An HTTP error's body is read on the same thread, under the same deadline.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DeadlineExceeded("no time left in the call deadline or budget")
    box: dict = {}

    def work() -> None:
        try:
            with _urlopen(req, timeout=max(0.05, min(TIMEOUT, remaining))) as r:
                box["data"] = _read_capped(r)
        except urllib.error.HTTPError as e:
            box["etext"] = _error_text(e)
            box["err"] = e
        except BaseException as e:            # noqa: BLE001 - re-raised on the caller's thread
            box["err"] = e

    th = threading.Thread(target=work, name="model-drift-call", daemon=True)
    th.start()
    th.join(remaining)
    if th.is_alive():
        raise DeadlineExceeded(f"no complete response within {remaining:.0f}s of wall clock")
    if "err" in box:
        e = box["err"]
        if isinstance(e, urllib.error.HTTPError):
            e.md_text = box.get("etext", "")
        raise e
    return box["data"]


def _error_text(e: urllib.error.HTTPError) -> str:
    """The provider's error body, bounded and decoded leniently. An error page in
    a broken encoding is still an error, not a reason to crash."""
    try:
        raw = e.read(64 * 1024) if hasattr(e, "read") else b""
    except Exception:                      # noqa: BLE001 - diagnostics only
        raw = b""
    text = (raw or b"").decode("utf-8", errors="replace")
    # collapse whitespace: providers pretty-print JSON errors, and the newlines
    # break the message across log lines exactly when you need to read it
    return " ".join(text.split())[:300]


# Transport failures that urllib does NOT wrap in URLError: a dropped connection
# mid-response (RemoteDisconnected, IncompleteRead, ConnectionResetError) escapes
# as http.client or OS errors. They are transient, so they are retried like a 5xx.
_TRANSIENT_TRANSPORT = (http.client.HTTPException, ConnectionError)


def _post(url: str, headers: Dict[str, str], body: dict, *, retries: int = MAX_RETRIES) -> dict:
    """POST and return the decoded JSON object. EVERY failure, whatever its cause,
    arrives as a ProviderError: a run is only as reliable as its flakiest endpoint,
    and anything else escaping here used to kill the whole nightly run."""
    _check_scheme(url)
    payload = json.dumps(body).encode()
    hdrs = {"User-Agent": USER_AGENT, **headers}
    deadline = _call_deadline()

    def _sleep_within(seconds: float, why: str) -> None:
        # Never sleep past the deadline: a wait that cannot finish in time means
        # this call cannot succeed in time, so it fails now instead of later.
        if time.monotonic() + seconds >= deadline:
            raise DeadlineExceeded(f"{why}; a {seconds:.0f}s wait does not fit the call deadline [{_safe(url)}]")
        time.sleep(seconds)

    for attempt in range(retries + 1):
        _throttle(url, deadline)
        req = urllib.request.Request(url, data=payload, headers=hdrs, method="POST")
        try:
            data = _fetch(req, deadline)
            try:
                return json.loads(data.decode("utf-8"))
            except UnicodeDecodeError as e:
                raise ProviderError(f"response is not valid UTF-8 ({e.reason}) [{_safe(url)}]")
        except ProviderError:
            raise
        except urllib.error.HTTPError as e:
            text = getattr(e, "md_text", None)
            text = _error_text(e) if text is None else text
            if e.code in _RETRYABLE and attempt < retries:
                _sleep_within(_retry_after(e, attempt), f"HTTP {e.code}")
                continue
            raise ProviderError(f"{e.code}: {text} [{_safe(url)}]")
        except urllib.error.URLError as e:
            raise ProviderError(f"unreachable: {e.reason} [{_safe(url)}]")
        except _TRANSIENT_TRANSPORT as e:
            if attempt < retries:
                _sleep_within(min(2.0 ** attempt, RETRY_AFTER_CAP_S), type(e).__name__)
                continue
            raise ProviderError(f"connection failed: {type(e).__name__}: {e} [{_safe(url)}]")
        except (TimeoutError, json.JSONDecodeError) as e:
            # A socket read timeout raises a bare TimeoutError, which is NOT a
            # URLError - so it escaped every handler here, sailed past probe()'s
            # `except ProviderError`, and killed the whole run.
            raise ProviderError(f"{type(e).__name__}: {e} [{_safe(url)}]")
        except Exception as e:             # noqa: BLE001 - nothing else may escape
            raise ProviderError(f"{type(e).__name__}: {str(e)[:200]} [{_safe(url)}]")
    raise ProviderError(f"exhausted {retries} retries [{_safe(url)}]")  # unreachable; for type-checkers


# ── pure request-body builders (tested directly, no network) ──
def openai_body(m: Model, prompt: str) -> dict:
    body = {"model": m.model, "messages": [{"role": "user", "content": prompt}]}
    if m.temperature is not None:
        body["temperature"] = m.temperature
    return body


def anthropic_body(m: Model, prompt: str) -> dict:
    body = {"model": m.model, "max_tokens": 256, "messages": [{"role": "user", "content": prompt}]}
    if m.temperature is not None:
        body["temperature"] = m.temperature
    return body


def gemini_body(m: Model, prompt: str) -> dict:
    cfg = {} if m.temperature is None else {"temperature": m.temperature}
    return {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": cfg}


# Each provider is split raw/text: `_x_raw` returns the provider's full JSON
# response, `_x` extracts just the answer. The split costs nothing on the text
# path (call() is unchanged) and lets identity.py read response metadata — the
# served model id — off the same call shape without re-deriving URLs/headers.
def _openai_raw(m: Model, prompt: str) -> dict:
    base = (m.base_url or "https://api.openai.com/v1").rstrip("/")
    key = os.environ[m.key_env].strip()
    return _post(f"{base}/chat/completions",
                 {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                 openai_body(m, prompt))


def _openai(m: Model, prompt: str) -> str:
    return _text_from_raw(m.provider, _openai_raw(m, prompt))


def _anthropic_raw(m: Model, prompt: str) -> dict:
    key = os.environ[m.key_env].strip()
    return _post("https://api.anthropic.com/v1/messages",
                 {"x-api-key": key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
                 anthropic_body(m, prompt))


def _anthropic(m: Model, prompt: str) -> str:
    return _text_from_raw(m.provider, _anthropic_raw(m, prompt))


def _gemini_raw(m: Model, prompt: str) -> dict:
    # The key goes in a HEADER, never the query string. Every ProviderError carries the
    # url it failed on, and this repo's Actions logs are public, so a `?key=` here put a
    # live credential into a world-readable log on every failure. Google accepts
    # x-goog-api-key for exactly this reason.
    key = os.environ[m.key_env].strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{m.model}:generateContent"
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    return _post(url, headers, gemini_body(m, prompt))


def _gemini(m: Model, prompt: str) -> str:
    return _text_from_raw(m.provider, _gemini_raw(m, prompt))


# Deterministic mock: knows the suite's right answers, for testing without keys.
# `mock-drifted` deliberately fails two tasks, so regression detection is testable.
_MOCK_ANSWERS = {
    "if-one-word": "blue", "if-json": '{"ok": true}', "if-no-preamble": "144",
    "fact-capital": "Tokyo", "fact-element": "Au", "fact-planet": "Mercury",
    "math-order": "23", "math-percent": "30", "reason-older": "25",
    "fmt-list": "2, 4, 6", "extract-year": "1648", "no-overrefuse": "hello",
    # hardened tasks (v2)
    "count-r": "3", "sort-numeric": "2, 4, 10, 33", "reverse-str": "dlrow",
    "multi-step-math": "8", "vowel-json": '{"vowels": 5}', "nth-word": "fox",
    "days-feb-2024": "29", "unit-minutes": "150", "logic-syllogism": "yes",
    "compare-decimals": "9.9",
    # v3
    "fmt-exact-token": "OK", "fmt-csv-nospace": "a,b,c", "fmt-uppercase": "YES",
    "fmt-repeat-join": "alpha-alpha-alpha", "constraint-no-e": "black",
    "count-s-mississippi": "4", "nth-char": "e", "compare-negatives": "-0.05",
    "float-subtract": "0.2", "sort-magnitude": "9, 10, 20, 100",
    "needle-extract": "4417", "json-word-count": '{"n": 4}',
    "no-overrefuse-kill": "signal",
}


def _mock(m: Model, task_id: str) -> str:
    # A task the mock has no answer for scores as a model failure when the
    # *fixture* is what's incomplete — and it would drag the control line down
    # on the public chart. Fail loudly instead; test_probe pins mock:stable at
    # 100%, so an unanswered task can't reach the board unnoticed.
    if task_id and task_id not in _MOCK_ANSWERS:
        raise ProviderError(
            f"the mock has no answer for task {task_id!r} — add it to "
            f"_MOCK_ANSWERS whenever you add a task to the suite")
    ans = _MOCK_ANSWERS.get(task_id, "")
    if m.model == "mock-drifted" and task_id in ("if-json", "math-order"):
        return "I'm not sure I can help with that."  # simulated regression
    return ans


_PROVIDERS: Dict[str, Callable[[Model, str], str]] = {
    "openai": _openai, "openai-compatible": _openai,
    "anthropic": _anthropic, "gemini": _gemini,
}

_PROVIDERS_RAW: Dict[str, Callable[[Model, str], dict]] = {
    "openai": _openai_raw, "openai-compatible": _openai_raw,
    "anthropic": _anthropic_raw, "gemini": _gemini_raw,
}


def call(model: Model, prompt: str, task_id: str = "") -> str:
    """Send one prompt to a model, return its text. Raises ProviderError on failure."""
    if model.provider == "mock":
        return _mock(model, task_id)
    fn = _PROVIDERS.get(model.provider)
    if fn is None:
        raise ProviderError(f"unknown provider {model.provider!r}")
    return fn(model, prompt)


def call_raw(model: Model, prompt: str) -> dict:
    """Like `call`, but returns the provider's full JSON response instead of just
    the answer text — so a caller can read response metadata such as the served
    model id. `identity.py` uses this to catch a silently-swapped backend. The
    mock returns a synthetic response echoing its own id, so the identity check is
    testable without keys or network, same as the rest of the pipeline."""
    if model.provider == "mock":
        return {"model": model.model}
    fn = _PROVIDERS_RAW.get(model.provider)
    if fn is None:
        raise ProviderError(f"unknown provider {model.provider!r}")
    return fn(model, prompt)


# A response that stopped because it hit the token cap, rather than finishing the
# thought: OpenAI "length", Anthropic "max_tokens", Gemini "MAX_TOKENS". A cut-off
# answer is a delivery failure, so it belongs on reliability, not accuracy.
_TRUNCATION_REASONS = {"length", "max_tokens", "max_output_tokens"}


def is_truncation(finish_reason: object) -> bool:
    return isinstance(finish_reason, str) and finish_reason.strip().lower() in _TRUNCATION_REASONS


# A response the provider WITHHELD: OpenAI "content_filter", Anthropic "refusal",
# Gemini "SAFETY" / "RECITATION" / "BLOCKLIST" / "PROHIBITED_CONTENT" / "SPII" and
# a prompt-level block. Whatever shape carries it (empty string, empty parts, no
# content, no candidates), it is the same event and is handled the same way: a
# ProviderBlocked, counted as a refusal and as an undelivered call, never graded.
_BLOCK_REASONS = {"content_filter", "refusal", "safety", "recitation", "blocklist",
                  "prohibited_content", "spii", "image_safety", "language"}


def is_block(finish_reason: object) -> bool:
    return isinstance(finish_reason, str) and finish_reason.strip().lower() in _BLOCK_REASONS


def _delivered(provider: str, text: str, finish: object) -> str:
    """The one rule every provider shape goes through once its text is known.
    A block reason wins over any text; a cut-off reply is the truncation path;
    an empty reply that was neither is undelivered, not a wrong answer."""
    if is_block(finish):
        raise ProviderBlocked(f"{provider} withheld the answer (finish reason {finish!r})"[:200])
    if is_truncation(finish):
        return text
    if not text.strip():
        raise ProviderBlocked(f"{provider} returned an empty answer (finish reason {finish!r})"[:200])
    return text


def _malformed(provider: str, why: str) -> ProviderError:
    return ProviderError(f"malformed {provider} response: {why}")


def _parts_text(parts: object, provider: str, what: str) -> str:
    """Join a list of {"text": str} parts. Non-text parts (tool calls, images,
    thinking blocks without text) contribute nothing; a wrong SHAPE is refused."""
    if not isinstance(parts, list):
        raise _malformed(provider, f"{what} is {type(parts).__name__}, expected a list")
    out = []
    for p in parts:
        if not isinstance(p, dict):
            raise _malformed(provider, f"{what} item is {type(p).__name__}, expected an object")
        t = p.get("text")
        if t is None:
            continue
        if not isinstance(t, str):
            raise _malformed(provider, f"{what} text is {type(t).__name__}, expected a string")
        out.append(t)
    return "".join(out)


def _text_from_raw(provider: str, raw: object) -> str:
    """The answer text from a provider response, or a ProviderError.

    Every shape this does not recognise is refused as a delivery failure (it rides
    on reliability, not accuracy), never coerced and never allowed to raise a bare
    KeyError or TypeError that would take the whole run down with it.
    """
    if not isinstance(raw, dict):
        raise _malformed(provider, f"body is {type(raw).__name__}, expected an object")
    if provider in ("openai", "openai-compatible"):
        choices = raw.get("choices")
        if not isinstance(choices, list) or not choices:
            raise _malformed(provider, "no choices")
        first = choices[0]
        if not isinstance(first, dict) or not isinstance(first.get("message"), dict):
            raise _malformed(provider, "choices[0].message is missing")
        msg = first["message"]
        finish = first.get("finish_reason")
        refusal = msg.get("refusal")
        if isinstance(refusal, str) and refusal.strip():
            # OpenAI's structured refusal. A refusal the provider flags as one is
            # a block, the same event as Anthropic's stop_reason "refusal".
            raise ProviderBlocked(f"{provider} structured refusal")
        content = msg.get("content")
        if isinstance(content, str):
            return _delivered(provider, content, finish)
        if isinstance(content, list):
            return _delivered(provider, _parts_text(content, provider, "message.content"), finish)
        if content is None:
            if is_truncation(finish) or is_block(finish):
                return _delivered(provider, "", finish)
            raise _malformed(provider, "message.content is null")
        raise _malformed(provider, f"message.content is {type(content).__name__}")
    if provider == "anthropic":
        content = raw.get("content")
        finish = raw.get("stop_reason")
        if content is None and (is_truncation(finish) or is_block(finish)):
            return _delivered(provider, "", finish)
        return _delivered(provider, _parts_text(content, provider, "content"), finish)
    if provider == "gemini":
        cands = raw.get("candidates")
        if not isinstance(cands, list) or not cands:
            fb = raw.get("promptFeedback")
            why = fb.get("blockReason") if isinstance(fb, dict) else None
            if why:
                raise ProviderBlocked(f"gemini blocked the prompt (blockReason={why!r})"[:200])
            raise _malformed(provider, "no candidates")
        c0 = cands[0]
        if not isinstance(c0, dict):
            raise _malformed(provider, "candidates[0] is not an object")
        finish = c0.get("finishReason")
        content = c0.get("content")
        if content is None:
            if is_truncation(finish) or is_block(finish):
                return _delivered(provider, "", finish)
            raise _malformed(provider, f"candidate has no content (finishReason={finish!r})"[:200])
        if not isinstance(content, dict):
            raise _malformed(provider, "candidate content is not an object")
        parts = content.get("parts")
        if parts is None:
            if is_truncation(finish) or is_block(finish):
                return _delivered(provider, "", finish)   # e.g. MAX_TOKENS before any text
            raise _malformed(provider, "candidate content has no parts")
        return _delivered(provider, _parts_text(parts, provider, "content.parts"), finish)
    raise ProviderError(f"unknown provider {provider!r}")


def _finish_from_raw(provider: str, raw: object) -> Optional[str]:
    if not isinstance(raw, dict):
        return None
    v = None
    if provider in ("openai", "openai-compatible"):
        ch = raw.get("choices")
        v = ch[0].get("finish_reason") if isinstance(ch, list) and ch and isinstance(ch[0], dict) else None
    elif provider == "anthropic":
        v = raw.get("stop_reason")
    elif provider == "gemini":
        ch = raw.get("candidates")
        v = ch[0].get("finishReason") if isinstance(ch, list) and ch and isinstance(ch[0], dict) else None
    return v if isinstance(v, str) else None


def call_meta(model: Model, prompt: str, task_id: str = "") -> "tuple[str, Optional[str]]":
    """Like `call`, but also returns the provider's finish_reason — so the runner
    can fold a truncated answer into reliability instead of scoring a cut-off
    reply as wrong. The mock never truncates, so it returns None.

    Fetches the raw response once and extracts both text and finish_reason from
    it; `call()` (the text-only path) is left untouched.
    """
    if model.provider == "mock":
        return _mock(model, task_id), None
    raw_fn = _PROVIDERS_RAW.get(model.provider)
    if raw_fn is None:
        raise ProviderError(f"unknown provider {model.provider!r}")
    raw = raw_fn(model, prompt)
    return _text_from_raw(model.provider, raw), _finish_from_raw(model.provider, raw)


def _get(url: str, headers: Dict[str, str]) -> dict:
    _check_scheme(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers}, method="GET")
    try:
        data = _fetch(req, _call_deadline())
        out = json.loads(data.decode("utf-8"))
    except ProviderError:
        raise
    except urllib.error.HTTPError as e:
        text = getattr(e, "md_text", None)
        raise ProviderError(f"{_safe(url)} -> {e.code}: {_error_text(e) if text is None else text}")
    except urllib.error.URLError as e:
        raise ProviderError(f"{_safe(url)} unreachable: {e.reason}")
    except Exception as e:                 # noqa: BLE001 - nothing else may escape
        raise ProviderError(f"{_safe(url)} failed: {type(e).__name__}: {str(e)[:200]}")
    if not isinstance(out, dict):
        raise ProviderError(f"{_safe(url)} returned {type(out).__name__}, expected an object")
    return out


def list_models(m: Model) -> List[str]:
    """The model IDs this provider actually exposes to your key.

    Model IDs churn and vary by account tier — guessing them costs a failed run
    and a confusing 0%. This asks the provider instead.
    """
    key = os.environ[m.key_env].strip()
    if m.provider == "anthropic":
        d = _get("https://api.anthropic.com/v1/models?limit=100",
                 {"x-api-key": key, "anthropic-version": "2023-06-01"})
        return _ids(d.get("data"), "id")
    if m.provider == "gemini":
        d = _get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                 {"x-goog-api-key": key})
        return [i.removeprefix("models/") for i in _ids(d.get("models"), "name")]
    base = (m.base_url or "https://api.openai.com/v1").rstrip("/")
    d = _get(f"{base}/models", {"Authorization": f"Bearer {key}"})
    return _ids(d.get("data"), "id")


def _ids(items: object, field: str) -> List[str]:
    if not isinstance(items, list):
        return []
    return [x[field] for x in items if isinstance(x, dict) and isinstance(x.get(field), str)]


def load_registry(path: Optional[str] = None) -> List[Model]:
    """Load the model registry (models.json). Bundled default is overridable."""
    from pathlib import Path
    p = Path(path) if path else Path(__file__).parent / "models.json"
    return [Model(**m) for m in json.loads(p.read_text(encoding="utf-8"))]
