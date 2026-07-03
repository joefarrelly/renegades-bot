import math
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Expansion(Base):
    __tablename__ = "expansions"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(50), unique=True)

    tiers: Mapped[list["Tier"]] = relationship(back_populates="expansion")

    def __repr__(self) -> str:
        return f"<Expansion {self.name}>"


class Tier(Base):
    """A raid instance within an expansion, e.g. 'The Voidspire'."""

    __tablename__ = "tiers"

    id: Mapped[int] = mapped_column(primary_key=True)
    expansion_id: Mapped[int] = mapped_column(ForeignKey("expansions.id"))
    name: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(50), unique=True)
    season: Mapped[str] = mapped_column(String(20))  # e.g. "Season 1"
    order: Mapped[int] = mapped_column(Integer, default=0)

    expansion: Mapped["Expansion"] = relationship(back_populates="tiers")
    bosses: Mapped[list["Boss"]] = relationship(
        back_populates="tier", order_by="Boss.order"
    )

    def __repr__(self) -> str:
        return f"<Tier {self.name}>"


class Boss(Base):
    __tablename__ = "bosses"

    id: Mapped[int] = mapped_column(primary_key=True)
    tier_id: Mapped[int] = mapped_column(ForeignKey("tiers.id"))
    name: Mapped[str] = mapped_column(String(100))
    order: Mapped[int] = mapped_column(Integer)

    tier: Mapped["Tier"] = relationship(back_populates="bosses")
    raider_kills: Mapped[list["RaiderKill"]] = relationship(back_populates="boss")
    flagged_abilities: Mapped[list["BossFlaggedAbility"]] = relationship(
        back_populates="boss", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Boss {self.name}>"


class BossFlaggedAbility(Base):
    """An ability officers have flagged as meaningful on a given boss, officer-managed via
    /setup/.

    Matched against `Fight.boss_name` by lowercase string comparison, not a foreign key --
    `Fight.boss_name` is captured verbatim from Warcraft Logs at ingest time and has no FK to
    `Boss`.

    kind:
      - "avoidable_damage": raiders should never be hit by this -- matched against our own
        ingested `DamageTaken` events (see `FightRawEvents.damage_ability_names`).
      - "heal_absorb": a boss-applied debuff that blocks incoming healing -- matched against our
        own ingested `Debuffs` events (see `FightRawEvents.debuff_ability_names`). Shown next to
        healthstone/healing-potion usage in `/logs/` so officers can see it was used while a
        heal-absorb shield was still up. Not auto-detected: WCL doesn't tag which debuffs are
        heal-absorb effects, so officers flag them per boss the same way as avoidable abilities.
    """

    __tablename__ = "boss_flagged_abilities"
    __table_args__ = (UniqueConstraint("boss_id", "name", "kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id"))
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20), default="avoidable_damage")
    ability_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    icon: Mapped[str | None] = mapped_column(String(200), nullable=True)

    boss: Mapped["Boss"] = relationship(back_populates="flagged_abilities")

    def __repr__(self) -> str:
        return f"<BossFlaggedAbility {self.name} ({self.kind})>"


class Mount(Base):
    """A standalone mount tracked for distribution. Not tied to a specific boss."""

    __tablename__ = "mounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    drops_per_kill: Mapped[int] = mapped_column(Integer, default=3)
    blizzard_mount_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    raider_statuses: Mapped[list["MountStatus"]] = relationship(back_populates="mount")

    def kills_needed(self) -> int:
        """How many more kills to get the mount to every raider who wants it."""
        wanting = sum(
            1 for s in self.raider_statuses if s.wants_mount and not s.has_mount
        )
        if wanting == 0:
            return 0
        return math.ceil(wanting / self.drops_per_kill)

    def __repr__(self) -> str:
        return f"<Mount {self.name}>"


