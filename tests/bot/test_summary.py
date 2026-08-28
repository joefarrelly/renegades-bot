from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from bot import groq_client
from bot.cogs.summary import (
    MAX_BATCH_CHARS,
    MAX_BATCHES,
    _batch_lines,
    _CachedSummary,
    _channel_unchanged,
    _footer,
    _render_lines,
    _SummaryCache,
    _SummaryError,
)


def _msg(
    content: str, name: str = "Alice", month: int = 3, day: int = 1, hour: int = 12
):
    return SimpleNamespace(
        clean_content=content,
        author=SimpleNamespace(display_name=name),
        created_at=datetime(2026, month, day, hour, 30, tzinfo=timezone.utc),
    )


def _cached(last_message_id: int = 0) -> _CachedSummary:
    return _CachedSummary(
        body="b", footer="f", jump_url="u", last_message_id=last_message_id
    )


class _FakeChannel:
    """Minimal channel exposing `history(limit=1)` for _channel_unchanged tests."""

    def __init__(self, newest_id: int | None) -> None:
        self._newest_id = newest_id

    def history(self, *, limit: int):
        async def _gen():
            if self._newest_id is not None:
                yield SimpleNamespace(id=self._newest_id)

        return _gen()


def test_render_lines_formats_and_skips_empty() -> None:
    lines = _render_lines([_msg("hello", "Bob", hour=9), _msg("   "), _msg("")])
    assert lines == ["[03-01 09:30] Bob: hello"]


def test_render_lines_truncates_an_overlong_line() -> None:
    (line,) = _render_lines([_msg("x" * (MAX_BATCH_CHARS * 2))])
    assert len(line) == MAX_BATCH_CHARS


def test_batch_lines_single_batch_keeps_order() -> None:
    lines = [f"line {i}" for i in range(20)]
    batches, used = _batch_lines(lines)
    assert len(batches) == 1
    assert batches[0].startswith("line 0")
    assert batches[0].endswith("line 19")
    assert used == 20


def test_batch_lines_splits_over_the_char_cap() -> None:
    lines = [f"U{i}: " + "x" * 490 for i in range(40)]  # ~20k chars -> 2 batches
    batches, used = _batch_lines(lines)
    assert len(batches) == 2
    assert "U0:" in batches[0]
    assert "U39:" in batches[1]
    assert "U0:" not in batches[1]
    assert used == 40


def test_batch_lines_errors_when_it_needs_too_many_batches() -> None:
    lines = [f"U{i}: " + "x" * 490 for i in range(400)]  # ~200k chars -> ~15 batches
    with pytest.raises(_SummaryError):
        _batch_lines(lines)


def test_batch_lines_fills_up_to_max_batches_without_error() -> None:
    lines = [f"U{i}: " + "x" * 490 for i in range(100)]  # ~49k chars -> 4 batches
    batches, used = _batch_lines(lines)
    assert 1 < len(batches) <= MAX_BATCHES
    assert used == 100


def test_footer_plain() -> None:
    assert _footer(5) == "5 messages summarised"


def test_footer_notes_batch_count() -> None:
    assert _footer(600, batches=4) == "600 messages summarised across 4 batches"


def test_summary_cache_returns_fresh_entry() -> None:
    cache = _SummaryCache(timedelta(minutes=5), capacity=8)
    value = _cached()

    cache.put((1, 2), value)

    assert cache.get((1, 2)) is value
    assert cache.get((1, 3)) is None


def test_summary_cache_expires_entry() -> None:
    cache = _SummaryCache(timedelta(seconds=-1), capacity=8)  # expired on put
    cache.put((1, 2), _cached())

    assert cache.get((1, 2)) is None
    assert cache._entries == {}  # pruned


def test_summary_cache_evicts_least_recently_used() -> None:
    cache = _SummaryCache(timedelta(minutes=5), capacity=2)
    cache.put((0, 0), _cached())
    cache.put((0, 1), _cached())
    cache.get((0, 0))  # touch (0, 0) so (0, 1) is now least recently used
    cache.put((0, 2), _cached())

    assert cache.get((0, 1)) is None
    assert cache.get((0, 0)) is not None
    assert cache.get((0, 2)) is not None


@pytest.mark.parametrize(
    ("newest_id", "last_seen", "expected"),
    [
        (100, 100, True),  # nothing newer than what we summarised
        (101, 100, False),  # a newer message arrived
        (99, 100, True),  # newest was deleted; still no unseen chat
        (None, 100, True),  # empty channel
    ],
)
async def test_channel_unchanged(newest_id, last_seen, expected) -> None:
    assert await _channel_unchanged(_FakeChannel(newest_id), last_seen) is expected


def _resp(headers: dict, text: str = ""):
    return SimpleNamespace(headers=headers, text=text)


def test_retry_after_prefers_header() -> None:
    assert groq_client._retry_after_seconds(_resp({"retry-after": "12"})) == 13.0


def test_retry_after_parses_body_when_no_header() -> None:
    body = '{"error":{"message":"... Please try again in 26.4s. ..."}}'
    assert groq_client._retry_after_seconds(_resp({}, body)) == pytest.approx(27.4)


def test_retry_after_caps_and_defaults() -> None:
    assert groq_client._retry_after_seconds(_resp({"retry-after": "999"})) == 65.0
    assert groq_client._retry_after_seconds(_resp({}, "no hint here")) == 30.0


def test_extract_summary_reads_content() -> None:
    data = {"choices": [{"message": {"content": "  - point one\n- point two  "}}]}
    assert groq_client._extract_summary(data) == "- point one\n- point two"


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"choices": []},
        {"choices": [{"message": {}}]},
        {"choices": [{"message": {"content": "   "}}]},
        {"choices": [{"message": {"content": None}}]},
    ],
)
def test_extract_summary_rejects_bad_payloads(data: dict) -> None:
    with pytest.raises(groq_client.GroqError):
        groq_client._extract_summary(data)
