"""
Thin wrapper around an OpenAI-compatible chat completions API.

Provider-agnostic by design: Groq, OpenAI, Together, Fireworks, or even a
local Ollama instance running its /v1 compatibility layer all speak the
same request/response shape at POST {LLM_BASE_URL}/chat/completions with
an `Authorization: Bearer {LLM_API_KEY}` header. Switching providers is
just an env var change (LLM_PROVIDER / LLM_MODEL / LLM_API_KEY /
LLM_BASE_URL in config.py) — nothing in rag.py, chat.py, or
chat_commands.py needs to change.

IMPORTANT: this file only ever explains/discusses issues. It NEVER
generates a patch, a line number, or a file change — those are computed
deterministically in fix_planner.py/patch_generator.py. See those files'
docstrings for why (spec sections 12/23: never trust generative output
for the actual code change).

Both chat functions fail SOFTLY (return a message) rather than crashing
the whole API request if the provider is unreachable or misconfigured —
analysis and fixing should still work even without an LLM configured.

COST/RATE CONTROLS (added)
---------------------------
1. max_tokens is now ALWAYS sent, not left to the provider's default
   (some providers default to very large — occasionally "no limit" —
   completion budgets). Every caller in this codebase asks for short,
   bounded output (a one-word slug, a two-section <120-word explanation,
   a short chat reply), so the ceiling below is generous for those use
   cases while still capping worst-case cost/latency per call if a model
   ever ignores its prompt instructions and rambles.
2. _LLM_CONCURRENCY_LIMIT bounds how many chat-completions requests can
   be in flight AT ONCE across the whole process, regardless of how many
   threads try to call in.
3. _RequestPacer proactively throttles to LLM_MAX_REQUESTS_PER_MINUTE
   outbound calls/minute, process-wide. This is the piece concurrency
   capping alone doesn't give you: 4 concurrent workers each finishing a
   call in ~1s can still easily produce 100+ calls/minute, well past a
   free-tier provider's own RPM limit. rate_limit.py's per-minute counter
   only throttles INCOMING requests to our API's LLM-calling endpoints —
   it has no visibility into fix_loop.py's attempt_validated_fix_all(),
   which can fan a SINGLE /api/fix-all call out into one outbound LLM
   call per rename_scoped_class issue, across up to 12 worker threads.
   This pacer is what actually keeps that fan-out under the provider's
   real limit instead of just queuing it locally and still bursting.
4. On a 429 (rate limited) or 5xx (transient) response, retry up to
   LLM_MAX_RETRIES times, honoring the provider's Retry-After header when
   given (falling back to exponential backoff otherwise), instead of
   immediately soft-failing. Without this, a single transient 429 during
   a bulk run was being treated as a hard "no AI suggestion" for that
   issue — indistinguishable from the model genuinely being unavailable —
   which wastes the whole attempt rather than just waiting a beat and
   trying again.
"""
import random
import threading
import time
from typing import List, Optional

import requests

from .config import (
    LLM_PROVIDER, LLM_MODEL, LLM_API_KEY, LLM_BASE_URL, OLLAMA_BASE_URL,
    OLLAMA_EMBED_MODEL, LLM_MAX_REQUESTS_PER_MINUTE, LLM_MAX_TOKENS_PER_MINUTE,
    LLM_MAX_RETRIES,
)

# Hard ceiling on completion length per call. Overridable via config if a
# future caller genuinely needs longer output — none currently do.
DEFAULT_MAX_TOKENS = 400

# How many chat-completions calls may be in flight at once, process-wide.
# Deliberately modest: this is a queuing limit for OUR outbound burst, not
# a throughput target — the provider's own per-minute/per-second limits
# are the real ceiling, and a small number here just keeps us from
# slamming all of them open simultaneously during a bulk fix-all run.
_LLM_CONCURRENCY_LIMIT = 4
_llm_semaphore = threading.Semaphore(_LLM_CONCURRENCY_LIMIT)