class Raider(Base):
    __tablename__ = "raiders"

    id: Mapped[int] = mapped_column(primary_key=True)
    character_name: Mapped[str] = mapped_column(String(50), unique=True)
    realm_slug: Mapped[str] = mapped_column(String(50))
    wow_class: Mapped[str] = mapped_column(String(30))
    bnet_rank: Mapped[int] = mapped_column(Integer, default=9)
    discord_id: Mapped[str | None] = mapped_column(
        String(20), unique=True, nullable=True
    )
    discord_id_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    role: Mapped[str] = mapped_column(String(10), default="melee")

    mount_statuses: Mapped[list["MountStatus"]] = relationship(back_populates="raider")
    boss_kills: Mapped[list["RaiderKill"]] = relationship(back_populates="raider")

    def __repr__(self) -> str:
        return f"<Raider {self.character_name}-{self.realm_slug}>"


class MountStatus(Base):
    """One row per (raider, mount) pair; created on first interaction."""

    __tablename__ = "mount_statuses"
    __table_args__ = (UniqueConstraint("raider_id", "mount_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id"))
    mount_id: Mapped[int] = mapped_column(ForeignKey("mounts.id"))
    wants_mount: Mapped[bool] = mapped_column(Boolean, default=False)
    has_mount: Mapped[bool] = mapped_column(Boolean, default=False)

    raider: Mapped["Raider"] = relationship(back_populates="mount_statuses")
    mount: Mapped["Mount"] = relationship(back_populates="raider_statuses")


class MountPoll(Base):
    """Tracks an active mount poll message so it can be re-registered after restarts."""

    __tablename__ = "mount_polls"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(BigInteger)
    channel_id: Mapped[int] = mapped_column(BigInteger)
    mount_id: Mapped[int] = mapped_column(ForeignKey("mounts.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    mount: Mapped["Mount"] = relationship()


class OfficerEmail(Base):
    """Emails permitted to log in to the web admin."""

    __tablename__ = "officer_emails"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(100), unique=True)
    added_at: Mapped[datetime] = mapped_column(DateTime())


class SeasonSurvey(Base):
    """An end-of-tier survey response submitted via Discord."""

    __tablename__ = "season_surveys"

    id: Mapped[int] = mapped_column(primary_key=True)
    discord_id: Mapped[str] = mapped_column(String(20))
    discord_username: Mapped[str] = mapped_column(String(100))
    discord_display_name: Mapped[str] = mapped_column(String(100))
    ingame_name: Mapped[str] = mapped_column(String(50))
    wow_class: Mapped[str] = mapped_column(String(30))
    role: Mapped[str] = mapped_column(String(20))
    off_specs: Mapped[str | None] = mapped_column(String(500), nullable=True)
    alts: Mapped[str | None] = mapped_column(String(500), nullable=True)
    feedback: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    def __repr__(self) -> str:
        return f"<SeasonSurvey {self.ingame_name} by {self.discord_username}>"


class BoeItem(Base):
    """A BoE item looted in the raid, tracked through sale and gold payout."""

    __tablename__ = "boe_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id"))
    armour_type: Mapped[str] = mapped_column(String(20))
    slot: Mapped[str] = mapped_column(String(20))
    difficulty: Mapped[str] = mapped_column(String(10))
    looted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sale_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sold_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    notification_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    gold_traded: Mapped[bool] = mapped_column(Boolean, default=False)
    gold_traded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    gold_traded_notification_sent: Mapped[bool] = mapped_column(Boolean, default=False)

    raider: Mapped["Raider"] = relationship()

    def player_cut(self) -> int | None:
        if self.sale_amount is None:
            return None
        return self.sale_amount // 5  # 20%

    def item_label(self) -> str:
        if self.armour_type == "misc":
            return f"{self.difficulty} {self.slot} BoE"
        return f"{self.difficulty} {self.armour_type} {self.slot} BoE"


class WarcraftLogsReport(Base):
    """A Warcraft Logs report ingested for post-raid analysis."""

    __tablename__ = "warcraftlogs_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_code: Mapped[str] = mapped_column(String(20), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    zone_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    owner_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ignored: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )

    fights: Mapped[list["Fight"]] = relationship(back_populates="report")

    def __repr__(self) -> str:
        return f"<WarcraftLogsReport {self.report_code} {self.title}>"


