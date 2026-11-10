"""/vault/ -- the one page anyone can open without logging in: a raider accountability board of
who is still outstanding on this week's vault and their gear, by name, linked from the Tuesday
vault reminder (bot/cogs/vault_reminders.py). Titled just "Renegades", with base.html's officer
nav bar blanked since visitors can't reach any officer link. Its OpenGraph tags carry a live
"x/y all done" summary, so a link posted in Discord previews as the board rather than a login
page.

The board scores every active raider against six checks (`CHECKS`), each resolving to "done",
"missing" (with a short detail like "3/5" and a `shortfall` used to rank the worst first), or
"unknown" when the underlying data hasn't synced yet. Unknown is shown, muted, but never counts as
outstanding: a missing sync is the app's fault, not the raider's.

The two vault checks honour every officer-set /settings/ override exactly as the reminder does,
so the board never shames someone an officer has excused: M+ reuses `meets_requirement` from
`vault_context` (`vault_fully_done` exempts outright, `vault_mplus_done` swaps the M+ bar for the
total-options bar), and crests mirror the reminder's `_crest_message` (Myth only, exempt via
`vault_crests_done`, and capped for everyone once the season's crest cap is lifted, which
`_crest_cell` already folds in). An exempt raider simply reads as done; the reason is never shown.

Below the board sits the same two-week table as /checks/' Vault tab
(`web/routers/checks.py:vault_context` + `render_vault_table`, with Raid and World always shown),
sorted most outstanding first so the worst offenders are at the top.
"""

import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession

from shared.app_settings import get_app_settings
from shared.vault import (
    LONDON,
    OPTIONS_TARGET,
    RESET_TIME,
    current_week_start,
    mplus_runs_required,
    qualifying_mplus_run_count,
    vault_option_count,
)
from web.deps import get_session
from web.routers.checks import CLASS_COLORS, vault_context

router = APIRouter(prefix="/vault")
templates = Jinja2Templates(directory="web/templates")

PUBLIC_VAULT_WEEKS = 2

# (key, card label, short name prefixed to a shortfall in the weekly table's per-raider list,
# e.g. "Upgrades 4 left" rather than the card label's "Upgrades left 4 left").
CHECKS = [
    ("mplus", "Vault", "Vault"),
    ("crests", "Myth crests", "Myth crests"),
    ("venomforged", "Venomforged", "Venomforged"),
    ("sockets", "Sockets", "Sockets"),
    ("upgrades", "Upgrades left", "Upgrades"),
    ("non_myth", "Non-Myth items", "Non-Myth"),
]


def _done() -> dict:
    return {"status": "done"}


def _unknown() -> dict:
    return {"status": "unknown"}


def _missing(detail: str, shortfall: int, tip: str = "") -> dict:
    return {"status": "missing", "detail": detail, "shortfall": shortfall, "tip": tip}


def _mplus_check(row: dict, slots_required: int) -> dict:
    if row["meets_requirement"]:
        return _done()
    raider, vault = row["raider"], row["current_vault"]
    if raider.vault_mplus_done:
        options = vault_option_count(vault) if vault else 0
        return _missing(f"{options}/{OPTIONS_TARGET} options", OPTIONS_TARGET - options)
    runs = qualifying_mplus_run_count(vault.mplus_runs or [] if vault else [])
    required = mplus_runs_required(slots_required)
    return _missing(f"{runs}/{required} at +10", max(1, required - runs))


def _crest_check(row: dict) -> dict:
    if row["raider"].vault_crests_done:
        return _done()
    myth = row["weeks"][0]["crests"]["myth"]
    if not myth["known"]:
        return _unknown()
    if myth["capped"]:
        return _done()
    return _missing(myth["text"], 1)


def _fraction_check(cell: dict | None, tip_key: str = "") -> dict:
    """Venomforged/sockets: a `done`/`total` cell, missing until the two are equal."""
    if cell is None:
        return _unknown()
    if cell["done"] == cell["total"]:
        return _done()
    tip = f"Missing: {cell[tip_key]}" if tip_key and cell[tip_key] else ""
    return _missing(
        f"{cell['done']}/{cell['total']}", cell["total"] - cell["done"], tip
    )


def _upgrade_checks(upgrades: dict | None) -> tuple[dict, dict]:
    if upgrades is None:
        return _unknown(), _unknown()
    left, non_myth = upgrades["upgrades_left"], upgrades["non_myth"]
    return (
        _missing(f"{left} left", left) if left else _done(),
        _missing(str(non_myth), non_myth, upgrades["non_myth_title"])
        if non_myth
        else _done(),
    )


