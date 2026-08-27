"""`/summary <message_id>` - an officer-only channel catch-up.

Reads every message in the current channel from a given message up to now, feeds the transcript
to Groq (see `bot/groq_client.py`), and replies with a short bulleted summary. Ephemeral by
default; `public: true` posts it visibly in the channel, and `dm_to` also sends it to that
member's DMs.

Groq's free tier only lets ~8k tokens through per minute, so a long backlog is summarised in
batches: each batch (oldest first) is summarised on its own, then those partial summaries are
merged into one. Batches are spaced out to stay under the rate limit, so a multi-batch run takes
a few minutes and posts progress updates. If the backlog needs more than `MAX_BATCHES` batches
the command errors and asks for a more recent starting message rather than silently dropping the
oldest chat.

Generated summaries are cached per (channel, anchor message) so sending the same catch-up to
several people, or re-running it later, doesn't re-do the fetch and the Groq calls. A cache hit
is only reused after one cheap `history(limit=1)` call confirms no newer message exists; if the
channel has moved on, it regenerates. Entries also expire after `CACHE_TTL` (a backstop for
edits, which don't change the newest-message id) and the cache is capped and cleared on restart.

Reading historical message text needs the privileged Message Content intent - enabled in
`bot/main.py` and in the Discord Developer Portal for both bot applications.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

import discord
from discord import app_commands
from discord.ext import commands

from bot import groq_client
from bot.checks import is_officer
from bot.config import settings

log = logging.getLogger(__name__)

# Upper bound on messages pulled after the anchor. Comfortably above what MAX_BATCHES batches can
# hold, so the batcher is what rejects an oversized backlog; if this cap is somehow hit exactly,
# the command errors rather than summarising a silently truncated history.
MAX_MESSAGES = 2000

# Per-batch character cap. Chat with timestamps/names tokenises densely (~2.9 chars/token), and
# a batch plus its reserved output must fit Groq's 8k tokens-per-minute free-tier limit, so this
# lands around 4.8k prompt tokens - roughly 150-200 messages.
MAX_BATCH_CHARS = 14_000

# Most batches to process for one summary. Beyond this the command errors. Four batches is
# ~700-1000 messages and ~4 minutes of wall time (see GROQ_COOLDOWN).
MAX_BATCHES = 4

# Seconds to wait between Groq calls in a multi-batch run, so the per-minute token bucket has
# refilled enough for the next batch.
GROQ_COOLDOWN = 55

# Freshness is normally decided by comparing the newest message id, so this TTL is just a
# backstop for message edits (which don't move that id) and a bound on stale entries.
CACHE_TTL = timedelta(hours=6)

# Most cache entries to keep; least-recently-used is evicted past this.
CACHE_CAPACITY = 128

SYSTEM_PROMPT = (
    "You summarise Discord chat logs for a World of Warcraft raiding guild so a member can catch "
    "up quickly. Write a concise summary as plain-text bullet points grouped by topic. Lead with "
    "anything needing a decision or follow-up, and name people when it matters. Skip idle banter, "
    "greetings and emotes. Keep it under 250 words. Do not use markdown headings or bold."
)

MAP_PROMPT = (
    "This is one part of a longer World of Warcraft guild Discord log. Pull out the substance as "
    "terse plain-text bullet points: decisions, plans, loot, raid notes, follow-ups, and who "
    "said what when it matters. Skip idle banter and greetings. No intro or outro line."
)

REDUCE_PROMPT = (
    "Below are partial summaries of consecutive parts of one World of Warcraft guild Discord "
    "conversation, oldest first, separated by '---'. Merge them into a single catch-up: "
    "plain-text bullet points grouped by topic, leading with anything needing a decision or "
    "follow-up, naming people when it matters. Remove duplication, keep it under 250 words, and "
    "do not use markdown headings or bold."
)

ProgressCallback = Callable[[str], Awaitable[None]]


class _CachedSummary(NamedTuple):
    body: str
    footer: str
    jump_url: str
    last_message_id: int


class _SummaryError(Exception):
    """Carries a user-facing message for the /summary command to relay back to the invoker."""


class _SummaryCache:
    """LRU + TTL cache of generated summaries, keyed by (channel_id, anchor_message_id)."""

    def __init__(self, ttl: timedelta, capacity: int) -> None:
        self._ttl = ttl
        self._capacity = capacity
        self._entries: dict[tuple[int, int], tuple[datetime, _CachedSummary]] = {}

    def get(self, key: tuple[int, int]) -> _CachedSummary | None:
        self._prune()
        hit = self._entries.pop(key, None)
        if hit is None:
            return None
        self._entries[key] = hit  # reinsert as most-recently-used
        return hit[1]

    def put(self, key: tuple[int, int], value: _CachedSummary) -> None:
        self._entries.pop(key, None)
        self._entries[key] = (datetime.now(timezone.utc) + self._ttl, value)
        while len(self._entries) > self._capacity:
            del self._entries[next(iter(self._entries))]

    def _prune(self) -> None:
        now = datetime.now(timezone.utc)
        for key in [k for k, (expires, _) in self._entries.items() if expires <= now]:
            del self._entries[key]


class Summary(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._cache = _SummaryCache(CACHE_TTL, CACHE_CAPACITY)

    @app_commands.command(
        name="summary",
        description="Summarise this channel from a given message up to now (officers only)",
    )
    @app_commands.describe(
        message_id=(
            "ID of the message to start from (turn on Developer Mode, then "
            "right-click the message > Copy Message ID)"
        ),
        dm_to="Also send the summary to this member's DMs",
        public="Post the summary visibly in the channel instead of only to you",
    )
    @is_officer()
    async def summary(
        self,
        interaction: discord.Interaction,
        message_id: str,
        dm_to: discord.Member | None = None,
        public: bool = False,
    ) -> None:
        ephemeral = not public
        await interaction.response.defer(ephemeral=ephemeral, thinking=True)

        if not settings.groq_api_key:
            await interaction.followup.send(
                "Summaries aren't configured: GROQ_API_KEY is not set on this bot.",
                ephemeral=True,
            )
            return

        channel = interaction.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await interaction.followup.send(
                "This command only works in a server text channel or thread.",
                ephemeral=True,
            )
            return

        try:
            anchor_id = int(message_id.strip())
        except ValueError:
            await interaction.followup.send(
                "That doesn't look like a message ID. Enable Developer Mode in Discord, then "
                "right-click the message and choose Copy Message ID.",
                ephemeral=True,
            )
            return

        status_msg: discord.WebhookMessage | None = None

        async def on_progress(label: str) -> None:
            nonlocal status_msg
            text = (
                f"Summarising a large backlog ({label})... this can take a few minutes."
            )
            if status_msg is None:
                status_msg = await interaction.followup.send(text, ephemeral=True)
            else:
                await status_msg.edit(content=text)

        try:
            result = await self._build_summary(channel, anchor_id, on_progress)
        except _SummaryError as exc:
            if status_msg is not None:
                await status_msg.edit(content=str(exc))
            else:
                await interaction.followup.send(str(exc), ephemeral=True)
            return

        embed = discord.Embed(
            title="Channel catch-up",
            description=result.body,
            color=discord.Color.blurple(),
        )
        embed.add_field(name="From", value=result.jump_url, inline=False)
        embed.set_footer(text=result.footer)
        await _deliver(
            interaction, embed, public=public, dm_to=dm_to, status_msg=status_msg
        )

    async def _build_summary(
        self,
        channel: discord.TextChannel | discord.Thread,
        anchor_id: int,
        on_progress: ProgressCallback,
    ) -> _CachedSummary:
        """Return a summary for everything from `anchor_id` to now, from cache when fresh.

        Raises:
            _SummaryError: with a message to show the invoker (bad id, no messages, Groq down).
        """
        cache_key = (channel.id, anchor_id)
        cached = self._cache.get(cache_key)
        if cached is not None and await _channel_unchanged(
            channel, cached.last_message_id
        ):
            return cached

        try:
            anchor = await channel.fetch_message(anchor_id)
        except discord.NotFound:
            raise _SummaryError(
                "No message with that ID in this channel. Run the command in the same channel "
                "as the message you copied the ID from."
            ) from None
        except discord.Forbidden:
            raise _SummaryError(
                "I can't read message history in this channel."
            ) from None

        later = [
            msg
            async for msg in channel.history(
                after=anchor, limit=MAX_MESSAGES, oldest_first=True
            )
        ]
        if len(later) == MAX_MESSAGES:
            raise _SummaryError(
                "That's too far back to summarise. Pick a more recent message to start from."
            )

        lines = _render_lines([anchor, *later])
        if not lines:
            raise _SummaryError("No readable messages between that message and now.")

        batches, used = _batch_lines(lines)
        if len(batches) == 1:
            body = await _summarise_or_raise(SYSTEM_PROMPT, batches[0])
        else:
            body = await _map_reduce(batches, on_progress)

        result = _CachedSummary(
            body=body.replace("**", "").strip()[:4096],
            footer=_footer(used, batches=len(batches)),
            jump_url=anchor.jump_url,
            last_message_id=later[-1].id if later else anchor.id,
        )
        self._cache.put(cache_key, result)
        return result


async def _channel_unchanged(
    channel: discord.TextChannel | discord.Thread, last_seen_id: int
) -> bool:
    """True if `channel` has no message newer than `last_seen_id` (one cheap history call)."""
    async for message in channel.history(limit=1):
        return message.id <= last_seen_id
    return True


async def _summarise_or_raise(system_prompt: str, text: str) -> str:
    """Call Groq, translating its errors into an invoker-facing `_SummaryError`."""
    try:
        return await groq_client.summarise(settings.groq_api_key, system_prompt, text)
    except groq_client.GroqPayloadTooLargeError:
        log.warning("summary: a batch was too large for the free tier")
        raise _SummaryError(
            "That's too much chat to summarise even in batches. Pick a more recent message."
        ) from None
    except groq_client.GroqError:
        log.exception("summary: Groq request failed")
        raise _SummaryError(
            "Couldn't generate the summary just now. Try again shortly."
        ) from None


async def _map_reduce(batches: list[str], on_progress: ProgressCallback) -> str:
    """Summarise each batch, spacing calls out under the rate limit, then merge the results."""
    partials: list[str] = []
    for index, batch in enumerate(batches, start=1):
        await on_progress(f"part {index} of {len(batches)}")
        if index > 1:
            await asyncio.sleep(GROQ_COOLDOWN)
        partials.append(await _summarise_or_raise(MAP_PROMPT, batch))

    await on_progress("merging")
    await asyncio.sleep(GROQ_COOLDOWN)
    return await _summarise_or_raise(REDUCE_PROMPT, "\n\n---\n\n".join(partials))


async def _deliver(
    interaction: discord.Interaction,
    embed: discord.Embed,
    *,
    public: bool,
    dm_to: discord.Member | None,
    status_msg: discord.WebhookMessage | None = None,
) -> None:
    """Send the embed in-channel if `public`, else to the invoker (editing `status_msg` when a
    progress message was already shown, otherwise a fresh ephemeral followup).

    When `dm_to` is set, also DM that member and tell the invoker whether it landed.
    """
    dm_note = ""
    if dm_to is not None:
        try:
            await dm_to.send(embed=embed)
            dm_note = f"Sent to {dm_to.mention}."
        except discord.Forbidden:
            dm_note = f"Couldn't DM {dm_to.mention} - their DMs are closed."

    if public:
        await interaction.followup.send(embed=embed)
        note = dm_note or "Posted in the channel."
        if status_msg is not None:
            await status_msg.edit(content=note, embed=None)
        elif dm_note:
            await interaction.followup.send(dm_note, ephemeral=True)
    elif status_msg is not None:
        await status_msg.edit(content=dm_note or None, embed=embed)
    else:
        await interaction.followup.send(
            content=dm_note or None, embed=embed, ephemeral=True
        )


def _footer(used: int, batches: int = 1) -> str:
    footer = f"{used} messages summarised"
    if batches > 1:
        footer += f" across {batches} batches"
    return footer


def _render_lines(messages: list[discord.Message]) -> list[str]:
    """Render each message as a `[MM-DD HH:MM] Name: text` line, skipping empty ones."""
    lines: list[str] = []
    for msg in messages:
        text = msg.clean_content.strip()
        if not text:
            continue
        stamp = msg.created_at.strftime("%m-%d %H:%M")
        lines.append(f"[{stamp}] {msg.author.display_name}: {text}"[:MAX_BATCH_CHARS])
    return lines


def _batch_lines(lines: list[str]) -> tuple[list[str], int]:
    """Pack chronological `lines` into <= `MAX_BATCHES` chunks of <= `MAX_BATCH_CHARS` chars.

    Returns the batch texts oldest-first and the number of lines packed (always all of them).

    Raises:
        _SummaryError: if the lines need more than `MAX_BATCHES` batches.
    """
    batches: list[list[str]] = []
    current: list[str] = []
    length = 0
    for line in lines:
        cost = len(line) + 1
        if current and length + cost > MAX_BATCH_CHARS:
            batches.append(current)
            current, length = [], 0
        current.append(line)
        length += cost
    if current:
        batches.append(current)

    if len(batches) > MAX_BATCHES:
        raise _SummaryError(
            "That backlog is too large to summarise in full. Pick a more recent message "
            "to start from."
        )
    return ["\n".join(batch) for batch in batches], sum(len(b) for b in batches)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Summary(bot))