class Fight(Base):
    """One pull within a Warcraft Logs report, with computed death/cooldown analysis."""

    __tablename__ = "fights"
    __table_args__ = (UniqueConstraint("report_id", "wcl_fight_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("warcraftlogs_reports.id"))
    wcl_fight_id: Mapped[int] = mapped_column(Integer)
    boss_name: Mapped[str] = mapped_column(String(100))
    difficulty: Mapped[str] = mapped_column(String(20))
    pull_number: Mapped[int] = mapped_column(Integer)
    kill: Mapped[bool] = mapped_column(Boolean)
    duration_ms: Mapped[int] = mapped_column(Integer)
    # WCL's "how far into the fight" metric, remaining-percentage oriented (0 = kill, matches
    # the raid-parlance convention of "we got it to 6%"). Preferred over bossPercentage for
    # multi-stage/healing-boss encounters, where boss HP alone can be misleading mid-fight.
    fight_percentage: Mapped[float | None] = mapped_column(Float, nullable=True)
    analysis: Mapped[dict] = mapped_column(JSON)

    report: Mapped["WarcraftLogsReport"] = relationship(back_populates="fights")
    raw_events: Mapped["FightRawEvents"] = relationship(
        back_populates="fight", uselist=False
    )
    ability_usage: Mapped["FightAbilityUsage | None"] = relationship(
        back_populates="fight", uselist=False
    )

    def __repr__(self) -> str:
        return f"<Fight {self.boss_name} pull {self.pull_number}>"


class FightRawEvents(Base):
    """Raw, ability-name-annotated WCL events for one fight.

    Kept separate from Fight so analysis logic (Fight.analysis) can be recomputed locally from
    this data whenever the algorithm changes, without re-querying the WCL API — the API calls
    are the expensive/rate-limited part, not the analysis itself.
    """

    __tablename__ = "fight_raw_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    fight_id: Mapped[int] = mapped_column(ForeignKey("fights.id"), unique=True)
    deaths: Mapped[list] = mapped_column(JSON)
    damage_taken: Mapped[list] = mapped_column(JSON)
    casts: Mapped[list] = mapped_column(JSON)
    buffs: Mapped[list] = mapped_column(JSON)
    # Only fetched for fights with deaths, scoped to the dying players' names and death
    # windows -- unfiltered per-report healing volume is 1M+ events (confirmed against the
    # live API), same problem Buffs already has, but healing has no small fixed vocabulary
    # to filter by like ability names do.
    healing: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    player_details: Mapped[dict] = mapped_column(JSON)
    # Distinct {name, ability_id, icon} derived from damage_taken/debuffs at ingest time -- a
    # small cached index so BossFlaggedAbility search doesn't have to unnest every raw event
    # (see bot/wcl_analysis.py:distinct_ability_names).
    damage_ability_names: Mapped[list] = mapped_column(
        JSON, default=list, server_default="[]"
    )
    debuff_ability_names: Mapped[list] = mapped_column(
        JSON, default=list, server_default="[]"
    )
    # Boss-applied (NPC-sourced) debuffs on players, fight-wide (WCL Debuffs dataType,
    # hostilityType=Friendlies) -- used to check whether an officer-flagged heal-absorb debuff
    # (BossFlaggedAbility kind="heal_absorb") was active when a raider used a healthstone/
    # healing potion.
    debuffs: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")

    fight: Mapped["Fight"] = relationship(back_populates="raw_events")


class FightAbilityUsage(Base):
    """Lean, precomputed ability-usage timing for one fight, across every actor (not just
    raiders who died) -- feeds the per-boss consistency view (`/logs/bosses/...`), which needs
    to page through every pull of a boss at once. Kept separate from `Fight.analysis` (which is
    dominated by verbose per-death hit-by-hit timelines this view doesn't need, confirmed to
    average ~400KB/fight) so that view stays cheap regardless of how many pulls a boss has.

    Populated as a side effect of `bot/wcl_reanalyze.py:reanalyze_all_fights()` -- the same
    nightly (1am UTC) and TrackedAbility-CRUD-triggered pass that already recomputes
    `Fight.analysis` from `FightRawEvents.casts`, so no separate job or trigger is needed.
    """

    __tablename__ = "fight_ability_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    fight_id: Mapped[int] = mapped_column(ForeignKey("fights.id"), unique=True)
    # [{player, class, name, kind, ability_id, icon, timestamp_ms}, ...] -- see
    # bot/wcl_analysis.py:fight_ability_usage.
    usage: Mapped[list] = mapped_column(JSON)

    fight: Mapped["Fight"] = relationship(back_populates="ability_usage")


class TrackedAbility(Base):
    """Every ability tracked in Warcraft Logs pull analysis: per-class defensive/external/raid
    cooldowns as well as universal healthstone/healing/combat potions. Officer-managed via
    /setup/ (Logs tab) since both cooldown line-ups and potion names change every tier/expansion
    and shouldn't require a code deploy.

    `wow_class` is null for universal entries (healthstone/healing_potion/combat_potion), which
    anyone can use regardless of class. `cooldown_seconds` is null for single-use consumables
    (healthstone/healing potion share Blizzard's "Potion" category cooldown -- effectively one
    use per pull -- so they're tracked as single-use rather than a real elapsed-time cooldown).

    Matched by ability name against WCL cast events rather than spell ID, since ability names
    are stable across talent/scaling changes and WCL already resolves them for us. `ability_id`/
    `icon` are captured once from our own ingested Casts events the first time anyone actually
    casts it (global across every report, not just one pull) -- self-heals on the next
    reanalyze once cast, since a per-fight lookup alone would miss any pull nobody used it in.

    kind:
      - "defensive": self-cast, reduces damage taken or prevents death
      - "external": cast on someone else (defensive cooldowns healers/tanks give raiders)
      - "raid": raid-wide damage mitigation cooldown (Anti-Magic Zone, Aura Mastery, ...)
      - "healing": raid-wide healing cooldown (Tranquility, Divine Hymn, ...)
      - "dps": raid-wide or personal damage cooldown
      - "interrupt": interrupts a boss cast (Kick, Pummel, ...)
      - "dispel": removes a boss debuff (Dispel Magic, Soothe, ...)
      - "healthstone" / "healing_potion" / "combat_potion": universal consumables
    """

    __tablename__ = "tracked_abilities"
    __table_args__ = (UniqueConstraint("name", "wow_class"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    wow_class: Mapped[str | None] = mapped_column(String(20), nullable=True)
    kind: Mapped[str] = mapped_column(String(20))
    cooldown_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ability_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    icon: Mapped[str | None] = mapped_column(String(200), nullable=True)

    def __repr__(self) -> str:
        return f"<TrackedAbility {self.name} ({self.wow_class or 'any'}/{self.kind})>"


class AbilityCooldownExport(Base):
    """Every ability/cooldown pair from the most recent RenegadesCooldownExport addon upload
    (see addon/README.md), keyed by name regardless of whether it's currently a TrackedAbility.

    Storing the whole export (not just matches against already-tracked abilities) means an
    officer can browse/bulk-add or single-add a new TrackedAbility later and have its
    cooldown_seconds auto-filled from here, instead of needing to re-upload the export or type
    the cooldown in from memory.
    """

    __tablename__ = "ability_cooldown_exports"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    cooldown_seconds: Mapped[int] = mapped_column(Integer)

    def __repr__(self) -> str:
        return f"<AbilityCooldownExport {self.name} ({self.cooldown_seconds}s)>"


class TalentNode(Base):
    """Blizzard talent tree node id -> ability name, refreshed weekly from the Game Data API.

    Node ids are unique across all specs (confirmed against the live API), so this is a single
    flat table rather than one per spec. Used to check whether a WCL combatantInfo.talentTree
    entry (which carries the same node id) corresponds to a defensive/external cooldown we track,
    so "available but unused" only flags cooldowns the player was actually talented into.
    """

    __tablename__ = "talent_nodes"

    node_id: Mapped[int] = mapped_column(primary_key=True)
    ability_name: Mapped[str] = mapped_column(String(100))


class RaiderKill(Base):
    """Records that a raider has killed a boss on mythic. One row = they've done it."""

    __tablename__ = "raider_kills"
    __table_args__ = (UniqueConstraint("raider_id", "boss_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id"))
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id"))

    raider: Mapped["Raider"] = relationship(back_populates="boss_kills")
    boss: Mapped["Boss"] = relationship(back_populates="raider_kills")