def raider_checks(row: dict, slots_required: int) -> dict[str, dict]:
    """One raider's result for every key in `CHECKS`, from a `vault_context` row."""
    upgrades, non_myth = _upgrade_checks(row["upgrades"])
    return {
        "mplus": _mplus_check(row, slots_required),
        "crests": _crest_check(row),
        "venomforged": _fraction_check(row["venomforged"]),
        "sockets": _fraction_check(row["sockets"], "missing"),
        "upgrades": upgrades,
        "non_myth": non_myth,
    }


def build_board(rows: list[dict], slots_required: int) -> list[dict]:
    """Annotates each row with `checks` and `outstanding` (one `{"text", "tip"}` line per missing
    check, in `CHECKS` order, e.g. "Sockets 5/7", for the weekly table's name cell), sorts
    `rows` in place most outstanding first (ties: bigger total shortfall, then name A-Z), and
    returns one card per check: who's missing it (worst first), who has no data, and how many
    are done.
    """
    for row in rows:
        row["checks"] = raider_checks(row, slots_required)
        missing = [c for c in row["checks"].values() if c["status"] == "missing"]
        row["outstanding"] = [
            {
                "text": f"{short} {row['checks'][key]['detail']}",
                "tip": row["checks"][key]["tip"],
            }
            for key, _, short in CHECKS
            if row["checks"][key]["status"] == "missing"
        ]
        row["shortfall"] = sum(c["shortfall"] for c in missing)
    rows.sort(
        key=lambda r: (
            -len(r["outstanding"]),
            -r["shortfall"],
            r["raider"].character_name,
        )
    )
    cards = []
    for key, label, _ in CHECKS:
        by_status: dict[str, list[dict]] = {"done": [], "missing": [], "unknown": []}
        for row in rows:
            by_status[row["checks"][key]["status"]].append(row)
        by_status["missing"].sort(key=lambda r: -r["checks"][key]["shortfall"])
        cards.append(
            {
                "key": key,
                "label": label,
                "missing": by_status["missing"],
                "unknown": by_status["unknown"],
                "done_count": len(by_status["done"]),
                "total": len(rows),
            }
        )
    return cards


def next_reset(now: datetime.datetime | None = None) -> datetime.datetime:
    """The next Great Vault reset (Wednesday 6am London) after `now`."""
    week_start = current_week_start(now) + datetime.timedelta(days=7)
    return datetime.datetime.combine(week_start, RESET_TIME, tzinfo=LONDON)


def reset_countdown(now: datetime.datetime | None = None) -> str:
    """ "2 days 5 hours"-style time left until `next_reset`, rounded down to the hour."""
    now = now or datetime.datetime.now(tz=LONDON)
    hours = int((next_reset(now) - now).total_seconds() // 3600)
    days, hours = divmod(hours, 24)
    parts = []
    if days:
        parts.append(f"{days} day{'' if days == 1 else 's'}")
    if hours or not days:
        parts.append(f"{hours} hour{'' if hours == 1 else 's'}")
    return " ".join(parts)


def week_elapsed_percent(now: datetime.datetime | None = None) -> int:
    """How far through the current vault week `now` is, 0-100, for the hero's progress bar."""
    now = now or datetime.datetime.now(tz=LONDON)
    reset = next_reset(now)
    elapsed = now - (reset - datetime.timedelta(days=7))
    return min(100, int(elapsed / datetime.timedelta(days=7) * 100))


@router.get("/", response_class=HTMLResponse)
async def public_vault(
    request: Request, session: AsyncSession = Depends(get_session)
) -> HTMLResponse:
    context = await vault_context(session, PUBLIC_VAULT_WEEKS)
    app_settings = await get_app_settings(session)
    cards = build_board(context["vault_rows"], app_settings.vault_mplus_slots_required)
    context.update(
        {
            # Biggest offenders first; a check everyone has done shrinks to a badge rather than
            # an empty card, so the masonry grid isn't padded out with "Everyone's done" boxes.
            "outstanding_cards": sorted(
                (c for c in cards if c["missing"]), key=lambda c: -len(c["missing"])
            ),
            "done_cards": [c for c in cards if not c["missing"]],
            "all_clear": [r for r in context["vault_rows"] if not r["outstanding"]],
            "reset_countdown": reset_countdown(),
            "week_elapsed_percent": week_elapsed_percent(),
            "class_colors": CLASS_COLORS,
            "checks_synced_at": app_settings.checks_synced_at,
        }
    )
    return templates.TemplateResponse(request, "vault/index.html", context)