def _estimate_tokens(text: str) -> int:
    """Cheap token-count estimate (~4 chars/token for English text) — no
    tokenizer dependency for this codebase's provider, and the pacer only
    needs to be roughly right to stay under the provider's TPM ceiling,
    not exact. Errs slightly high (rounds up) since overestimating just
    costs a little throughput, while underestimating risks the exact 429s
    this exists to prevent."""
    return max(1, (len(text) // 4) + 1)


class _RequestPacer:
    """Sliding-window rate limiter over BOTH requests/minute AND
    tokens/minute. Blocks the calling thread until issuing another
    request would keep the process under both ceilings in any trailing
    60s window. Process-wide and thread-safe.

    Tracking tokens matters as much as tracking requests: a provider's
    TPM ceiling is often far tighter relative to how this codebase
    actually calls it than its RPM ceiling is (see config.py's
    LLM_MAX_TOKENS_PER_MINUTE for the concrete numbers) — pacing by
    request count alone still bursts straight through a token budget when
    each request's prompt runs a few hundred tokens."""

    def __init__(self, max_requests_per_minute: int, max_tokens_per_minute: int):
        self.max_requests_per_minute = max(1, max_requests_per_minute)
        self.max_tokens_per_minute = max(1, max_tokens_per_minute)
        self._request_times: List[float] = []
        self._token_events: List[tuple] = []  # (timestamp, token_count)
        self._lock = threading.Lock()

    def wait_for_slot(self, estimated_tokens: int) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                cutoff = now - 60
                self._request_times = [t for t in self._request_times if t > cutoff]
                self._token_events = [(t, n) for t, n in self._token_events if t > cutoff]

                tokens_in_window = sum(n for _, n in self._token_events)
                requests_ok = len(self._request_times) < self.max_requests_per_minute
                tokens_ok = tokens_in_window + estimated_tokens <= self.max_tokens_per_minute

                if requests_ok and tokens_ok:
                    self._request_times.append(now)
                    self._token_events.append((now, estimated_tokens))
                    return

                # Wait until whichever constraint is binding has room —
                # i.e. until its oldest entry ages out of the window.
                candidates = []
                if not requests_ok and self._request_times:
                    candidates.append(60 - (now - self._request_times[0]))
                if not tokens_ok and self._token_events:
                    candidates.append(60 - (now - self._token_events[0][0]))
                sleep_for = min(candidates) if candidates else 1.0
            time.sleep(max(sleep_for, 0.05))


_pacer = _RequestPacer(LLM_MAX_REQUESTS_PER_MINUTE, LLM_MAX_TOKENS_PER_MINUTE)


def _post_with_retry(payload: dict, headers: dict, estimated_tokens: int):
    """POSTs the chat-completions request, retrying on 429/5xx per
    LLM_MAX_RETRIES. Returns the successful Response, or re-raises the
    last exception/HTTPError once retries are exhausted."""
    last_exc = None
    for attempt in range(LLM_MAX_RETRIES + 1):
        _pacer.wait_for_slot(estimated_tokens)
        try:
            with _llm_semaphore:
                resp = requests.post(
                    f"{LLM_BASE_URL}/chat/completions", json=payload, headers=headers, timeout=60
                )
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt >= LLM_MAX_RETRIES:
                    resp.raise_for_status()
                retry_after = resp.headers.get("Retry-After")
                if retry_after is not None:
                    try:
                        delay = float(retry_after)
                    except ValueError:
                        delay = 2 ** attempt
                else:
                    # Exponential backoff with jitter — avoids every
                    # waiting worker thread retrying in lockstep.
                    delay = (2 ** attempt) + random.uniform(0, 0.5)
                time.sleep(delay)
                continue
            resp.raise_for_status()
            return resp
        except requests.exceptions.RequestException as e:
            last_exc = e
            if attempt >= LLM_MAX_RETRIES:
                raise
            time.sleep((2 ** attempt) + random.uniform(0, 0.5))
    if last_exc:
        raise last_exc
    raise RuntimeError("unreachable")  # pragma: no cover


def _chat_completions_request(messages: List[dict], max_tokens: int = DEFAULT_MAX_TOKENS) -> str:
    if not LLM_API_KEY:
        return (
            f"[AI explanation unavailable — LLM_API_KEY is not set for provider "
            f"'{LLM_PROVIDER}'. Set LLM_API_KEY (and LLM_MODEL/LLM_BASE_URL if using "
            f"a non-default provider) as environment variables.]"
        )

    payload = {"model": LLM_MODEL, "messages": messages, "max_tokens": max_tokens}
    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
    }

    # Estimate this call's token footprint against the TPM budget: the
    # prompt text itself, plus max_tokens reserved for the completion
    # (providers count both input and output tokens toward TPM, and we
    # don't know the actual completion length until after the call).
    prompt_chars = sum(len(m.get("content", "")) for m in messages)
    estimated_tokens = _estimate_tokens("x" * prompt_chars) + max_tokens

    try:
        resp = _post_with_retry(payload, headers, estimated_tokens)
        data = resp.json()
        return data["choices"][0]["message"]["content"].strip()
    except requests.exceptions.ConnectionError:
        return (
            f"[AI explanation unavailable — could not connect to {LLM_PROVIDER} at "
            f"{LLM_BASE_URL}. Check LLM_BASE_URL and your network connection.]"
        )
    except requests.exceptions.Timeout:
        return f"[AI explanation timed out contacting {LLM_PROVIDER}.]"
    except requests.exceptions.HTTPError as e:
        status = e.response.status_code if e.response is not None else "?"
        detail = ""
        try:
            detail = e.response.json().get("error", {}).get("message", "")
        except Exception:
            pass
        return f"[AI explanation failed — {LLM_PROVIDER} returned HTTP {status}: {detail or e}]"
    except (KeyError, IndexError, ValueError):
        return f"[AI explanation failed — unexpected response shape from {LLM_PROVIDER}.]"
    except requests.exceptions.RequestException as e:
        return f"[AI explanation failed: {e}]"


def call_llm_chat(prompt: str, system: Optional[str] = None, max_tokens: int = DEFAULT_MAX_TOKENS) -> str:
    """Single-turn helper — used by rag.py's explain_issue() (two short
    sections, ~120 words each -> default cap is plenty) and
    ai_rename_suggester.py (a single short slug -> callers there pass a
    much smaller max_tokens, see that module)."""
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return _chat_completions_request(messages, max_tokens=max_tokens)


def call_llm_chat_conversation(messages: List[dict], max_tokens: int = DEFAULT_MAX_TOKENS) -> str:
    """
    Multi-turn version, used by chat.py's continue_chat(). The model sees
    the whole conversation, not just the latest message.
    messages: [{"role": "system"|"user"|"assistant", "content": "..."}]
    """
    return _chat_completions_request(messages, max_tokens=max_tokens)


def call_ollama_embedding(text: str) -> List[float]:
    """
    Embeddings for the OPTIONAL RAG retrieval layer (vector_store.py) —
    kept on a local Ollama instance since Groq/most fast-inference
    providers don't serve embeddings. Raises on failure (unlike the chat
    functions above) — the caller (vector_store.py / main.py) already
    catches this and skips RAG retrieval entirely rather than crashing;
    explanations still work fine off the Phase 4 structured context alone.
    """
    payload = {"model": OLLAMA_EMBED_MODEL, "prompt": text}
    resp = requests.post(f"{OLLAMA_BASE_URL}/api/embeddings", json=payload, timeout=60)
    resp.raise_for_status()
    return resp.json()["embedding"]


# Backward-compatible aliases (old names, in case anything external still
# imports them) — prefer call_llm_chat / call_llm_chat_conversation above.
call_ollama_chat = call_llm_chat
call_ollama_chat_conversation = call_llm_chat_conversation
