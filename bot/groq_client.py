"""Thin client for Groq's chat-completions API (https://console.groq.com).

Groq exposes an OpenAI-compatible endpoint at `/openai/v1/chat/completions`; the free tier needs
only a bearer key (`GROQ_API_KEY`) with no billing setup. Used by `bot/cogs/summary.py` to turn a
channel transcript into a short catch-up summary. Kept provider-agnostic at the call site: swap
the URL/model/headers here to move to another provider without touching the cog.

Free-tier size limits are the awkward part. Plain chat models cap at 8,000 tokens per minute,
and Groq counts `prompt_tokens + max_tokens` against that on every request - so the transcript
plus the reserved output must stay well under 8k. `bot/cogs/summary.py` caps transcript length
to match; anything larger comes back as HTTP 413 and is surfaced as GroqPayloadTooLargeError.
A request that only briefly exceeds the per-minute budget gets HTTP 429; those are retried here,
waiting the interval Groq reports, so a multi-batch run isn't killed by one transient limit hit.
"""

import asyncio
import re

import httpx

API_URL = "https://api.groq.com/openai/v1/chat/completions"

# Groq retires model ids on notice; check https://console.groq.com/docs/models or the
# /openai/v1/models endpoint if this 404s. gpt-oss is a reasoning model - it spends part of the
# token budget on hidden reasoning (returned in a `reasoning` field we ignore), so reasoning_effort
# is kept low and max_tokens allows headroom for it on top of the ~350-token summary.
#
# Do not switch to `groq/compound-mini` to dodge the size limit: it routes to this same model and
# shares its 8k tokens-per-minute bucket (confirmed - a 429 for an over-limit compound-mini call
# names `openai/gpt-oss-120b`), while adding agentic-scaffold overhead that eats into the budget.
MODEL = "openai/gpt-oss-120b"

# Kept small on purpose: it is reserved against the 8k tokens-per-minute free-tier limit, so
# every token here is one fewer available for the transcript.
MAX_OUTPUT_TOKENS = 1000

# 429 retry behaviour. Cap the wait so a bad header can't stall a Discord interaction near its
# 15-minute limit.
MAX_RETRIES = 2
MAX_RETRY_WAIT = 65.0


class GroqError(Exception):
    """Raised when Groq returns a non-2xx response or an unusable payload."""


class GroqPayloadTooLargeError(GroqError):
    """Raised on HTTP 413 - the transcript plus reserved output exceeds the free-tier limit."""


async def summarise(api_key: str, system_prompt: str, transcript: str) -> str:
    """Return a plain-text summary of `transcript` produced under `system_prompt`.

    Retries HTTP 429 up to `MAX_RETRIES` times, waiting the interval Groq reports.

    Raises:
        GroqPayloadTooLargeError: the request was too big for the free tier (HTTP 413).
        GroqError: any other HTTP error, timeout, or a response missing message content.
    """
    payload = {
        "model": MODEL,
        "temperature": 0.3,
        "max_tokens": MAX_OUTPUT_TOKENS,
        "reasoning_effort": "low",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": transcript},
        ],
    }
    headers = {"Authorization": f"Bearer {api_key}"}

    async with httpx.AsyncClient(timeout=60) as client:
        for attempt in range(MAX_RETRIES + 1):
            try:
                resp = await client.post(API_URL, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                raise GroqError(f"Could not reach Groq: {exc}") from exc

            if resp.status_code == 429 and attempt < MAX_RETRIES:
                await asyncio.sleep(_retry_after_seconds(resp))
                continue
            break

    if resp.status_code == 413:
        raise GroqPayloadTooLargeError(f"Groq returned 413: {resp.text[:300]}")
    if resp.status_code != 200:
        raise GroqError(f"Groq returned {resp.status_code}: {resp.text[:300]}")

    try:
        data = resp.json()
    except ValueError as exc:
        raise GroqError(f"Groq response was not JSON: {exc}") from exc
    return _extract_summary(data)


def _retry_after_seconds(resp: httpx.Response) -> float:
    """Seconds to wait before retrying a 429, from the `retry-after` header or the error body."""
    header = resp.headers.get("retry-after")
    if header:
        try:
            return min(float(header) + 1.0, MAX_RETRY_WAIT)
        except ValueError:
            pass
    match = re.search(r"try again in ([\d.]+)s", resp.text)
    if match:
        return min(float(match.group(1)) + 1.0, MAX_RETRY_WAIT)
    return 30.0


def _extract_summary(data: dict) -> str:
    """Pull the assistant message text out of a chat-completions payload.

    Raises:
        GroqError: if the expected `choices[0].message.content` path is missing or empty.
    """
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise GroqError(f"Unexpected Groq response shape: {exc}") from exc

    text = (content or "").strip()
    if not text:
        raise GroqError("Groq returned an empty summary.")
    return text
