import math
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

SURVEY_EMBED_TITLE = "End of Season Survey"
SURVEY_EMBED_DESCRIPTION = (
    "With the tier wrapping up, we want to know what everyone is planning "
    "for next season, as well as get any feedback on how things have gone this time.\n\n"
    "Click the button below to fill it in. Takes about a minute."
)


class Base(DeclarativeBase):
    pass


class Expansion(Base):
    __tablename__ = "expansions"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(50), unique=True)
    # Blizzard's own journal-expansion id, kept only as a lookup reference in case
    # Blizzard-driven import is ever wanted again -- nothing in the app currently reads this.
    blizzard_expansion_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    tiers: Mapped[list["Tier"]] = relationship(back_populates="expansion")

    def __repr__(self) -> str:
        return f"<Expansion {self.name}>"


class Season(Base):
    """First-class season date boundaries, driving the app's one shared notion of "current
    season" (shared/season_resolution.py:current_season), used for both page-default season
    selection (web/season.py:resolve_season) and the automatic stamps that tag new data with a
    season on write. `Tier.season_id`/`SeasonSurvey.season_id`/`BoeItem.season_id`/
    `WeeklyVault.season_id`/`RaiderGearSnapshot.season_id` are all real FKs to this table's `id`;
    this table only supplies the *dates* deciding which `Season` row currently counts as
    "current".

    `expansion_id` + `name` is unique together, not `name` alone: a season number resets with
    each new expansion (the next expansion's own "Season 1" is a different season from this
    expansion's), so `name` alone can collide across expansions. `id` stays a plain auto-
    increment primary key regardless (not composite) -- every FK/lookup elsewhere just needs one
    column to reference.

    `slug` is likewise unique per `expansion_id` rather than globally (mirrors `Tier.slug`'s own
    generation, though that one is unique globally since a raid name doesn't recur season to
    season the way "Season 1" does) -- auto-generated client-side from `name` the same
    live-slugify way `Tier.slug` already is (`web/templates/settings/index.html`), and read-only
    in the Add/Edit Season forms. Every season-aware page (Kills, Boss Loot, Logs Bosses, Surveys,
    BoEs, and `/checks/`'s Vault History and Gear tabs) resolves its season via a paired
    `?expansion=<slug>&season=<slug>` query param (`web/season.py:resolve_season`, plus
    `web/routers/checks.py`'s own `_resolve_vault_season`/`_resolve_gear_season`) rather than a
    bare `?season=<name>`, so a season name colliding across expansions can no longer resolve to
    the wrong row -- every filter downstream compares `season_id` directly rather than
    string-matching `Season.name`. There is still no expansion *selector* UI (only one expansion
    exists today): the season-selector buttons only ever show season names, but each one's link
    already carries both slugs.

    `preseason_start_date`: when stamping/resolution switches TO this season -- typically a new
    patch's release, ahead of the season "officially" starting a week or more later. Compared in
    `shared/season_resolution.py:current_season()` against `shared/vault.py:current_week_start()`
    (the most recent Wednesday Great Vault reset, Europe/London-local and so already DST-aware),
    not a bare UTC calendar date, so switchover lands on the same weekly-reset boundary as the
    vault/gear-snapshot weeks rather than hours early at UTC midnight. Null for a season that's
    simply the current baseline with nothing dated yet to supersede it (e.g. a freshly-live
    season needs no explicit date of its own until the *next* season's preseason_start_date gives
    resolution something to compare against) -- `current_season()` only picks an undated season
    as a fallback once no dated season's start has passed yet.

    `season_start_date`: when the season "properly" begins (its first real raid-lockout week),
    used only to derive the preseason week-numbering offset on `/checks/vault/history` (see
    `web/routers/checks.py:_vault_history_context`) -- how many Wednesday-week boundaries
    (`shared/vault.py:current_week_start`) fall between `preseason_start_date` and this, so that
    gap displays as Week 0, Week -1, etc. rather than Week 1, Week 2. Null if this season has (or
    had) no preseason gap.

    `end_date`: informational only, not consulted by `current_season()` -- typically set once the
    next season's `preseason_start_date` is known, to that same date.

    `crests_uncapped_date`: when Blizzard lifted this season's weekly Hero/Myth crest cap (it
    always happens late in a season). Null while still capped. From the week containing it onward,
    `/checks/`'s Vault tab shows every crest total as capped and the Tuesday reminder stops asking
    about crests (`shared/vault.py:crests_uncapped`). Edit-form only: a brand-new season is always
    capped.
    """

    __tablename__ = "seasons"
    __table_args__ = (
        UniqueConstraint("expansion_id", "name"),
        UniqueConstraint("expansion_id", "slug"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    expansion_id: Mapped[int] = mapped_column(ForeignKey("expansions.id"))
    name: Mapped[str] = mapped_column(String(50))  # e.g. "Season 1"
    slug: Mapped[str] = mapped_column(String(100))  # e.g. "season-1"
    preseason_start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    season_start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    crests_uncapped_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    expansion: Mapped["Expansion"] = relationship()

    def __repr__(self) -> str:
        return f"<Season {self.name}>"


class Tier(Base):
    """A raid instance within an expansion, e.g. 'The Voidspire'.

    Multiple tiers can share one `Season`: the kills page groups by season and defaults to the
    newest (`web/season.py:resolve_season` centralizes that "default to newest" logic for every
    season-aware page -- Kills, Boss Loot, /logs/, /surveys/, /boes/ -- paired with the shared
    selector macro in `web/templates/_season_selector.html`). `Fight` deliberately has no season
    column of its own: /logs/ resolves one live by matching `Fight.boss_name` to a current `Boss`
    row and following `Boss.tier_id` here.

    `order` controls display order within a season on the kills page. Set automatically (next
    value for the expansion) when a tier is created, then changed only by drag-to-reorder in
    /settings/ (`POST /settings/tiers/reorder`), whose drag group is scoped per season so a
    raid's order is only ever compared against other raids in the same season.
    """

    __tablename__ = "tiers"

    id: Mapped[int] = mapped_column(primary_key=True)
    expansion_id: Mapped[int] = mapped_column(ForeignKey("expansions.id"))
    name: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(50), unique=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id"))
    order: Mapped[int] = mapped_column(Integer, default=0)

    expansion: Mapped["Expansion"] = relationship(back_populates="tiers")
    season: Mapped["Season"] = relationship()
    bosses: Mapped[list["Boss"]] = relationship(
        back_populates="tier", order_by="Boss.order"
    )

    def __repr__(self) -> str:
        return f"<Tier {self.name}>"


class Boss(Base):
    """One encounter within a Tier.

    `order` follows the same pattern as `Tier.order` but scoped per raid: set automatically
    (next value for the raid) on Add, then changed only by drag-to-reorder within that raid's
    boss list in /settings/ (`POST /settings/bosses/reorder`). `WowAuditRaid.boss_order` can
    override it for one specific raid night.
    """

    __tablename__ = "bosses"

    id: Mapped[int] = mapped_column(primary_key=True)
    tier_id: Mapped[int] = mapped_column(ForeignKey("tiers.id"))
    name: Mapped[str] = mapped_column(String(100))
    order: Mapped[int] = mapped_column(Integer)
    # Cached `[{id, seconds}]` phase-transition list from this boss's most recently ingested
    # pull, for populating the phase dropdowns on the Position Windows settings form without a
    # live WCL call per page view. Refreshed nightly (see bot/wcl_phases.py:sync_boss_example_phases,
    # wired into bot/cogs/sync_kills.py's 1am UTC loop) rather than fetched on demand, so it picks
    # up phase-timing changes from boss nerfs/tuning automatically and the settings page doesn't
    # depend on a client-side fetch that breaks after an ajax page swap.
    example_phases: Mapped[list | None] = mapped_column(JSON, nullable=True)

    tier: Mapped["Tier"] = relationship(back_populates="bosses")
    raider_kills: Mapped[list["RaiderKill"]] = relationship(back_populates="boss")
    flagged_abilities: Mapped[list["BossFlaggedAbility"]] = relationship(
        back_populates="boss", cascade="all, delete-orphan"
    )
    ability_display_names: Mapped[list["AbilityDisplayName"]] = relationship(
        back_populates="boss",
        cascade="all, delete-orphan",
        order_by="AbilityDisplayName.display_name",
    )
    # Ordered by the officer's own drag-to-reorder in /settings/ (BossPositionWindow.sort_order),
    # falling back to phase position for windows not yet reordered (all seeded to the same
    # sort_order), so /logs/'s Positions tab lays windows out in that chosen order rather than
    # creation order.
    position_windows: Mapped[list["BossPositionWindow"]] = relationship(
        back_populates="boss",
        cascade="all, delete-orphan",
        order_by=(
            "BossPositionWindow.sort_order, BossPositionWindow.start_phase_id, "
            "BossPositionWindow.start_offset_ms"
        ),
    )
    map_images: Mapped[list["BossMapImage"]] = relationship(
        back_populates="boss", cascade="all, delete-orphan", order_by="BossMapImage.id"
    )
    assignment_notes: Mapped[list["BossAssignmentNote"]] = relationship(
        back_populates="boss", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Boss {self.name}>"


class BossMapImage(Base):
    """An officer-uploaded background image (e.g. a zone map exported via a tool like wow.export,
    or an in-game screenshot) available for use by any of this boss's `BossPositionWindow`s.
    Uploaded once per boss and then selected (not re-uploaded) per window, so multiple windows
    can share the same image while each keeps its own independent zoom/offset framing. Stored in
    Postgres rather than on disk since this repo has no persistent upload volume.
    """

    __tablename__ = "boss_map_images"

    id: Mapped[int] = mapped_column(primary_key=True)
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id", ondelete="CASCADE"))
    image: Mapped[bytes] = mapped_column(LargeBinary)
    content_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Native pixel dimensions, read via Pillow on upload: needed by BossPositionWindow.crop_box
    # to keep the cropped region a true square in real pixels regardless of the source image's
    # own aspect ratio.
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    # Original uploaded filename, shown next to the thumbnail in the image picker so officers can
    # tell multiple images for the same boss apart.
    filename: Mapped[str] = mapped_column(String(255))

    boss: Mapped["Boss"] = relationship(back_populates="map_images")

    def __repr__(self) -> str:
        return f"<BossMapImage {self.filename}>"


class BossFlaggedAbility(Base):
    """An ability officers have flagged as meaningful on a given boss, officer-managed via
    /settings/.

    Matched against `Fight.boss_name` by lowercase string comparison, not a foreign key --
    `Fight.boss_name` is captured verbatim from Warcraft Logs at ingest time and has no FK to
    `Boss`.

    Both kinds match by `ability_id`, not `name`: WCL sometimes gives two mechanically distinct
    spells the same display name (e.g. Midnight Falls' "Dark Constellation" covers both a single
    circle-impact hit and a separately-ticking connecting line, as two different spell ids sharing
    one name): matching by name would silently conflate them under whichever one got flagged
    first, and `UniqueConstraint` would reject flagging the second as a "duplicate" even though
    it's a different spell. `name` is kept only as display text (Wowhead link text, search-result
    label); it plays no role in matching. `ability_id`/`icon` are resolved from the boss's own
    ingested damage/debuff cache at creation time via `_lookup_boss_ability`, never typed in.

    kind:
      - "avoidable_damage": raiders should never be hit by this: matched against our own
        ingested `DamageTaken` events (see `FightRawEvents.damage_ability_names`), via
        `bot/wcl_analysis.py:avoidable_damage_hits()`.
      - "heal_absorb": a boss-applied debuff that blocks incoming healing: matched against our
        own ingested `Debuffs` events (see `FightRawEvents.debuff_ability_names`), via
        `bot/wcl_analysis.py:build_debuff_intervals_by_id()`/`active_debuffs_at()`: a separate,
        id-keyed sibling of the name-keyed `build_debuff_intervals()` used elsewhere (defensive-
        buff/TrackedAbility tracking, which is deliberately name-matched, and dawn_crystal_
        violations()'s hardcoded "Glimmering" lookup), so switching this kind to id-based matching
        didn't require touching either of those. Shown next to healthstone/healing-potion usage in
        `/logs/` so officers can see it was used while a heal-absorb shield was still up. Not
        auto-detected: WCL doesn't tag which debuffs are heal-absorb effects, so officers flag
        them per boss the same way as avoidable abilities.
    """

    __tablename__ = "boss_flagged_abilities"
    __table_args__ = (UniqueConstraint("boss_id", "ability_id", "kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id"))
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20), default="avoidable_damage")
    ability_id: Mapped[int] = mapped_column(Integer)
    icon: Mapped[str | None] = mapped_column(String(200), nullable=True)

    boss: Mapped["Boss"] = relationship(back_populates="flagged_abilities")

    def __repr__(self) -> str:
        return f"<BossFlaggedAbility {self.name} ({self.kind})>"


class BossAssignmentNote(Base):
    """An officer-pasted in-game cooldown-assignment note for one boss+difficulty, shown at the
    top of the ability-usage consistency view (/logs/bosses/<boss>/<difficulty>) filtered by the
    same ability chips that control the timeline below.

    `raw_text` is the note verbatim (semicolon-delimited `time`/`ph`/`tag`/`spellid`/`text`
    records, the standard in-game assignment-string export format), kept so it can be re-edited
    without reconstructing it from the parsed form. `assignments` is the parsed
    `[{time, phase, boss_spell_id, player, spell_id, text}, ...]` (see
    bot/assignment_notes.py:parse_assignment_note), computed once on save rather than on every
    page view. `spell_id` is a real WoW spell ID and matched directly against
    TrackedAbility.ability_id: no fuzzy name matching needed.

    Format detail: the note is a flat `key:value` stream separated by `;` (header
    `EncounterID:...;Difficulty:...;Name:...` followed by repeated records like
    `time:16;ph:1;tag:Grimaniel;spellid:359816;`). The header's `Name` value is sometimes glued
    directly onto the first `time:` record with no separator (`Name:Midnighttime:1;...`), so
    parse_assignment_note locates records by regex (splitting right before each `time:<digits>;`
    occurrence) rather than by counting `;`-delimited tokens.

    `time`/`phase` are converted to an absolute pull timestamp at display time via
    `Boss.example_phases`, using the *first* occurrence of a given phase id (a phase can recur,
    e.g. an intermission loop): see web/routers/logs.py:_assignment_note_context. Freeform `text`
    entries (e.g. `tag:everyone;text:Personals`) are parsed and stored but not displayed yet.

    Officer-edited directly on /logs/bosses/<boss>/<difficulty> rather than in /settings/;
    (boss_id, difficulty) is unique together, so pasting again replaces the existing note.
    """

    __tablename__ = "boss_assignment_notes"
    __table_args__ = (UniqueConstraint("boss_id", "difficulty"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id"))
    difficulty: Mapped[str] = mapped_column(String(20))
    raw_text: Mapped[str] = mapped_column(Text)
    assignments: Mapped[list] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    boss: Mapped["Boss"] = relationship(back_populates="assignment_notes")

    def __repr__(self) -> str:
        return f"<BossAssignmentNote boss_id={self.boss_id} {self.difficulty}>"


class BossPositionWindow(Base):
    """An officer-configured window of a pull (e.g. "Intermission", "Pre-Knockback") for the
    position-playback view in /logs/, officer-managed via /settings/.

    Resolved per pull against that pull's own WCL `phaseTransitions` (fetched live, not stored --
    see FightPositionCapture), so a window survives fights of varying length without needing an
    absolute timestamp. `start_phase_id`/`end_phase_id` match the `id` field WCL assigns to each
    phase transition (stable across pulls of the same encounter, since phase structure is fixed
    by encounter design); `*_offset_ms` shifts the resolved boundary earlier (negative) or later
    (positive) relative to that phase's start, e.g. "15 seconds before phase 4 starts".
    """

    __tablename__ = "boss_position_windows"

    id: Mapped[int] = mapped_column(primary_key=True)
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id"))
    label: Mapped[str] = mapped_column(String(100))
    # Officer-controlled display order within a boss, set by drag-to-reorder in /settings/ and
    # used by the Boss.position_windows relationship (phase position breaks ties for windows not
    # yet reordered). New/duplicated windows are appended (max + 1) so they land last.
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    start_phase_id: Mapped[int] = mapped_column(Integer)
    start_offset_ms: Mapped[int] = mapped_column(Integer, default=0)
    end_phase_id: Mapped[int] = mapped_column(Integer)
    end_offset_ms: Mapped[int] = mapped_column(Integer, default=0)
    # Which of this boss's BossMapImage rows (if any) to use as the playback background. Images
    # are uploaded once per boss and selected here rather than uploaded per window, so multiple
    # windows can share one image while each keeps its own zoom/offset framing below. Plain FK
    # (default RESTRICT) so deleting an in-use BossMapImage is rejected at the DB level too --
    # web/routers/settings.py checks for this first to give a clean error instead of a raw
    # IntegrityError. Changing which image a window points at resets zoom/offset back to
    # defaults, since the old framing was tuned for a different image. /settings/'s "Duplicate"
    # action (POST /settings/position-windows/{id}/duplicate) copies map image, zoom, offset and
    # bounding_box (plus phase config as a starting point) into a new window, for bosses with
    # several windows sharing one background/framing (e.g. "Line + Spread 1/2/3") -- those
    # windows typically share a coordinate frame too; officers Recalibrate the copy if not.
    map_image_id: Mapped[int | None] = mapped_column(
        ForeignKey("boss_map_images.id"), nullable=True
    )
    # What portion of map_image to display, expressed as zoom (1.0 = the crop's edge touches the
    # image's shorter native dimension) and the crop box's center as a percentage of the image's
    # own width/height. Deliberately NOT independent width/height percentages (the previous
    # design): that let the cropped region be a non-square rectangle, which then got stretched
    # (preserveAspectRatio="none") to fill the always-square playback SVG, distorting the image.
    # Computing crop width/height from zoom + the image's real aspect ratio guarantees the
    # cropped region is always a true square in pixels, so stretching it into the square viewBox
    # is a uniform scale with zero distortion. Officers adjust only zoom and x/y offset (drag to
    # pan, scroll to zoom) via the calibration control in /settings/, against the most recently
    # ingested pull that reached this window.
    zoom: Mapped[float] = mapped_column(Float, default=1.0)
    offset_x_pct: Mapped[float] = mapped_column(Float, default=50)
    offset_y_pct: Mapped[float] = mapped_column(Float, default=50)
    # Fixed {minX, minY, maxX, maxY} (WCL's raw coordinate units) used to normalize every pull's
    # player/boss x/y into 0-100 percentages. Calibrated once, from whichever pull is captured
    # first, then reused for every later pull of this window rather than recomputed per pull --
    # an auto-fit-to-observed-movement box changes the effective zoom pull to pull (whichever
    # pull's players happened to range further apart looks more zoomed out), which fights against
    # a fixed officer-uploaded map image sitting behind the dots. Cleared (and cached
    # FightPositionCapture rows deleted) via the "Recalibrate" action if the first pull that set
    # it turns out to have been unrepresentative (e.g. players stayed unusually clustered).
    # Derived by bot/wcl_positions.py:derive_bounding_box, which trims to the 2nd/98th percentile
    # of observed x/y before padding rather than using true min/max. Officers can also edit the
    # four numbers directly in /settings/'s calibration panel (useful for correcting a skewed box
    # without waiting on Recalibrate, or for matching a calibration already dialed in on another
    # instance); saving deletes this window's cached FightPositionCapture rows the same way
    # Recalibrate does, since their `samples` were normalized against the old box.
    bounding_box: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    boss: Mapped["Boss"] = relationship(back_populates="position_windows")
    map_image: Mapped["BossMapImage | None"] = relationship()

    def crop_box(self) -> dict[str, float]:
        """Derives {x_pct, y_pct, width_pct, height_pct} (percentages of map_image's own
        width/height) from zoom/offset_x_pct/offset_y_pct, always sizing the crop to a true
        square in real pixels regardless of the source image's aspect ratio: see the field
        comments above for why. Only meaningful once map_image is set.
        """
        crop_size_px = min(self.map_image.width, self.map_image.height) / self.zoom
        width_pct = crop_size_px / self.map_image.width * 100
        height_pct = crop_size_px / self.map_image.height * 100
        x_pct = self.offset_x_pct - width_pct / 2
        y_pct = self.offset_y_pct - height_pct / 2
        return {
            "x_pct": x_pct,
            "y_pct": y_pct,
            "width_pct": width_pct,
            "height_pct": height_pct,
        }

    def __repr__(self) -> str:
        return f"<BossPositionWindow {self.label}>"


class FightPositionCapture(Base):
    """Cached player x/y position samples for one (Fight, BossPositionWindow) pair, captured from
    Warcraft Logs right after the pull is ingested (see bot/cogs/logs.py, bot/wcl_positions.py:
    capture_position_window) for every BossPositionWindow configured on that boss, so /logs/
    never makes a live WCL call just from an officer opening a pull's Positions tab. Also
    captured on-demand from web/routers/logs.py as a fallback for pulls ingested before this
    existed, or a window added after its pull already happened.

    `bounding_box` is `{minX, minY, maxX, maxY}` (WCL's raw coordinate units, same as each
    sample's x/y) derived from this window's own samples, not WCL's whole-fight extent: a short
    window only covers part of the room the rest of the fight visits, so normalizing against the
    full-fight bounding box left the action looking off-center. Always square (see
    bot/wcl_positions.py:merge_position_samples) to match the playback view's square SVG
    container, so an officer-uploaded map image cropped square around the boss room lines up
    without distortion. `samples` is a flat, time-sorted list
    of `{timestamp_ms, player, class, x, y, hp_pct}` for every player who had a position-bearing
    DamageTaken/Healing event in the resolved window; the playback view interpolates between a
    player's nearest samples rather than this table storing a fixed-rate series.
    """

    __tablename__ = "fight_position_captures"
    __table_args__ = (UniqueConstraint("fight_id", "window_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    fight_id: Mapped[int] = mapped_column(ForeignKey("fights.id"))
    window_id: Mapped[int] = mapped_column(
        ForeignKey("boss_position_windows.id", ondelete="CASCADE")
    )
    start_ms: Mapped[int] = mapped_column(Integer)
    end_ms: Mapped[int] = mapped_column(Integer)
    bounding_box: Mapped[dict] = mapped_column(JSON)
    samples: Mapped[list] = mapped_column(JSON)

    def __repr__(self) -> str:
        return f"<FightPositionCapture fight={self.fight_id} window={self.window_id}>"


class Mount(Base):
    """A standalone mount tracked for distribution. Not tied to a specific boss.

    `order` is officer-set display order, edited via a plain number field on Add/Edit rather
    than drag-to-reorder (unlike `Tier.order`/`Boss.order`): a small, rarely-reordered list
    didn't need it. Defaults to the current mount count on Add, i.e. append to the end, so the
    newest mount gets the highest number. /settings/'s Mounts list sorts ascending (tying the
    display to how the field is edited); /checks/'s Mounts tab sorts descending, so a newly
    added mount lands at the top without every existing mount needing renumbering to push it
    there.
    """

    __tablename__ = "mounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    # kills_needed = ceil(wanting / drops_per_kill), see below.
    drops_per_kill: Mapped[int] = mapped_column(Integer, default=3)
    blizzard_mount_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order: Mapped[int] = mapped_column(Integer, default=0)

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
    """One character on the guild's tracked roster.

    `character_name` is the upsert key for /raid/'s "Sync from wowaudit" (Roster tab), matched
    against wowaudit's `/v1/characters` `name` field. Nothing on this row confers permissions:
    real officer access comes from Discord role membership (`bot/checks.py`,
    `web/deps.py:require_officer`).

    `discord_id` is nullable until linked from that same Roster tab, either via "Link via
    feedback channel" (auto-detects the single non-bot, non-officer member with access to the
    raider's channel under the `Feedbacks` category, `web/discord_client.py:
    find_feedback_channel_candidates`) or, when that can't resolve to exactly one candidate, an
    inline picker of every unclaimed Feedbacks-channel member across the whole category
    (`find_unclaimed_feedback_members`). `/checks/` tracking (kills, mounts, vault, gear) syncs
    and shows every active raider whether linked or not, since none of it needs Discord, and the
    vault history can't be backfilled for weeks a raider wasn't synced. Only things that actually
    message a raider (the Tuesday vault reminders, and `/settings/`' vault toggle list that mirrors
    them) filter to linked raiders (`discord_id IS NOT NULL`).

    `role` is one of `tank | healer | ranged | melee`, defaulted from the character's class on
    first sync (`shared/class_data.py:CLASS_DEFAULT_ROLE`) and never overwritten by subsequent
    syncs: officers set it per-raider in the web UI. See `sim_spec` below for why it isn't used
    to pick talent presets or exclude healers from Droptimizer runs.

    `is_active` is owned by the wowaudit roster sync, not set by hand: a raider no longer present
    in wowaudit's tracked roster is deactivated (and `discord_id` cleared) rather than deleted,
    so their kill/mount history survives while dropping out of every display.

    `deactivated_at` is stamped by that same sync when it deactivates a raider and cleared when
    they reappear in wowaudit. The vault and gear syncs keep covering a raider for
    `shared/roster.py:SYNC_GRACE` after it, since a raider briefly dropped from wowaudit and re-added
    a few days later would otherwise lose those weeks of vault/gear history for good (neither can
    be backfilled). Null for a raider deactivated before this column existed.

    `wowaudit_id` is wowaudit's own numeric character id (`/v1/characters`' `id` field), stamped
    during roster sync alongside `character_name` (web/routers/raid.py:_sync_roster). Nullable
    until the first roster sync after this column was added; not the upsert key itself
    (`character_name` still is, see above) but required by `/admin/`'s "Upload to wowaudit"
    wishlist button (POST /v1/wishlists) to identify which wowaudit character a Droptimizer/QE
    Live report belongs to -- a raider synced before this column existed simply can't be uploaded
    to until the next roster sync fills it in.
    """

    __tablename__ = "raiders"

    id: Mapped[int] = mapped_column(primary_key=True)
    character_name: Mapped[str] = mapped_column(String(50), unique=True)
    wowaudit_id: Mapped[int | None] = mapped_column(Integer, unique=True, nullable=True)
    realm_slug: Mapped[str] = mapped_column(String(50))
    wow_class: Mapped[str] = mapped_column(String(30))
    discord_id: Mapped[str | None] = mapped_column(
        String(20), unique=True, nullable=True
    )
    # Cached Discord tag (e.g. "name" or legacy "name#1234") for display, set when linked and
    # refreshed nightly (bot/discord_tags.py:sync_discord_tags) rather than looked up live on
    # every page view: tags rarely change and a live per-raider lookup either means N
    # concurrent GET /users/{id} calls (confirmed tripping Discord's rate limit past ~10
    # linked raiders) or an extra bulk API call on every page load for something that's
    # already cheaply available from the bot's own gateway member cache.
    discord_tag: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # The raider's personal Feedbacks-category channel id, stamped at link time (Roster tab's
    # "Link via feedback channel" and its unclaimed-members picker, web/routers/raid.py:
    # link_discord/link_discord_pick) rather than re-derived by matching channel name against
    # character_name on every notification: a channel is sometimes named after an alt/nickname
    # that doesn't match character_name exactly (e.g. a channel named "tiu" for a raider whose
    # character_name is "Vetiurinary"), which used to silently fall through to the BoE/vault
    # fallback channel. Cleared alongside discord_id whenever a raider is unlinked or deactivated.
    feedback_channel_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    deactivated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    role: Mapped[str] = mapped_column(String(10), default="melee")
    # Set once per raider in /raid/'s Roster tab (shared/class_data.py:CLASS_SPECS), separate
    # from `role` (too coarse to pick a talent preset or a spec-reference sim: "healer" alone
    # doesn't distinguish Restoration from Preservation) and from Blizzard's armory active_spec
    # (whatever this character was last logged out as, which may not be the spec they actually
    # raid as: e.g. flexing back to their off-role's leveling spec between raids). Used by
    # scripts/run_raidbots_sims.py to pick a SimcTalentPreset and know which spec to sim a real
    # raider as, without relying on Raidbots' own armory lookup.
    sim_spec: Mapped[str | None] = mapped_column(String(30), nullable=True)
    # Populated every 2 hours (bot/cogs/sync_kills.py:sync_raider_gear_and_profile) from Blizzard's
    # character profile-summary endpoint. Feeds the `race=`/`level=` lines of a generated SimC
    # profile so bot/raidbots_automation.py's paste-based sims never need a live Blizzard call of
    # their own. Nullable until the first gear sync runs for a newly added raider.
    race: Mapped[str | None] = mapped_column(String(30), nullable=True)
    level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Officer-set, managed in /settings/'s Vault tab: season-long manual overrides for
    # bot/cogs/vault_reminders.py's Tuesday-morning M+ vault reminder, for a raider who's decided
    # they're done chasing that reward this season (e.g. already has their full BIS list). Persist
    # until an officer unsets them, or until the season changes -- see
    # shared/app_settings.py:reset_vault_toggles_if_new_season(), called from sync_vault() so both
    # flags are cleared for every raider the first sync of a new season, rather than silently
    # carrying a prior season's "done chasing this" decision into one nobody's made that call for.
    # `vault_mplus_done`: the reminder switches from "3 M+ slots at +10+" to "fewer than 3 total
    # vault options across Raid/M+/World this week" (shared/vault.py:vault_option_count): they
    # can still be nudged if their vault is genuinely empty, just not held to the M+-specific bar.
    vault_mplus_done: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # `vault_fully_done`: blocks the Tuesday reminder outright, regardless of vault_mplus_done or
    # this week's actual vault state.
    vault_fully_done: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # `vault_crests_done`: independently blocks just the Myth Track crest-cap sentence
    # (bot/cogs/vault_reminders.py:_crest_message) for a raider who's decided they're done
    # chasing crest catch-up this season -- separate from vault_fully_done/vault_mplus_done,
    # which are both specifically about M+ vault gear, not crests.
    vault_crests_done: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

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


class AppSetting(Base):
    """Single-row table (id is always 1) for admin-toggleable feature flags that need to be
    flippable at runtime from /admin/, unlike an env var kill switch (which needs a redeploy).
    shared/app_settings.py:get_app_settings() is the only place this row should be read or
    written, creating it with every flag defaulting on if it doesn't exist yet.

    `logs_import_enabled` controls whether /logs/'s manual "Import report" form (super-admin
    only, for seeding a report into an environment without waiting for the raid-night poller) is
    shown at all, so the super admin can hide it day to day and only turn it back on when they
    actually need to import something.

    `raid_bis_ingest_enabled` controls whether /raid/'s BIS tab shows the "Add a Droptimizer sim"
    manual paste form (open to any officer, unlike the import-report flag above). Only gates the
    HTTP route (`POST /raid/bis/ingest`), not `web/routers/raid.py:_ingest_droptimizer` itself,
    which the automated Droptimizer runs (`scripts/run_raidbots_sims.py`) call directly and must
    keep working regardless of this flag.

    `survey_responses_enabled` controls whether the persistent "Fill in survey" button posted by
    `/post_season_survey` (see bot/cogs/apply.py:SurveyView.survey_button) accepts new responses:
    off rejects the click with an ephemeral message before opening the class/role picker, rather
    than hiding/removing the button on an already-posted embed (a persistent view has no
    per-message toggle short of editing every embed it was ever posted to).

    `checks_synced_at` is stamped by `shared/app_settings.py:touch_checks_synced_at()` at the end
    of a successful `sync_kills()`/`sync_mounts()`/`sync_vault()` run (both the shared 2-hour
    background loop in `bot/cogs/sync_vault.py` and any of `/admin/`'s individual "Sync ..."
    buttons), so `/checks/`'s "Last synced" indicator reflects whichever of the three most
    recently completed rather than needing a per-tab timestamp. Left unset (`None`) if every sync
    has ever failed before reaching that point (e.g. no Blizzard token).

    `vault_toggles_reset_season_id` tracks which `Season` every `Raider.vault_mplus_done`/
    `vault_fully_done`/`vault_crests_done` was last bulk-reset for (`shared/app_settings.py:
    reset_vault_toggles_if_new_season()`, called from `sync_vault()`): the first vault sync that
    sees a different current season than this clears all three flags for every raider and updates
    this to that season's id, so the reminder cog doesn't carry a prior season's "done chasing
    this" decision into a new one nobody's made that call for. Backfilled to the current season at
    migration time (rather than left null) so upgrading doesn't itself trigger an immediate reset
    of whatever officers already had set.

    `vault_mplus_slots_required` is the officer-editable bar for the Tuesday M+ reminder
    (`bot/cogs/vault_reminders.py`) and /checks/'s Vault tab "meets requirement" flag
    (`web/routers/checks.py`): how many of the 3 M+ vault slots must be filled at
    `shared/vault.py`'s `MPLUS_REQUIREMENT_LEVEL` (fixed at +10, not editable) for an untoggled
    raider. 0 disables the M+-specific check entirely (`shared/vault.py:meets_mplus_requirement`).
    Editable in /settings/'s Vault tab rather than a code constant, since the guild expects to
    lower this partway through a season once the initial "all 3" push settles.

    `vault_mplus_reminder_message`/`vault_options_reminder_message`/`vault_crest_reminder_message`
    are the Tuesday reminder templates (see `bot/cogs/vault_reminders.py:_reminder_message`),
    editable in /settings/'s Vault tab so wording can change without a redeploy. Formatted with
    `str.format`; `vault_mplus_reminder_message` accepts `{mplus_slots_required}`, `{mplus_done}`,
    `{mplus_required}`, `{mplus_missing}`; `vault_options_reminder_message` accepts
    `{options_target}`, `{options_done}`, `{options_missing}` (see `shared/vault.py`'s
    `qualifying_mplus_run_count`/`mplus_runs_required`/`vault_option_count`/`OPTIONS_TARGET`);
    `vault_crest_reminder_message` accepts `{myth_missing}` (see `shared/vault.py`'s
    `crest_target`/`MYTH_CREST_UNCAPPED_BONUS`). Unlike the other two, the crest message is
    appended onto whichever (if either) of them fires rather than being its own exclusive branch,
    and fires on its own for a raider who's otherwise fully done for the week (including one with
    `vault_fully_done` set) as long as they're short of this week's Myth Track crest cap -- crest
    catch-up is a separate weekly currency from M+ vault slots, so being "done with vault" doesn't
    mean done with crests. It has its own override, `Raider.vault_crests_done`, rather than
    reusing `vault_fully_done`, for exactly that reason. Validated at edit time
    (`web/routers/settings.py: update_vault_settings`) against those exact placeholders so a typo
    can't blow up the reminder loop for every raider at send time.

    `wowaudit_wishlist_preserve_days` is the officer-editable freshness window /admin/'s "Upload
    to wowaudit" button checks before overwriting a character's wowaudit wishlist (see
    `WowauditWishlistUpload`'s docstring for the full comparison this gates and what "freshness"
    actually measures here): a wowaudit-side report that differs from what this app last pushed is
    left untouched as long as it's within this many days old, on the assumption it's a raider's
    own more-recent manual upload rather than something stale to just overwrite. Editable in
    /admin/ rather than a code constant since officers may want to loosen or tighten it once they
    see how it behaves in practice.

    `wowaudit_auto_upload_enabled` gates whether the scheduled Droptimizer/QE Live sim runs
    (`bot/cogs/sync_droptimizer_sims.py`/`sync_qe_upgrade_finder.py`) also push to wowaudit
    afterward (`web/routers/admin.py:run_wowaudit_wishlist_upload`), independently of
    `sim_automation_enabled` below (which gates the sims themselves): lets an officer turn off
    unattended wowaudit writes without also disabling the sim automation itself. The manual
    "Upload to wowaudit" button is unaffected either way, same rationale as `raid_bis_ingest_enabled`
    leaving the automated ingest path alone.

    `sim_automation_enabled` gates whether the scheduled Mon/Wed/Thu Droptimizer *and* QE Live sim
    runs happen at all (checked by both `bot/cogs/sync_droptimizer_sims.py:run_scheduled_sims` and
    `sync_qe_upgrade_finder.py:run_scheduled_qe_sims`): one combined runtime toggle for both,
    rather than two, since officers think of "the sims" as one thing to pause, not two independent
    automations. Distinct from the env-var kill switches `DROPTIMIZER_AUTOMATION_ENABLED`/
    `QE_AUTOMATION_ENABLED`, which additionally hide/404 each button and dropdown on /admin/ itself
    (a redeploy-requiring "does this experimental feature exist at all" switch) -- this only pauses
    the *unattended* schedule, so the manual "Run Droptimizer now"/"Run QE Live upgrade finder now"
    buttons keep working even while this is off, for an ad-hoc run without turning the whole
    schedule back on.

    `survey_embed_title`/`survey_embed_description` are the embed `/post_season_survey` posts,
    edited in /surveys/'s Questions tab. Only affects embeds posted after the edit: one already
    posted keeps its text, though its button always opens the current SurveyQuestion set.
    """

    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    logs_import_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    raid_bis_ingest_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    survey_responses_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    wowaudit_wishlist_preserve_days: Mapped[int] = mapped_column(Integer, default=7)
    wowaudit_auto_upload_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    sim_automation_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    checks_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    vault_toggles_reset_season_id: Mapped[int | None] = mapped_column(
        ForeignKey("seasons.id"), nullable=True
    )
    vault_mplus_slots_required: Mapped[int] = mapped_column(Integer, default=3)
    vault_mplus_reminder_message: Mapped[str] = mapped_column(
        String(500),
        default=(
            "Just a friendly reminder: you don't currently have all "
            "{mplus_slots_required} Mythic+ vault slots filled at a +10 or higher this week "
            "({mplus_done}/{mplus_required} qualifying runs)."
        ),
    )
    vault_options_reminder_message: Mapped[str] = mapped_column(
        String(500),
        default=(
            "Just a friendly reminder: you don't currently have "
            "{options_target} vault options this week."
        ),
    )
    vault_crest_reminder_message: Mapped[str] = mapped_column(
        String(500),
        default=("You're missing {myth_missing} Myth Track crests this week."),
    )
    survey_embed_title: Mapped[str] = mapped_column(
        String(256), default=SURVEY_EMBED_TITLE
    )
    survey_embed_description: Mapped[str] = mapped_column(
        Text, default=SURVEY_EMBED_DESCRIPTION
    )


class SurveyQuestion(Base):
    """An officer-editable free-text question on the season survey's Discord modal, edited in
    /surveys/'s Questions tab and shown in `sort_order`, after the built-in "Who are you?" name
    field. Class, main role and off-specs stay built in (bot/cogs/apply.py's step-1 dropdowns)
    because /surveys/' Planning tab is computed from them. Capped at
    shared/survey.py:MAX_CUSTOM_QUESTIONS, Discord's 5-input modal limit minus the name field.

    `long` picks a paragraph input over a single-line one. Answers are stored on SeasonSurvey
    as a label snapshot rather than by this row's id, so editing or deleting a question is
    always safe, even mid-season.
    """

    __tablename__ = "survey_questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    sort_order: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(45))
    placeholder: Mapped[str | None] = mapped_column(String(100), nullable=True)
    long: Mapped[bool] = mapped_column(Boolean, default=False)
    required: Mapped[bool] = mapped_column(Boolean, default=False)


class SeasonSurvey(Base):
    """An end-of-tier survey response submitted via Discord.

    `answers` holds the custom SurveyQuestion answers as `[{"question": label, "answer": text}]`
    in the order asked, blank optional answers omitted (shared/survey.py:snapshot_answers).
    """

    __tablename__ = "season_surveys"

    id: Mapped[int] = mapped_column(primary_key=True)
    discord_id: Mapped[str] = mapped_column(String(20))
    discord_username: Mapped[str] = mapped_column(String(100))
    discord_display_name: Mapped[str] = mapped_column(String(100))
    ingame_name: Mapped[str] = mapped_column(String(50))
    wow_class: Mapped[str] = mapped_column(String(30))
    role: Mapped[str] = mapped_column(String(20))
    off_specs: Mapped[str | None] = mapped_column(String(500), nullable=True)
    answers: Mapped[list] = mapped_column(JSON, default=list)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # FK to Season, not a specific Tier/Boss the way Fight has: SeasonSurvey only ever needs to
    # be grouped/filtered the same way Kills/Boss Loot already group by season. Nullable because
    # rows submitted before this column existed have no way to know which season they belonged
    # to at insert time (see the 0075 migration's backfill, and 0104's later FK conversion of
    # what was originally a plain string). Stamped automatically at submission time
    # (bot/cogs/apply.py) from shared/season_resolution.py:current_season(): /post_season_survey
    # takes no arguments.
    season_id: Mapped[int | None] = mapped_column(
        ForeignKey("seasons.id"), nullable=True
    )
    season: Mapped["Season | None"] = relationship()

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
    # Officer-entered at /boe_looted time (optional): BoEs can roll random secondary stats and an
    # occasional tertiary (leech/avoidance/speed), neither of which this model tracks as its own
    # column since they're free-form and don't need to be queried/filtered on, just read by an
    # officer deciding which listing is which once several of the same slot are up for sale.
    # Deliberately left out of the Discord messages bot/cogs/boes.py sends (looted/sold/payout
    # notifications): those are for the raider, this is officer-only bookkeeping, shown on
    # /boes/'s table.
    notes: Mapped[str | None] = mapped_column(String(200), nullable=True)
    looted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Same FK-to-Season dimension as SeasonSurvey.season_id: see that field's comment. Stamped
    # automatically at /boe_looted time (bot/cogs/boes.py) from current_season().
    season_id: Mapped[int | None] = mapped_column(
        ForeignKey("seasons.id"), nullable=True
    )
    season: Mapped["Season | None"] = relationship()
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
    # Separate from gold_traded above: gold_traded tracks the raider's 20% cut being handed to
    # them in-game, this tracks the guild's 80% cut being deposited into the guild bank: two
    # independent payout legs of the same sale. Its notification (bot/cogs/boes.py's notify_loop)
    # always posts to the fallback channel rather than the raider's own, and never @mentions them,
    # since it's officer bookkeeping about the guild's cut rather than something owed to them.
    guild_cut_deposited: Mapped[bool] = mapped_column(Boolean, default=False)
    guild_cut_deposited_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    guild_cut_deposited_notification_sent: Mapped[bool] = mapped_column(
        Boolean, default=False
    )

    raider: Mapped["Raider"] = relationship()

    def player_cut(self) -> int | None:
        if self.sale_amount is None:
            return None
        return self.sale_amount // 5  # 20%

    def guild_cut(self) -> int | None:
        if self.sale_amount is None:
            return None
        return self.sale_amount - self.player_cut()  # 80%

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
    # Computed JSON (deaths with damage/heal/absorb/buff timeline, raid cooldown usage, potion
    # usage, per-death cooldown/consumable status) derived from FightRawEvents via
    # bot/wcl_analysis.py:analyze_fight(). Recomputable at any time with no WCL API calls, since
    # the raw events are already stored: bot/wcl_reanalyze.py:reanalyze_fights() (CLI wrapper
    # scripts/reanalyze_fights.py, --current-season-only flag). Runs automatically nightly over
    # the full history as part of the 1am UTC loop in bot/cogs/sync_kills.py, and whenever a
    # TrackedAbility/RequiredBuffGroup is added/edited/deleted in /settings/ -- that auto-trigger
    # passes current_season_only=True (the live season's pulls, plus any fight whose boss doesn't
    # resolve to a configured Boss yet), since a past season's pulls are done and rarely
    # revisited; run the CLI script with no flag for a full pass if an old season needs one.
    analysis: Mapped[dict] = mapped_column(JSON)
    # Cached result of /logs/'s Buffs tab (which RequiredBuffGroup rows this pull's roster is
    # missing), computed from FightRawEvents.buff_tables at ingestion time alongside `analysis`
    # above -- see bot/cogs/logs.py and bot/wcl_buffs.py:missing_buffs_for_fight. Recomputed for
    # free (no WCL calls, since buff_tables already has everything needed) by
    # bot/wcl_reanalyze.py whenever a RequiredBuffGroup is added/edited/deleted, the same way
    # `analysis` is recomputed for a TrackedAbility change. Null only for a pull ingested before
    # buff_tables capture existed; the Buffs tab falls back to a one-time live WCL fetch for
    # those (web/routers/logs.py:_capture_buff_tables).
    buff_check: Mapped[dict | None] = mapped_column(JSON, nullable=True)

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
    # windows: unfiltered per-report healing volume is 1M+ events (confirmed against the
    # live API), same problem Buffs already has, but healing has no small fixed vocabulary
    # to filter by like ability names do.
    healing: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    player_details: Mapped[dict] = mapped_column(JSON)
    # Distinct {name, ability_id, icon} derived from damage_taken/debuffs at ingest time: a
    # small cached index so BossFlaggedAbility search doesn't have to unnest every raw event
    # (see bot/wcl_analysis.py:distinct_ability_names).
    damage_ability_names: Mapped[list] = mapped_column(
        JSON, default=list, server_default="[]"
    )
    debuff_ability_names: Mapped[list] = mapped_column(
        JSON, default=list, server_default="[]"
    )
    # Distinct {name, ability_id, icon} of killing abilities (from `deaths`) that never appear
    # in this fight's own `damage_taken` -- an outright kill with no DamageTaken event at all
    # (see bot/wcl_analysis.py:distinct_death_only_ability_names). Unioned into
    # damage_ability_names' avoidable-damage/display-name search so those abilities are
    # findable too, not just ones that generated real damage.
    death_only_ability_names: Mapped[list] = mapped_column(
        JSON, default=list, server_default="[]"
    )
    # Boss-applied (NPC-sourced) debuffs on players, fight-wide (WCL Debuffs dataType,
    # hostilityType=Friendlies): used to check whether an officer-flagged heal-absorb debuff
    # (BossFlaggedAbility kind="heal_absorb") was active when a raider used a healthstone/
    # healing potion.
    debuffs: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # Midnight Falls-specific: the self-applied "Glimmering" debuff marking who is currently
    # holding a Dawn Crystal (WCL Debuffs dataType, hostilityType=Friendlies, filtered to
    # ability.name="Glimmering"): empty for every other boss. Self-sourced (source == target),
    # so unlike `debuffs` above this is fetched without the NPC-source-only filter. Getting hit
    # by Heaven's Glaives/Dark Quasar/Starsplinter/Criticality while holding the crystal spawns a
    # soak orb on the floor: a mistake regardless of BossFlaggedAbility config, so this is
    # matched by hardcoded ability names in bot/wcl_analysis.py:dawn_crystal_violations() rather
    # than an officer-configurable list.
    dawn_crystal_debuffs: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Twin Fangs-specific: real "cast" events (WCL Casts dataType, hostilityType=Enemies,
    # filtered to ability.name="Corrosive Spit") from each Spawn of Vexhul add, carrying the
    # `targetID` the add actually cast at -- empty for every other boss. Needed because the
    # Corrosive Spit damage_taken hit itself doesn't say who was the intended target: it's an
    # AoE frontal that can also land on a bystander who wasn't cast at (confirmed against a
    # live report: two players hit 1ms apart from the same sourceInstance, only one of them
    # matched by a same-sourceInstance cast event). See
    # bot/wcl_analysis.py:eternal_venom_violations() for how this distinguishes an expected hit
    # from a "stood in the frontal" violation. Only the `type == "cast"` events matter for
    # matching (not the preceding "begincast"), but both are stored since the fetch is
    # unfiltered by type, same as `debuffs` above.
    corrosive_spit_casts: Mapped[list] = mapped_column(
        JSON, default=list, server_default="[]"
    )
    # Every roster member's full, unfiltered buff-aura table for this pull (WCL `table` query,
    # `[{actor_id, auras: [{guid, bands}]}]`), captured once at ingestion for RequiredBuffGroup
    # checking (/logs/'s Buffs tab). Unfiltered by ability id -- confirmed against the live API
    # that a per-target `table` call already returns everything the player had regardless (see
    # bot/wcl_client.py:fetch_report_table) -- so a RequiredBuffGroup added later can be checked
    # retroactively against already-ingested pulls via reanalyze with no further WCL calls, the
    # same way `casts` above already lets a newly tracked TrackedAbility be reanalyzed for free.
    # Empty for pulls ingested before this existed; /logs/'s Buffs tab falls back to a live
    # capture the first time it's opened for one of those (see
    # web/routers/logs.py:_capture_buff_tables), same fallback pattern as position capture.
    buff_tables: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # Every NPC-sourced cast in the fight (WCL Casts dataType, hostilityType=Enemies,
    # unfiltered by ability or actor -- every boss unit and every add, not just the
    # BossFlaggedAbility-curated subset above), each event carrying its own `source_name`
    # (resolved from the report's masterData.actors at ingest time, since this list has no
    # player roster to fall back on the way FightRawEvents.casts' player-only actors does).
    # Feeds "boss timers" on the consistency view (see
    # bot/wcl_analysis.py:boss_cast_usage_entries), a much broader, uncurated companion to the
    # avoidable-damage/heal-absorb overlay: costs ~20 WCL API points/report (confirmed against
    # the live API), so unlike damage_taken/debuffs this is a real per-report fetch cost, not
    # free reanalyze fodder -- see bot/cogs/logs.py's ingestion for the fetch itself. Empty for
    # pulls ingested before this existed and not backfilled beyond the current season, since
    # WCL archives reports after ~4 weeks (see CLAUDE.md's Warcraft Logs integration section).
    # Also carries Entombed Sentinels' Vitriolic Stasis self-buff apply/removebuff events (WCL
    # Buffs dataType, hostilityType=Enemies, cheap since it's name-filtered) folded in at ingest
    # time rather than given its own column, keeping this list self-contained the same way
    # source_name is baked in above: entombed_sentinels_mark_violations reads its removebuff as
    # the intermission's real end (see the comment above ENTOMBED_VITRIOLIC_STASIS_BUFF_ID for
    # why that's a better anchor than the Concealing Shadows cast).
    boss_casts: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # Distinct {name, ability_id, icon} derived from boss_casts at ingest time, same small
    # cached-index pattern as damage_ability_names/debuff_ability_names above: lets both the
    # consistency view's "Boss casts & timers" legend and /settings/'s Ability Display Names
    # search find a boss cast without unnesting the full boss_casts list per request.
    boss_cast_ability_names: Mapped[list] = mapped_column(
        JSON, default=list, server_default="[]"
    )
    # Every interrupt landed on an enemy cast this fight (WCL Interrupts dataType, unfiltered by
    # ability or actor -- boss-agnostic, like boss_casts above). Each event's `abilityGameID` is
    # the interrupt spell used, `extraAbilityGameID` the boss spell that got cut short (WCL's own
    # naming) -- confirmed against the live API that a normal cast-time spell has no distinct
    # "successfully completed" event in the Casts table to measure a full duration against, only
    # `begincast`, so an interrupt is reported as elapsed-into-cast (see
    # bot/wcl_analysis.py:coiled_altar_wail_of_terror_interrupts) rather than time remaining.
    # Costs a real per-report WCL fetch like boss_casts, not free reanalyze fodder. Empty for
    # pulls ingested before this existed and not backfilled beyond the current season (WCL
    # archives reports after ~4 weeks, see CLAUDE.md's Warcraft Logs integration section).
    interrupts: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # Mythic Twin Fangs only (empty for every other boss/difficulty): where each Broodling of
    # Ithraz add spawned, for bot/wcl_analysis.py:twin_fangs_broodling_waves. Two trimmed
    # event kinds, both carrying x/y: `type == "damage"` is the first position-sampled hit on
    # each Broodling instance (the add's own position, WCL resourceActor 2), and `type ==
    # "cast"` is the interrupting player's own cast at a Broodling, matched to a Visceral
    # Burst interrupt (the *kicker's* position, resourceActor 1). Broodlings never move, so
    # one sample per add is its spawn spot. The kicker cast is a fallback for an add kicked
    # before anything damaged it: confirmed against the live API that such an add has no event
    # carrying its own position at all (its begincast and the interrupt carry none; the combat
    # log only writes a unit's position on damage/heal/cast-success). Costs two small per-fight
    # WCL fetches (target-name filtered, windowed from the first Rouse the Brood cast), only
    # made for pulls that have one.
    broodling_position_events: Mapped[list] = mapped_column(
        JSON, default=list, server_default="[]"
    )
    # Mythic The Coiled Altar's Unnerving Fixation ghosts ("Manifestation of Dread"): one
    # {timestamp, sourceID, sourceInstance, x, y} per ghost, from its spawn-time summon-aura cast
    # (bot/wcl_analysis.py:COILED_ALTAR_GHOST_SPAWN_ABILITY_ID). Confirmed against the live API
    # that this (and its Unnerving Fixation cast, at the same spot) is the only time a ghost's
    # position is ever logged -- nothing while it chases -- so coiled_altar_ghost_movers can only
    # work from where each ghost started. Spawn casts exist on every difficulty; only Mythic's
    # collision analysis reads them. Costs one small whole-report WCL fetch (ability-id
    # filtered, so near-empty for any other boss). Empty for pulls ingested before this existed
    # and not backfilled (scripts/backfill_coiled_altar_ghost_spawns.py).
    coiled_altar_ghost_spawns: Mapped[list] = mapped_column(
        JSON, default=list, server_default="[]"
    )

    fight: Mapped["Fight"] = relationship(back_populates="raw_events")


class CastAbilityName(Base):
    """Global index (one row per distinct ability name ever seen in an ingested Casts event
    across every report) letting `bot/wcl_reanalyze.py:lookup_ability` resolve a newly added
    TrackedAbility's `ability_id`/`icon` via a single indexed lookup instead of live-scanning
    `FightRawEvents.casts` with `jsonb_array_elements` -- confirmed ~2-3s for a name that's never
    been cast, since Postgres has to scan the whole table before concluding no match (the same
    problem `damage_ability_names`/`debuff_ability_names` solve for `BossFlaggedAbility` search,
    but this one needs to search globally rather than per-boss, so a per-fight JSON cache alone
    wouldn't be enough).

    Upserted incrementally as each fight is ingested (`bot/cogs/logs.py`, `ON CONFLICT (name) DO
    NOTHING` -- the first-seen ability_id/icon for a name never changes), and backfilled once
    from existing history in the migration that added this table. Keyed by name, not
    `ability_id`, since `lookup_ability` itself is always a name lookup (TrackedAbility is
    matched by name, not spellID -- see `bot/tracked_abilities.py`).
    """

    __tablename__ = "cast_ability_names"

    name: Mapped[str] = mapped_column(String(255), primary_key=True)
    ability_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    icon: Mapped[str | None] = mapped_column(String(255), nullable=True)


class FightAbilityUsage(Base):
    """Lean, precomputed ability-usage timing for one fight, across every actor (not just
    raiders who died): feeds the per-boss consistency view (`/logs/bosses/...`), which needs
    to page through every pull of a boss at once. Kept separate from `Fight.analysis` (which is
    dominated by verbose per-death hit-by-hit timelines this view doesn't need, confirmed to
    average ~400KB/fight) so that view stays cheap regardless of how many pulls a boss has.

    Written at ingest time right after each new pull is committed
    (`bot/wcl_reanalyze.py:write_ability_usage`), then rewritten by every
    `bot/wcl_reanalyze.py:reanalyze_fights()` pass (nightly 1am UTC, TrackedAbility-CRUD-triggered,
    and /admin/'s button) alongside `Fight.analysis`.
    """

    __tablename__ = "fight_ability_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    fight_id: Mapped[int] = mapped_column(ForeignKey("fights.id"), unique=True)
    # [{player, class, name, kind, ability_id, icon, timestamp_ms, target, target_class}, ...] --
    # target/target_class are only populated for kind="external"/"battle_res" (who the cast
    # landed on); kind="death" entries are a synthetic pseudo-ability, not a real cast: see
    # bot/wcl_analysis.py:fight_ability_usage/death_usage_entries.
    usage: Mapped[list] = mapped_column(JSON)

    fight: Mapped["Fight"] = relationship(back_populates="ability_usage")


class TrackedAbility(Base):
    """Every ability tracked in Warcraft Logs pull analysis: per-class defensive/external/raid
    cooldowns as well as universal healthstone/healing/combat potions. Officer-managed via
    /settings/ (Logs tab) since both cooldown line-ups and potion names change every tier/expansion
    and shouldn't require a code deploy. Replaces what used to be a hardcoded `CLASS_COOLDOWNS`
    dict plus a separate `LogsConsumable` table.

    `interrupt`/`dispel` are matched the same way as every other kind (against Casts events by
    name), with no separate WCL Interrupts/Dispels dataType fetch.

    `wow_class` is null for universal entries (healthstone/healing_potion/combat_potion), which
    anyone can use regardless of class. `cooldown_seconds` is null for single-use consumables
    (healthstone/healing potion share Blizzard's "Potion" category cooldown: effectively one
    use per pull: so they're tracked as single-use rather than a real elapsed-time cooldown).

    Matched by ability name against WCL cast events rather than spell ID, since ability names
    are stable across talent/scaling changes and WCL already resolves them for us. `ability_id`/
    `icon` are captured once from our own ingested Casts events the first time anyone actually
    casts it (global across every report, not just one pull): self-heals on the next
    reanalyze once cast, since a per-fight lookup alone would miss any pull nobody used it in.

    kind:
      - "defensive": self-cast, reduces damage taken or prevents death
      - "external": cast on someone else (defensive cooldowns healers/tanks give raiders)
      - "raid": raid-wide damage mitigation cooldown (Anti-Magic Zone, Aura Mastery, ...)
      - "healing": raid-wide healing cooldown (Tranquility, Divine Hymn, ...)
      - "dps": raid-wide or personal damage cooldown
      - "battle_res": in-combat resurrection (Rebirth, Raise Ally, ...)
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
    """Every ability/cooldown pair from the most recent RenegadesExport addon upload
    (see addon/RenegadesExport/README.md), regardless of whether it's currently a
    TrackedAbility.

    Keyed by `ability_id` (the WoW spellID) rather than name: two abilities across different
    specs of the same class can share a display name (e.g. Feral's and Guardian's both-named
    "Berserk" are different spells with different spellIDs), and keying by name alone would
    silently discard whichever spec's entry wasn't uploaded most recently, since spellID is
    always unique but name isn't. `class_name`/`spec_name` are captured for context only (which
    class/spec produced this row): TrackedAbility itself has no spec dimension, so this
    doesn't disambiguate same-name-same-class-different-spec entries when backfilling a
    TrackedAbility's cooldown_seconds/ability_id by name (see lookup_exported_cooldown,
    lookup_exported_ability_id).

    Storing the whole export (not just matches against already-tracked abilities) means an
    officer can browse/bulk-add or single-add a new TrackedAbility later and have its
    cooldown_seconds auto-filled from here, instead of needing to re-upload the export or type
    the cooldown in from memory. `ability_id` also lets a new TrackedAbility's Wowhead link
    resolve immediately, instead of waiting for someone to actually cast it in an ingested log
    (see bot.wcl_reanalyze.lookup_ability). `icon` is only ever populated by the Blizzard talent
    sync (bot.wcl_talents._fetch_spell_icons, via Blizzard's per-spell media endpoint): the
    addon can't read WCL's icon-name string client-side, so addon-sourced rows leave it unset
    (see store_cooldown_export, which preserves an existing icon rather than clobbering it with
    None when the addon re-uploads a row the talent sync already found one for).
    """

    __tablename__ = "ability_cooldown_exports"

    ability_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    cooldown_seconds: Mapped[int] = mapped_column(Integer)
    icon: Mapped[str | None] = mapped_column(String(200), nullable=True)
    class_name: Mapped[str | None] = mapped_column(String(20), nullable=True)
    spec_name: Mapped[str | None] = mapped_column(String(30), nullable=True)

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


class WowAuditRaid(Base):
    """A raid day pulled from wowaudit (https://wowaudit.com/api), synced on demand via the
    "Sync from wowaudit" button on /raid/'s Upcoming Raids tab rather than fetched live on
    every page view.

    `signups`/`encounters` are stored as the raw JSON wowaudit returns for `GET /v1/raids/{id}`
    (per-character status/role/comment; per-boss enabled flag plus a `selections` list of which
    characters are picked for that specific boss) rather than modeled relationally: this data
    is display-only for now and wowaudit remains the source of truth, so there's nothing to join
    against locally yet. `encounters[].selections` (a per-boss list of
    `{character_id, selected, class, role}`) is wowaudit's real per-boss lineup data -- the same
    data its own `selections_image` field is rendered from, which we don't store. See
    `web/routers/raid.py:_selection_grid`/`_encounter_rosters` for how the per-boss lineup table
    is built from it.

    Each signup carries two role fields that can disagree: `signup.character.role` is the
    character's default/roster-configured role in wowaudit, while the top-level `signup.role` is
    their role for that specific raid (e.g. flexing an offspec). The latter is what's shown.

    Sync upserts by `wowaudit_id` rather than delete-all-then-insert, so a `boss_order` override
    survives a re-sync; only the next `UPCOMING_RAID_DAYS` raid days are pulled, matching the
    guild's Wed/Thu schedule. Unrelated to the Roster tab's own "Sync from wowaudit" button,
    which pulls `GET /v1/characters` and upserts `Raider` rows directly, storing nothing here
    (see `web/wowaudit_client.py:fetch_characters`).
    """

    __tablename__ = "wowaudit_raids"

    id: Mapped[int] = mapped_column(primary_key=True)
    wowaudit_id: Mapped[int] = mapped_column(Integer, unique=True)
    date: Mapped[str] = mapped_column(String(10))
    start_time: Mapped[str] = mapped_column(String(5))
    end_time: Mapped[str] = mapped_column(String(5))
    instance: Mapped[str] = mapped_column(String(100))
    difficulty: Mapped[str] = mapped_column(String(20))
    signups: Mapped[list] = mapped_column(JSON)
    encounters: Mapped[list] = mapped_column(JSON)
    # Officer-set override of boss display order for this specific raid night, set via the
    # reorder arrows in /raid/{id}: falls back to Boss.order from /settings/ when unset,
    # since a raid night's actual pull order can differ from the tier's usual order (e.g.
    # skipping a boss on farm, or doing a progression attempt first). Stored as lowercase
    # encounter names (matching wowaudit's encounter names case-insensitively), not boss ids,
    # since there's no FK to our own Boss table (see class docstring).
    boss_order: Mapped[list | None] = mapped_column(JSON, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    def __repr__(self) -> str:
        return f"<WowAuditRaid {self.date} {self.instance}>"


class WowauditWishlistUpload(Base):
    """One row per raider (unique), recording the Heroic/Mythic report_id(s) /admin/'s "Upload to
    wowaudit" button most recently pushed to that character's wowaudit wishlist -- the DPS
    (DroptimizerSim) or healer (QeUpgradeFinderSim) equivalent of a report doesn't matter here,
    since a wowaudit wishlist doesn't distinguish which of our automations produced it.

    Exists so a re-upload can tell "wowaudit's current state is still something this app pushed"
    (safe to overwrite with a fresh sim) apart from "a raider replaced it with their own upload
    since" (should be left alone, at least for a while):
    `web/routers/admin.py:_upload_raider_wishlists` fetches wowaudit's live state
    (`GET /v1/wishlists`, web/wowaudit_client.py:fetch_wishlists) and checks whether its single
    `report_id` for this character+spec equals *either* `heroic_report_id` or `mythic_report_id`
    here. A match (either one) means wowaudit's current state is still something this app pushed,
    so it's safe to overwrite. Neither matching means *something* uploaded a different report
    since -- almost certainly the raider themselves, since nothing else in this codebase writes to
    wowaudit -- so it's preserved rather than clobbered, but only while that other report is
    within `AppSetting.wowaudit_wishlist_preserve_days`: past that window it's treated as stale
    enough to overwrite regardless of source, same as if nothing were there at all. That freshness
    check reads wowaudit's `report_uploaded_at`, which despite the name is NOT when it was posted
    to wowaudit -- confirmed live (2026-08-18) it's the underlying Raidbots/QE Live report's own
    creation/job-submission timestamp, carried through from the report data itself. Still the
    right signal for this check in practice: a manually-uploaded report is almost always freshly
    simmed right before being uploaded, so "how recently was this actually simmed" and "how
    recently was this actually uploaded" track each other closely for real officer/raider
    behavior, and arguably the former is the more honest freshness signal of the two anyway (an
    old report someone re-uploads today shouldn't count as "fresh" just because the upload itself
    is recent).

    Split into two nullable columns rather than a single `report_id`, and matched against
    *either*, specifically because of what's confirmed live (2026-08-18) about wowaudit's own
    `report_id` field: it's shared across every difficulty/instance row for a given character+spec
    (whichever report was uploaded most recently, Mythic or Heroic, is reflected identically
    everywhere), even though the underlying per-difficulty item/percentage data it actually
    computes from IS kept genuinely separate. A single "last pushed" value would make the match
    check depend on this app always uploading Heroic and Mythic in the exact same order every
    single run (see `_raider_wowaudit_reports`'s Heroic-then-Mythic order, kept for wowaudit's own
    *display* purposes, not for this comparison) -- fragile, and wrong the moment only one of the
    two gets (re-)uploaded in a given run. Remembering both removes that dependency: either one
    still being live is equally "safe," regardless of which was pushed last.
    """

    __tablename__ = "wowaudit_wishlist_uploads"

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(
        ForeignKey("raiders.id", ondelete="CASCADE"), unique=True
    )
    heroic_report_id: Mapped[str | None] = mapped_column(String(30), nullable=True)
    mythic_report_id: Mapped[str | None] = mapped_column(String(30), nullable=True)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    raider: Mapped["Raider"] = relationship()

    def __repr__(self) -> str:
        return (
            f"<WowauditWishlistUpload raider={self.raider_id} "
            f"heroic={self.heroic_report_id} mythic={self.mythic_report_id}>"
        )


class WowauditUploadRun(Base):
    """One row, overwritten on each invocation of the wowaudit wishlist upload
    (`web/routers/admin.py:run_wowaudit_wishlist_upload`, shared by the manual "Upload to
    wowaudit" button and the post-sim-run automatic push from
    `bot/cogs/sync_droptimizer_sims.py`/`sync_qe_upgrade_finder.py`).

    Unlike `DroptimizerSimRun`/`QeUpgradeFinderRun` this is a plain synchronous request (a
    handful of small HTTP POSTs, no headless browser, no subprocess), so the whole run's detail
    is written in one commit at the end rather than updated in place as it progresses -- no
    `status`/`current_raider_name` columns are needed for that reason.

    `results` is a JSON list of `{raider, config, status, error, report_id}`, one entry per
    raider considered: `config`/`report_id` are `None` for a raider skipped before any upload was
    attempted (`status="skipped"`, `error` explaining why: no `wowaudit_id` linked, or no raid
    report on file), otherwise one entry per (Heroic/Mythic) `config` actually pushed or
    preserved. This is the source of the detailed per-raider log /admin/'s wowaudit Upload tab
    shows: `run_wowaudit_wishlist_upload`'s own return value only ever gave aggregate counts
    before this model existed, with no way to tell which raider/config a "failed" or "preserved"
    outcome belonged to after the fact.

    `trigger` is `"manual"` (the admin button) or `"scheduled"` (the automatic post-sim push),
    shown on the log tab so an officer can tell "someone clicked the button" apart from "this
    happened automatically after last night's sim run."
    """

    __tablename__ = "wowaudit_upload_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    trigger: Mapped[str] = mapped_column(String(20))
    uploaded: Mapped[int] = mapped_column(Integer, default=0)
    preserved: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    results: Mapped[list] = mapped_column(JSON, default=list)

    def __repr__(self) -> str:
        return (
            f"<WowauditUploadRun {self.trigger} uploaded={self.uploaded} "
            f"failed={self.failed}>"
        )


class RaiderKill(Base):
    """Records that a raider has killed a boss on mythic. One row = they've done it."""

    __tablename__ = "raider_kills"
    __table_args__ = (UniqueConstraint("raider_id", "boss_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id"))
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id"))

    raider: Mapped["Raider"] = relationship(back_populates="boss_kills")
    boss: Mapped["Boss"] = relationship(back_populates="raider_kills")


class AbilityDisplayName(Base):
    """Officer-given human-readable name for a spell, overriding its raw WCL ability name, for
    one specific boss (an ability's own kill-causing spell is boss-specific, so this is managed
    from the boss edit page in /settings/, the same as `BossFlaggedAbility`).

    Consulted every place an ability tied to this boss is named: every tab of a single pull's
    view in /logs/<report_id>/fights/<pull> (Summary/Details/Player/Avoidable/Mechanics, all via
    that page's `ability_link` macro), the report-level summary's Avoidable damage section (see
    `web/routers/logs.py:_aggregate_boss_summary`), and the boss edit page's Avoidable Abilities/
    Heal Absorb Debuffs sections (both their flagged-pill labels and search results, see
    `web/routers/settings.py:_apply_display_names`) -- so a renamed ability reads consistently
    everywhere its id is matched. The one exception is `/logs/bosses/<slug>/<difficulty>` (boss
    consistency): its ability chips come from `TrackedAbility`, a different model/id-space
    entirely (player-cast cooldowns/potions), so a lookup there is currently a no-op even though
    it's wired in for when a future "boss casts" group is added to that page. Not limited to
    damage-causing/killing
    abilities: a debuff with no DamageTaken event of its own (e.g. one only ever flaggable as
    `BossFlaggedAbility.heal_absorb`) can be named too, since the search backing this section
    unions in `debuff_ability_names` (see `web/routers/settings.py:_search_boss_ability_names`'s
    `include_debuffs`). `ability_id` (the WoW spellID) and `icon` are resolved from the boss's
    own ingested `damage_ability_names` cache at creation time, falling back to
    `debuff_ability_names` for a debuff-only ability (see `create_ability_display_name`), the
    same search-as-you-type pattern used by `BossFlaggedAbility`.
    """

    __tablename__ = "ability_display_names"
    __table_args__ = (UniqueConstraint("boss_id", "ability_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id"))
    ability_id: Mapped[int] = mapped_column(Integer)
    display_name: Mapped[str] = mapped_column(String(100))
    icon: Mapped[str | None] = mapped_column(String(200), nullable=True)

    boss: Mapped["Boss"] = relationship(back_populates="ability_display_names")

    def __repr__(self) -> str:
        return f"<AbilityDisplayName {self.ability_id} -> {self.display_name}>"


class DroptimizerSim(Base):
    """One ingested Raidbots Droptimizer report (https://www.raidbots.com), officer-pasted via
    /raid/'s BIS tab, tied to a specific raider (raider_id set). Answers two loot-council
    questions: which item is the biggest simmed upgrade per slot (best-in-slot), and whether a
    specific drop is actually worth taking over what a raider already has.

    `source` is `"raid"`, `"mythicplus"`, or `"crafted"` (Raidbots' "Epic Profession Items" category, confirmed via a
    real report: `difficulty` starts with `"profession"` rather than `"raid-"`/`"dungeon-"`, and
    its `instanceLibrary` "encounters" are actual profession names like Blacksmithing/Tailoring).

    `track` distinguishes multiple loot tracks *within* the same source: confirmed real:
    raid's `difficulty` is `"raid-mythic"` or `"raid-heroic"`; Mythic+'s is `"dungeon-mythic10"`
    (a keystone-completion report) vs `"dungeon-mythic-weekly10"` (the Great Vault +10 track our
    own automation submits); crafted's is `"professionMidnightEpic-331"`. Stored
    verbatim as Raidbots' own `difficulty` string rather than a derived display label --
    `simbot.publicTitle` was tried first and rejected, since its last segment is sometimes a
    boss-kill-progress suffix (e.g. "Myth 6/6") that changes week to week rather than
    identifying the track, which would make re-running the same track accumulate as a "new"
    track instead of cleanly replacing the old one. A raider/spec can have one active sim per
    (source, track, dungeon) at once (see the replace-on-ingest logic in web/routers/raid.py) --
    without `track`, ingesting a second track of the same source would silently replace the
    first instead of both contributing to the same merged best-in-slot list.

    `dungeon` is only ever set for `source="mythicplus"`: Raidbots' Mythic+ `difficulty`
    string alone (`dungeon-mythic10`/`dungeon-mythic-weekly10`) doesn't distinguish which
    dungeon was simmed, since we sim each of the 8 current-season dungeons individually rather
    than in one combined report (their "All Dungeons" option requires Raidbots Premium, which we
    don't have). Confirmed real: `rawFormData.droptimizer.encounter` holds a Blizzard journal
    encounter id resolving to a real dungeon name via the report's own `instanceLibrary` (the
    same library `results`' source labels already resolve against), and is `-1` for a raid/
    crafted sim or a hypothetical combined "All Dungeons" M+ report: so `dungeon` is `None` in
    both of those cases and a real dungeon name only for one of our individual per-dungeon sims.
    Included in the replace-on-ingest identity match so 8 dungeons' worth of sims per track
    coexist instead of clobbering down to one row per track.

    `raid_instance_id` is the `source="raid"` equivalent of `dungeon`: only meaningful for raid
    sims. Confirmed real (Season 1): a raid newly released mid-season doesn't automatically fold
    into Raidbots' combined "Season N Raids" source tile, so it needs its own separate top-level
    source tile and its own DroptimizerJob until Raidbots merges it in (Season 2's two raids are
    both already folded into the combined tile, so no job currently sets this), but `track` alone
    (`difficulty="raid-mythic"`) would be identical between that separate tile and the combined
    one: without a further distinguishing field, ingesting one would silently replace the other
    instead of both contributing to the same merged best-in-slot list. `rawFormData.droptimizer
    .instance` supplies that: a negative sentinel (confirmed real: `-91` for Season 1, `-102` for
    Season 2, so this changes season to season and is never hardcoded anywhere) for the combined
    "Season N Raids" tile, or a real positive Blizzard instance id for a raid simmed via its own
    separate tile.
    `None` for non-raid sources. Included in the replace-on-ingest identity match, same as
    `dungeon`.

    Deliberately has no tier/raid-instance FK: a single Droptimizer report already spans every
    raid instance released so far in the current season at once (confirmed: a real raid report's
    own `instanceLibrary` listed multiple separate raid instances together), so there's no single
    `Tier` row one sim could correctly be scoped to.

    `results` is fully resolved at ingest time (name/icon/item_level/source_label), not a raw
    copy of Raidbots' payload: every Droptimizer report embeds its own item and source data
    (`simbot.meta.itemLibrary`/`instanceLibrary`) that resolves an item id straight to a real
    boss/dungeon name (e.g. "The Voidspire / Lightblinded Vanguard"), confirmed working even for
    Raidbots' combined "all dungeons at once" Mythic+ mode, which the profileset result's own
    `.name` string alone cannot (its leading fields are unreliable and inconsistent between raid
    and M+ formats). See bot/raidbots_client.py:parse_droptimizer_report.

    `results` also includes one synthetic `is_current=True` entry per equipped slot (from
    `sim.players[0].gear`, not the profileset candidates: Raidbots never tests "keep this slot
    as-is" as a swap candidate, confirmed real by cross-referencing a raider's actual equipped
    item ids against their own report's results and finding zero matches), at `dps=baseline_dps`,
    mirroring Raidbots' own report page showing a "Current Gear" row inline in every slot's ranked
    list. Without this, the currently-equipped item could never legitimately rank as the top pick
    even when it genuinely is best (e.g. a tier piece whose 4-set bonus outweighs every non-tier
    alternative by several percent, confirmed real). When an identity has more than one active sim
    (raid + M+ + crafted), only the most-recently-simmed sim's `is_current` entries are used when
    merging (see web/routers/raid.py:_rank_candidates): each sim's `is_current` dps is anchored
    to that sim's own baseline_dps, which drifts by a few hundred dps between independent report
    runs even for identical gear, so blending them would let a stale sim's entry outrank a genuine
    upgrade purely from that drift.

    """

    __tablename__ = "droptimizer_sims"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[str] = mapped_column(String(30), unique=True)
    source: Mapped[str] = mapped_column(String(12))
    track: Mapped[str] = mapped_column(String(50))
    dungeon: Mapped[str | None] = mapped_column(String(50), nullable=True)
    raid_instance_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wow_class: Mapped[str] = mapped_column(String(30))
    spec: Mapped[str] = mapped_column(String(30))
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id", ondelete="CASCADE"))
    character_name: Mapped[str] = mapped_column(String(50))
    baseline_dps: Mapped[float] = mapped_column(Float)
    simmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # [{item_id, name, icon, item_level, slot, dps, source_label, two_handed, tier, is_current}, ...]
    results: Mapped[list] = mapped_column(JSON)

    raider: Mapped["Raider"] = relationship()

    def __repr__(self) -> str:
        return f"<DroptimizerSim {self.character_name} ({self.source})>"


class DroptimizerSimRun(Base):
    """One row per invocation of the /admin/ "Run Raidbots sims" button (bot/raidbots_automation.py,
    scripts/run_raidbots_sims.py): updated in place as the run progresses (not one row per
    raider) so /admin/ can show live-ish status by reading the single most recent row.
    Experimental and self-contained by design: see the "Explicit strip-out list" in this
    feature's plan for every other file this touches.

    `status` is "running", "done", or "failed" (the run itself errored out, not an individual
    raider). `results` is a JSON list of `{raider, job, ok, error, benign}` appended to as each
    raider finishes, so a partial run's per-raider outcome is visible even before the run as a
    whole completes. `pending` is a JSON list of raider names currently submitted to Raidbots and
    awaiting a finished report (see scripts/run_raidbots_sims.py's batched-submit-then-poll
    design): without it, `completed`/`failed` alone stay at 0 for a long stretch right after a
    batch is submitted, even though most of the batch is already running on Raidbots, which read
    as the run being stuck rather than progressing.

    `skipped` counts jobs where Raidbots genuinely had nothing to sim (a source/dungeon selection
    with no upgrade candidates: the raider already has the best possible item in every relevant
    slot from that source, `bot/raidbots_automation.py:NoDroptimizerCandidatesError`), or where
    the raider's own data isn't ready to sim (`NonDpsSpecError`/`MissingSimSpecError`/
    `MissingTalentPresetError`), or where their gear hasn't changed since this job last simmed
    successfully (`GearUnchangedError`, see DroptimizerJobGearSnapshot): a
    separate bucket from `failed` since it's an expected outcome, not something wrong with the
    automation. The matching `results` entry has `ok=False` (nothing was ingested) but
    `benign=True`, so `/admin/`'s "Failure details"/retry-failed flow can tell the two apart:
    retrying a benign skip would just reproduce the same no-op every time.

    `gear_refresh` is a JSON list of `{raider, ok, error}`, one entry per raider (not per job,
    unlike `results`) recording whether `scripts/run_raidbots_sims.py:_refresh_raider_gear`'s
    live Blizzard armory re-fetch succeeded right before that raider's job batch was submitted --
    shown on `/admin/` alongside each raider's job outcomes so a stale-gear fallback (a failed
    live refresh silently falls back to last-synced data rather than aborting the batch) is
    visible instead of silent.
    """

    __tablename__ = "droptimizer_sim_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(10))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    current_raider_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    completed: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    results: Mapped[list] = mapped_column(JSON, default=list)
    pending: Mapped[list] = mapped_column(JSON, default=list)
    gear_refresh: Mapped[list] = mapped_column(JSON, default=list)

    def __repr__(self) -> str:
        return f"<DroptimizerSimRun {self.status} {self.completed}/{self.total}>"


class RaiderCurrentGear(Base):
    """One row per (raider, slot), overwritten every 2 hours by the Blizzard armory gear sync
    (see bot/cogs/sync_kills.py:sync_gear, sync_raider_gear_and_profile): a live snapshot of
    what's actually equipped right now, not a history. `name` is captured directly from
    Blizzard's equipment API response
    (confirmed present on every equipped-item entry, no second per-item lookup needed); no icon
    is stored since Blizzard's equipment endpoint only gives a media *link*, not the icon
    filename itself, and this repo's icon+Wowhead-link UI convention already falls back to plain
    text when no icon is available.

    Used on /raid/'s BIS tab to show what a raider actually has equipped in a slot next to their
    Droptimizer BIS picks, and to flag whether their current item already matches one of them.

    `tier` (from Blizzard's equipment response having a `set` key at all, confirmed real) only
    drives the "tier" badge shown next to a current-gear item on the BIS tab (informational --
    Droptimizer only ever tests one slot swap at a time, so its per-slot dps numbers can't tell us
    whether a *set* of picks would keep the class's 4-set bonus; see the "Own sim"/"Spec
    reference" tier-piece counts on the BIS tab for that caveat). It does not affect the
    match/missing check itself: that's a pure dps-threshold comparison (see
    web/routers/raid.py:BIS_MATCH_THRESHOLD_PCT) against both this raider's own sim and the spec
    reference sim, which correctly resolves a tier slot on its own since a tier piece's 4-set-bonus
    value now shows up directly as that slot's `is_current` candidate outscoring every non-tier
    alternative (see DroptimizerSim's `is_current` entries above).

    `bonus_ids`/`gem_ids`/`enchant_id` add nothing to the BIS tab itself (which only ever needed
    item_id/name/item_level/tier), but let a SimC profile be generated straight from this table
    (shared/simc_profile.py:build_simc_text, via scripts/run_raidbots_sims.py) with no live
    Blizzard call at sim time: a real SimC profile line needs the specific bonus-id variant and
    any socketed gems/enchant to sim accurately, not just which base item is equipped.

    `venomforged` (whether the item has had the Venomforged upgrade, see
    bot/blizzard.py:fetch_character_equipment_full for how it's detected) drives the "Venomforged
    x/5" count under each raider's name on /checks/'s Vault tab. Only meaningful on the 5
    upgradeable slots (web/routers/checks.py:VENOMFORGED_SLOTS); false everywhere else.

    `socket_count` is how many gem sockets the item has, filled or empty (unlike `gem_ids`, which
    only lists filled ones), and drives the "Sockets x/7" count on the same tab
    (web/routers/checks.py:SOCKET_TARGETS). Nullable so rows synced before the column existed
    read as unknown rather than as zero sockets until the next gear sync rewrites them.
    """

    __tablename__ = "raider_current_gear"
    __table_args__ = (UniqueConstraint("raider_id", "slot"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id", ondelete="CASCADE"))
    slot: Mapped[str] = mapped_column(String(20))
    item_id: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    item_level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tier: Mapped[bool] = mapped_column(Boolean, default=False)
    bonus_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    gem_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    enchant_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    venomforged: Mapped[bool] = mapped_column(Boolean, default=False)
    socket_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    raider: Mapped["Raider"] = relationship()

    def __repr__(self) -> str:
        return f"<RaiderCurrentGear raider={self.raider_id} ({self.slot}) {self.name}>"


class RaiderGearSnapshot(Base):
    """One row per (raider, date), recording that day's equipped item level: upserted on every
    2-hourly gear sync by bot/cogs/sync_kills.py:sync_raider_gear_and_profile (piggybacking on
    the same Blizzard equipment call already made there for RaiderCurrentGear) rather than
    overwritten like
    RaiderCurrentGear, so a trend graph of gearing progress week over week (or day over day) can
    be built without a separate history table per slot. `equipped_item_level` is computed here
    (not taken from Blizzard's profile-summary `equipped_item_level` field, which is always a
    whole number matching the in-game character sheet) as a plain average of each equipped item's
    own `item_level` across the 16 real gear slots (`bot/cogs/sync_kills.py:_SLOT_SLUGS`). A
    two-handed weapon leaves `off_hand` absent from Blizzard's equipment payload entirely:
    confirmed against a real character sheet's own average that Blizzard counts the main-hand
    item level a second time for that empty slot rather than averaging over 15 slots, so
    `sync_raider_gear_and_profile` mirrors that before dividing. Upserted by date (`raider_id`,
    `date` unique together), so a later sync or a manual "Refresh Gear" click (`/raid/`'s
    roster route, same function) on a day already snapshotted just updates that day's row to the
    latest read rather than creating a duplicate.
    `season_id` is stamped at snapshot time from `shared/season_resolution.py:current_season()`,
    an FK to Season: lets `/checks/`'s Gear tab scope its season picker the same way Kills/Vault
    already do. Feeds the Gear tab's week-over-week average-item-level table and drilldown chart,
    bucketed into the same Wed-6am-London weeks as the Great Vault
    (`shared/vault.py:current_week_start`) for one consistent notion of "week" across the app.
    """

    __tablename__ = "raider_gear_snapshots"
    __table_args__ = (UniqueConstraint("raider_id", "date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    equipped_item_level: Mapped[float] = mapped_column(Float)
    season_id: Mapped[int | None] = mapped_column(
        ForeignKey("seasons.id"), nullable=True
    )

    raider: Mapped["Raider"] = relationship()
    season: Mapped["Season | None"] = relationship()

    def __repr__(self) -> str:
        return f"<RaiderGearSnapshot raider={self.raider_id} {self.date} ilvl={self.equipped_item_level}>"


class DroptimizerJobGearSnapshot(Base):
    """One row per (raider, bot/raidbots_automation.py:DroptimizerJob.key), recording the exact
    gear signature (item_id/bonus_ids/gem_ids/enchant_id per slot, from RaiderCurrentGear) that
    was actually submitted the last time this job successfully produced an ingested
    DroptimizerSim. scripts/run_raidbots_sims.py checks this before opening a browser page for a
    (raider, job) pair: if the raider's current gear still matches this signature exactly, the
    existing sim already reflects their gear and resubmitting would just reproduce the same
    result, so the job is skipped (GearUnchangedError, a benign skip) with no page load or
    submission stagger spent on it.

    Written only after a successful ingest (see scripts/run_raidbots_sims.py:_resolve_ready), not
    at submission time. A submission that times out or fails leaves the previous snapshot in
    place rather than recording gear that was never actually confirmed simmed. Compared at
    item_id/bonus_id/gem_id/enchant_id granularity rather than the coarser item_id-only check
    /raid/'s BIS tab uses for its "changed since sim" badge (web/routers/raid.py:
    gear_changed_since_sim), since a re-gem/re-enchant with no item swap can still move dps enough
    to be worth a fresh sim here.
    """

    __tablename__ = "droptimizer_job_gear_snapshots"
    __table_args__ = (UniqueConstraint("raider_id", "job_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id", ondelete="CASCADE"))
    job_key: Mapped[str] = mapped_column(String(50))
    # [{slot, item_id, bonus_ids, gem_ids, enchant_id}, ...], sorted by slot.
    gear_signature: Mapped[list] = mapped_column(JSON)
    simmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    raider: Mapped["Raider"] = relationship()

    def __repr__(self) -> str:
        return (
            f"<DroptimizerJobGearSnapshot raider={self.raider_id} job={self.job_key}>"
        )


class DroptimizerConsumableOption(Base):
    """One selectable flask/food/potion value, officer-added via /settings/'s Loot tab before
    it can be picked on a DroptimizerConsumablePreset: `slug` is the exact SimC option value
    (e.g. "flask_of_tempered_swiftness_3"), sourced by picking the value from Raidbots' own
    Food/Flask/Potion dropdown once and copying the slug it writes into the Custom APL box;
    `label` is the friendly display name shown in the preset dropdown/list. A flat pool shared
    across all classes/specs (not per-class), since the same tier flask/food/potion items apply
    regardless of which spec picks them.
    """

    __tablename__ = "droptimizer_consumable_options"
    __table_args__ = (UniqueConstraint("kind", "slug"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))  # "flask" | "food" | "potion"
    label: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(100))

    def __repr__(self) -> str:
        return f"<DroptimizerConsumableOption {self.kind} {self.label}>"


class DroptimizerConsumablePreset(Base):
    """Officer-configured flask/food/potion override for one (wow_class, spec), applied by
    bot/raidbots_automation.py's automated Droptimizer runs via Raidbots' "Custom APL and SimC
    Options" box instead of leaving Raidbots on its own "SimC Default": confirmed real that
    default reads from the class's SimC APL module rather than the character's own gear, and is
    often the wrong flask for a given spec. `spec` is free text (e.g. "Frost"), matched at
    runtime against Raidbots' own spec-chip label combined with class (f"{spec} {wow_class}",
    e.g. "Frost Death Knight"): same free-string convention as DroptimizerSim.spec, since no
    canonical spec enum exists anywhere in this codebase. One preset per (wow_class, spec); no
    support yet for multiple presets per spec (e.g. different talent builds).

    `flask`/`food`/`potion` are FKs into DroptimizerConsumableOption (picked from a dropdown in
    /settings/ rather than typed freehand, so a preset can only ever reference a value an officer
    has already vetted): deliberately no `ondelete`, so deleting an in-use option is rejected
    at the DB level (same convention as BossMapImage, which a BossPositionWindow can't delete out
    from under); web/routers/settings.py also checks this at the app layer first for a clean
    error message.
    """

    __tablename__ = "droptimizer_consumable_presets"
    __table_args__ = (UniqueConstraint("wow_class", "spec"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    wow_class: Mapped[str] = mapped_column(String(30))
    spec: Mapped[str] = mapped_column(String(30))
    flask_id: Mapped[int | None] = mapped_column(
        ForeignKey("droptimizer_consumable_options.id"), nullable=True
    )
    food_id: Mapped[int | None] = mapped_column(
        ForeignKey("droptimizer_consumable_options.id"), nullable=True
    )
    potion_id: Mapped[int | None] = mapped_column(
        ForeignKey("droptimizer_consumable_options.id"), nullable=True
    )

    flask: Mapped["DroptimizerConsumableOption | None"] = relationship(
        foreign_keys=[flask_id]
    )
    food: Mapped["DroptimizerConsumableOption | None"] = relationship(
        foreign_keys=[food_id]
    )
    potion: Mapped["DroptimizerConsumableOption | None"] = relationship(
        foreign_keys=[potion_id]
    )

    def __repr__(self) -> str:
        return f"<DroptimizerConsumablePreset {self.wow_class} {self.spec}>"


class SimcTalentPreset(Base):
    """Officer-configured SimC talent loadout string for one (wow_class, spec), applied by
    scripts/run_raidbots_sims.py when building a real raider's automated Droptimizer sim --
    pasted once via /settings/'s Loot tab (an in-game 'Copy Loadout' export, the same string
    the armory itself can't expose) and reused for every subsequent sim instead of officers
    pasting it in by hand each time. A raider whose (wow_class, sim_spec) has no preset is
    skipped rather than simmed with no talents (MissingTalentPresetError). One preset per
    (wow_class, spec); no support yet for multiple builds per spec (e.g. single-target vs AoE).
    """

    __tablename__ = "simc_talent_presets"
    __table_args__ = (UniqueConstraint("wow_class", "spec"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    wow_class: Mapped[str] = mapped_column(String(30))
    spec: Mapped[str] = mapped_column(String(30))
    talent_string: Mapped[str] = mapped_column(Text)

    def __repr__(self) -> str:
        return f"<SimcTalentPreset {self.wow_class} {self.spec}>"


class DroptimizerCraftedStatsPreset(Base):
    """Officer-configured override for one (wow_class, spec) of Raidbots' crafted-gear
    "Preferred Stats" dropdown (shown only on the Epic Profession Items source, i.e.
    bot.raidbots_automation.PROFESSION_JOB), applied by bot/raidbots_automation.py's automated
    Droptimizer runs: confirmed real that dropdown defaults to "Crit/Haste" regardless of spec,
    which isn't necessarily the right secondary-stat pair for every spec. `preferred_stats` is
    one of the exact react-select option labels Raidbots itself shows (see
    bot.raidbots_automation.PREFERRED_STATS_OPTIONS, e.g. "Crit/Mastery"): picked from a
    dropdown in /settings/'s Loot tab rather than typed freehand. `spec` is free text, same
    convention as DroptimizerConsumablePreset.spec. One preset per (wow_class, spec); a raider
    with no preset just leaves Raidbots on its own default rather than being skipped, since this
    is far less consequential than a missing talent preset.
    """

    __tablename__ = "droptimizer_crafted_stats_presets"
    __table_args__ = (UniqueConstraint("wow_class", "spec"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    wow_class: Mapped[str] = mapped_column(String(30))
    spec: Mapped[str] = mapped_column(String(30))
    preferred_stats: Mapped[str] = mapped_column(String(20))

    def __repr__(self) -> str:
        return f"<DroptimizerCraftedStatsPreset {self.wow_class} {self.spec}>"


class QeUpgradeFinderSim(Base):
    """One ingested questionablyepic.com/live ("QE Live") Upgrade Finder result, tied to a
     specific raider (raider_id, unique): the healer equivalent of DroptimizerSim, populated by
     bot/qe_automation.py + scripts/run_qe_upgrade_finder.py rather than an officer paste.

     Unlike DroptimizerSim, this is a single overwritten row per raider rather than one row per
     (source, track, dungeon): QE Live only ever reflects one "current" spec/gear state for a
     character at a time, so a new ingest replaces the previous one -- except for raid items,
     which do have a track dimension now that QE Live's own Raid Difficulty picker is confirmed
     single-select (Mythic and Heroic are two separate submissions, see
     bot/qe_automation.py:_select_raid_difficulty): `web/routers/raid.py:_upsert_qe_sim` stamps a
     `difficulty` ("mythic"/"heroic") key onto each raid-sourced entry in `results` and merges
     rather than replaces those specifically, so a Mythic run's raid items and a Heroic run's
     don't clobber each other the way a plain overwrite would. Non-raid items (Mythic+/crafted/
     delves) have no `difficulty` key and are still simply replaced by whichever run ingests
     last. `spec` is a healer spec free-text string (e.g. "Mistweaver Monk"), same convention as
     DroptimizerSim.spec: see bot.qe_automation.HEALER_SPEC_TILES for the fixed set of 7 healer
     specs this is ever populated with.

     `uf_settings` is QE's own `ufSettings` block verbatim (raid difficulties, dungeon/crafted
     item level, crafted secondary stats): kept for context on what a given result was computed
     against, not currently surfaced anywhere. Sourced best-effort from the `addUpgradeReport.php`
     POST body QE's own UI fires on "Go!" (captured via a Playwright request listener); `results`
     below does not depend on this payload arriving.

     `results` is
     `[{item_id, name, icon, item_level, perc_diff, hps_diff, slot, source, tier}, ...]`, plus a
     `difficulty` key on raid-sourced entries only (see _upsert_qe_sim above), scraped directly
     from QE Live's own rendered "Upgrades By Slot" tab
     (bot/qe_automation.py:scrape_upgrades_by_slot) rather than the addUpgradeReport.php POST body
    : confirmed live that tab's DOM has everything needed except `tier` with zero further
     Blizzard API calls (a real Wowhead item link, a real Blizzard icon path, plain-text item
     level/percent-upgrade), unlike the POST body (item id only, no slot, no boss/dungeon
     attribution). `slot` is one of this repo's own slot slugs (bot/qe_automation.py:_QE_SLOT_SLUGS
     maps QE's 14 UI slot labels to them): `finger`/`trinket` are QE's own single generic
     buckets, not the finger1/finger2/trinket1/trinket2 pairing DroptimizerSim uses, since QE
     doesn't distinguish which physical slot a ring/trinket sits in (web/routers/raid.py's
     `_HEALER_QE_SLOT` re-splits them into separate finger1/finger2 cards at display time, sharing
     this same underlying candidate list). `source` is QE's own "Source: <boss/dungeon/profession
     name>" text per candidate (blank for some crafted/catalyst items): a bare name with no
     raid-tier prefix, unlike DroptimizerSim's `source_label`, so matching it to a `Tier`/`Boss`
     means looking up by boss name directly rather than parsing an "Instance / Boss" string.
     `perc_diff` is the `%` value shown in QE's own UI and the metric ranking/BIS logic actually
     uses; QE Live's Upgrade Finder only ever reports genuine upgrades, so a non-upgrade
     candidate is always exactly `0.0`, never negative: confirmed live scraping the full (not
     just genuine-upgrade) candidate list per slot, not just the "N Upgrades" subset, so a slot
     with a real upgrade still shows every candidate around it for context. `hps_diff` is a 2nd,
     separately-scraped pass over the same candidate list with Optional Settings' "Upgrade
     Finder" dropdown switched to "Show HPS" (bot/qe_automation.py:
     UPGRADE_FINDER_DISPLAY_MODES/configure_upgrade_finder), merged onto each `perc_diff` entry
     by `item_id` (confirmed live the two passes always return the same candidate set): display
     only, giving healers the same "absolute value gained" number DPS raiders already get from
     DroptimizerSim's `dps_gain` -- not used for ranking/BIS, `perc_diff` remains the sole metric
     for that. `tier` (unlike every other field, not available from QE's own DOM at all) is
     resolved separately via bot/blizzard.py:fetch_item_tier, restricted to the 5 armor slots the
     class tier set can actually drop in (scripts/run_qe_upgrade_finder.py:_TIER_ELIGIBLE_SLOTS)
     to avoid a wasted API call per candidate for slots that can never be tier.

     `mythic_report_id`/`heroic_report_id` are QE Live's own opaque report-id slugs (the
     `/upgradereport/<id>` a "Go!" submission lands on, confirmed live: see
     bot/qe_automation.py:submit_and_capture_result/QE_REPORT_ID_RE), one per raid difficulty
     since each of the two per-raider submissions produces its own separate report -- the QE
     equivalent of DroptimizerSim.report_id, needed by /admin/'s "Upload to wowaudit" wishlist
     button (POST /v1/wishlists, which wowaudit confirmed accepts a QE Live report id the same way
     as a Raidbots one). Nullable: best-effort capture (a report-id capture hiccup must never block
     ingestion of the DOM-scraped `results`, which don't depend on it), and absent entirely for
     rows ingested before this column existed. `_upsert_qe_sim` only overwrites whichever
     difficulty's id was actually captured this run, leaving the other (and a None from a failed
     capture) untouched, same carry-forward idiom as `results` itself.
    """

    __tablename__ = "qe_upgrade_finder_sims"

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(
        ForeignKey("raiders.id", ondelete="CASCADE"), unique=True
    )
    character_name: Mapped[str] = mapped_column(String(50))
    wow_class: Mapped[str] = mapped_column(String(30))
    spec: Mapped[str] = mapped_column(String(30))
    simmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    uf_settings: Mapped[dict] = mapped_column(JSON)
    # [{item_id, name, icon, item_level, perc_diff, slot, source, tier}, ...]
    results: Mapped[list] = mapped_column(JSON)
    mythic_report_id: Mapped[str | None] = mapped_column(String(30), nullable=True)
    heroic_report_id: Mapped[str | None] = mapped_column(String(30), nullable=True)

    raider: Mapped["Raider"] = relationship()

    def __repr__(self) -> str:
        return f"<QeUpgradeFinderSim {self.character_name} ({self.spec})>"


class QeUpgradeFinderRun(Base):
    """One row per invocation of the healer Upgrade Finder automation (bot/qe_automation.py,
    scripts/run_qe_upgrade_finder.py): mirrors DroptimizerSimRun field-for-field, updated in
    place as the run progresses rather than one row per raider.

    Unlike DroptimizerSimRun, `pending` is normally empty/unused: QE's "GO!" result is captured
    synchronously via a Playwright request listener (bot/qe_automation.py:
    submit_and_capture_result), not a queued multi-minute sim polled later, so there's no
    submitted-but-not-yet-finished window worth tracking. Kept as a field anyway for structural
    parity with DroptimizerSimRun and in case a future change needs it.

    `gear_refresh` mirrors DroptimizerSimRun.gear_refresh: a JSON list of `{raider, ok, error}`,
    one entry per raider, recording whether `scripts/run_qe_upgrade_finder.py:
    _refresh_raider_gear`'s live Blizzard armory re-fetch succeeded right before that raider's
    run was submitted.
    """

    __tablename__ = "qe_upgrade_finder_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(10))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    current_raider_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    completed: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    results: Mapped[list] = mapped_column(JSON, default=list)
    pending: Mapped[list] = mapped_column(JSON, default=list)
    gear_refresh: Mapped[list] = mapped_column(JSON, default=list)

    def __repr__(self) -> str:
        return f"<QeUpgradeFinderRun {self.status} {self.completed}/{self.total}>"


class QeGearSnapshot(Base):
    """One row per raider (unique), recording the exact gear signature last successfully
    submitted to QE Live: the QE equivalent of DroptimizerJobGearSnapshot, simpler since QE has
    only one "job" per raider (not a job-key matrix like Raidbots' ~20 jobs): a raider whose
    current gear still matches this signature is skipped (QeGearUnchangedError, benign) before a
    browser page is ever opened. Written only after a successful ingest, same rationale as
    DroptimizerJobGearSnapshot.
    """

    __tablename__ = "qe_gear_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(
        ForeignKey("raiders.id", ondelete="CASCADE"), unique=True
    )
    # [{slot, item_id, bonus_ids, gem_ids, enchant_id}, ...], sorted by slot.
    gear_signature: Mapped[list] = mapped_column(JSON)
    simmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    raider: Mapped["Raider"] = relationship()

    def __repr__(self) -> str:
        return f"<QeGearSnapshot raider={self.raider_id}>"


class WeeklyVault(Base):
    """One row per (raider, week), tracking Great Vault progress for the Raid, Mythic+, and (via
    the *_clears columns below) a partial proxy for the World row. Of the 5 in-game activities
    that count toward World (Delves, Prey Hunts, Zone Events, Weekly Quests, Assignments), most
    now have real per-activity tracking: Delves via a lifetime clear-count stat delta-tracked
    forward-only (world_baseline/world_clears, which also carries Kindo'jan's Labyrinth: see
    bot/blizzard.py:delve_clears_from_statistics); Prey Hunts, the "Meta Quest"
    pick-one-of-several reward choice, Legends of the Haranir, Abundance Weekly, Fortify the
    Runestones and Purging the Vaults via fixed sets of known quest ids checked against
    quests/completed (see bot/cogs/sync_vault.py's `_PREY_QUEST_IDS`/`_META_QUEST_IDS`/
    `_HARANIR_*`/`_ABUNDANCE_QUEST_IDS`/`_FORTIFY_RUNESTONES_IDS`/`_PURGING_THE_VAULTS_IDS`,
    sourced from the community SavedInstances addon and Joe's own
    live in-game testing rather than Blizzard's API, since several real quest ids 404 against
    Blizzard's own quest-data endpoint). Special Assignments and Stormarion Assault are wired up
    the same way but confirmed untrackable right now (see special_assignment_clears/
    stormarion_clears below); Zone Events remains a confirmed dead end, since regular
    quests/quests-completed only exposes a single undifferentiated lifetime counter with no
    per-activity breakdown. Joe's memory notes on this investigation have the full history.
    Upserted by bot/cogs/sync_vault.py's scheduled sync rather than appended, so the same week's
    row just gets overwritten as the week progresses.

    Blizzard has no dedicated vault endpoint (a long-standing open feature request), so both rows
    are derived from raw activity data. The Raid row is fully reconstructable for any past week
    from `encounters/raids`' `last_kill_timestamp` per boss (a boss can only earn loot/vault
    credit once per week thanks to the shared weekly lockout across difficulties, so filtering
    that timestamp into a week's window reproduces that week's kills exactly): stored here
    anyway, alongside M+, so the UI reads from one table. Confirmed real that Blizzard's
    `encounters/raids` response lists some raid instances twice (identical encounter/timestamp
    data under two different journal instance ids), so `_raid_kills_this_week` dedupes by boss
    name rather than assuming one entry per boss. The M+ row is forward-only: Blizzard's
    `mythic-keystone-profile.current_period.best_runs` only ever reflects whichever period is
    currently live, and `.../season/{id}` only has the season's single best run per dungeon, not
    per-week history: once a period rolls over at reset, that week's detail is unrecoverable
    unless it was captured before then, which is why this needs a periodic sync rather than being
    computed live like the Raid row could be. `mplus_runs` is also, separately, merged with
    raider.io's weekly runs at sync time (`bot/cogs/sync_vault.py:_merge_mplus_runs`): confirmed
    live (2026-08-21) that Blizzard's own endpoint is itself missing real completions, in a way
    raider.io's data (sourced primarily from its own in-game addon) can fill in, and vice versa.

    `raid_kills`/`mplus_runs` store raw per-item data (which boss/dungeon, at what
    difficulty/keystone level) rather than pre-bucketed slot counts, so the reward-tier -> display
    mapping (currently just the difficulty name / keystone level, no ilvl conversion) can be
    tuned later without needing to re-sync from Blizzard.

    Delves have no per-week API scoping at all (unlike M+'s `current_period`): Blizzard's
    achievements/statistics endpoint only ever returns a lifetime running total per delve, so
    `world_clears` has to be computed the same way an addon would track it locally: `sync_vault()`
    captures `world_baseline` (that delve's lifetime quantity) once, on the first sync after this
    week's reset creates a new row, then every sync afterwards (including that first one)
    recomputes `world_clears` as current lifetime quantity minus `world_baseline`'s, per delve.
    This means, like the M+ row, a week's Delve detail is unrecoverable if the baseline capture
    was missed (bot down across a reset): there's no way to ask Blizzard "how many of these were
    cleared since last Wednesday." Surfaced on `/checks/`'s Vault tab as its own World slot row
    (`shared/vault.py:WORLD_SLOT_THRESHOLDS`, confirmed 2 / 4 / 8 against Blizzard's own Great
    Vault documentation), summed across Delves + Prey Hunts + Weekly Quests (see
    `world_activity_count`).

    `prey_clears`/`weekly_quest_clears` take a different, simpler approach than Delves: no
    baseline/delta, just a fresh `quests/completed` check every sync intersected against a fixed
    set of known quest ids for that content (`bot/cogs/sync_vault.py:_PREY_QUEST_IDS`/
    `_META_QUEST_IDS`, sourced from the community SavedInstances addon's own tracking config
    rather than Blizzard's API, since several of the quest ids involved 404 against Blizzard's
    quest-data endpoint despite being real: see the same addon's `Modules/Progress.lua` for the
    canonical list if these ever need refreshing for a new season). This assumes a weekly-
    repeatable quest actually drops back out of `quests/completed` at the next reset: confirmed
    true on 2026-08-17 (Fazzmend/Fazzbloom's Meta Quest group, Prey, and Fortify Runestones all
    read back at 0 after the 2026-08-12 reset, having been fully completed on 2026-08-07), not
    just Joe's live-tested working theory anymore. The drop only happens once the character
    logs in after the reset (Blizzard refreshes profile data on login), so these columns stay
    empty until the profile's `last_login_timestamp` is past this week's reset: otherwise a
    raider who hasn't played yet shows last week's completions as done this week.

    `season_id` is stamped at sync time from `shared/season_resolution.py:current_season()`, an
    FK to Season -- same convention as SeasonSurvey.season_id/BoeItem.season_id. Needed so
    /checks/'s Vault History page can scope its season selector the same way Kills/Surveys/BoEs
    already do, and so a raid-boss/M+ dungeon pool that changes at a season boundary is
    attributed to the season it was actually earned in rather than whatever season happens to be
    current when the page is later viewed. `None` only if no `Season` rows existed yet at sync
    time.
    """

    __tablename__ = "weekly_vaults"
    __table_args__ = (UniqueConstraint("raider_id", "week_start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id", ondelete="CASCADE"))
    week_start: Mapped[date] = mapped_column(Date)
    season_id: Mapped[int | None] = mapped_column(
        ForeignKey("seasons.id"), nullable=True
    )
    # [{"boss": "...", "difficulty": "Heroic"}, ...]: current season's bosses only, one entry
    # per boss actually killed that week (lockout means at most one difficulty per boss).
    raid_kills: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"dungeon_name": "...", "keystone_level": 10}, ...]: that week's current_period.best_runs.
    mplus_runs: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"dungeon_name": "...", "difficulty": "HEROIC"}, ...]: this week's Heroic/Normal/Mythic-0
    # (non-keystone) dungeon clears, confirmed real that these also fill the Great Vault's
    # Mythic+ row alongside keystone runs, ranked below every keystone level
    # (Normal < Heroic < Mythic-0 < any Mythic+ level -- see shared/vault.py:ranked_mplus_row).
    # Reconstructed the same way raid_kills is, from encounters/dungeons' last_kill_timestamp
    # (bot/blizzard.py:fetch_character_dungeon_encounters), restricted to the current season's
    # Mythic+ rotation dungeons: bot/cogs/sync_vault.py:_CURRENT_SEASON_DUNGEON_NAMES, a hardcoded
    # set refreshed by hand each season (Blizzard has no season-scoped dungeon-pool endpoint),
    # same provenance/upkeep pattern as this class's quest-id constants.
    dungeon_clears: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"name": "...", "quantity": 22.0}, ...]: lifetime per-delve clear counts (Delves-only
    # proxy for World, see fetch_character_delve_clears), captured at the first sync after this
    # week's reset and never overwritten again that week. world_clears below is this same
    # per-delve list recomputed every sync as quantity minus this baseline, so world_baseline
    # only exists to make that delta possible: not shown in the UI itself.
    world_baseline: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"delve": "...", "count": 3}, ...]: this week's per-delve clears (current lifetime
    # quantity minus world_baseline's), one entry per delve actually cleared this week.
    world_clears: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"quest_id": 91120, "name": "Prey: Neydra the Starving (Normal)"}, ...]: every distinct
    # Prey Hunt target completed this week (multiple different targets can count in the same
    # week, unlike weekly_quest_clears below), matched against quests/completed by a fixed set of
    # known repeatable quest ids (bot/cogs/sync_vault.py:_PREY_QUEST_IDS). No baseline/delta
    # needed here, unlike Delves: relies on quests/completed itself dropping a weekly-repeatable
    # quest back out at the next reset (confirmed 2026-08-17, see
    # fetch_character_completed_quest_ids).
    prey_clears: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"quest_id": 93889, "name": "Midnight: Saltheril's Soiree"}, ...]: confirmed real that
    # completing any single Meta Quest flips every other flavor variant to completed too (they
    # share one underlying criterion in Blizzard's data), so this can list more than one entry
    # once satisfied: only whether it's non-empty is meaningful, not how many. Matched the same
    # way as prey_clears (bot/cogs/sync_vault.py:_META_QUEST_IDS), same confirmed weekly-reset
    # behavior.
    weekly_quest_clears: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [88993, 88995, ...]: which of Legends of the Haranir's 7 one-time intro quests
    # (bot/cogs/sync_vault.py:_HARANIR_ONE_TIME_IDS) were already completed as of the first sync
    # after this week's reset. Needed because those 7 are non-repeatable: once done, a quest id
    # never leaves quests/completed again, so a raw membership check would show every week as
    # "done" forever after the first completion. haranir_clears below only credits a one-time
    # quest that's newly present since this baseline, mirroring world_baseline's role for Delves
    # but as a plain id list rather than a quantity snapshot (not shown in the UI itself).
    haranir_baseline: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"quest_id": 92719, "name": "The Story of the Cauldron of Echoes"}, ...]: this week's
    # Legends of the Haranir activity: either a newly-completed one-time quest (see
    # haranir_baseline) or any of the 7 weekly-repeatable "Story of X" successors
    # (_HARANIR_REPEATABLE_IDS) currently completed. Only whether this is non-empty is
    # meaningful, not how many entries: same "presence, not count" caveat as
    # weekly_quest_clears, and the repeatable half rests on the same confirmed weekly-reset
    # behavior as prey_clears/weekly_quest_clears.
    haranir_clears: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"quest_id": 89507, "name": "Abundant Offerings"}]: "Abundance Weekly", a single already-
    # repeatable quest with no one-time/successor split, checked the plain way like prey_clears/
    # weekly_quest_clears (no baseline needed).
    abundance_clears: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"quest_id": 90575, "name": "Fortify the Runestones: Farstriders"}]: "Fortify the
    # Runestones", a pick-one-of-4-factions weekly Eversong Woods event. Confirmed live that
    # completing one doesn't flip the other 3 (unlike weekly_quest_clears' Meta Quest group), so
    # this is checked the plain way with no baseline needed, same as abundance_clears. Not
    # confirmed which (if any) of wowaudit's named World columns this corresponds to.
    fortify_clears: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"quest_id": 92139, "name": "Special Assignment: Shade and Claw"}, ...]: Special
    # Assignments, each of the 8 counting as its own activity (like prey_clears). Confirmed real
    # that all 8 quest ids 404 against Blizzard's own quest-data endpoint, and their own bug
    # reports say a 404ing quest is silently dropped from quests/completed too: so this always
    # resolves empty right now. Wired up anyway so tracking starts working automatically the
    # moment Blizzard fixes that bug, with no code changes needed then.
    special_assignment_clears: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"quest_id": 90962, "name": "Stormarion Assault"}]: same permanent-gap situation and
    # same "wired up for when Blizzard fixes it" reasoning as special_assignment_clears, but a
    # single activity (0 or 1, like abundance_clears/fortify_clears) rather than a per-item count.
    stormarion_clears: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"quest_id": 95520, "name": "Purging the Vaults"}]: Vaults of Atal'Utek's weekly, a single
    # activity (0 or 1) separate from weekly_quest_clears' Meta Quest group (see
    # bot/cogs/sync_vault.py:_PURGING_THE_VAULTS_IDS). Null on rows synced before it existed.
    purging_the_vaults_clears: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Lifetime "Hero/Myth Mistcrests earned" statistic as of this week's last sync (see
    # bot/blizzard.py:crest_totals_from_statistics for why this source and what it includes).
    # Not a per-week delta: this season's crests are new, so the lifetime counter is already the
    # season total, and the weekly cap is cumulative (grows by a fixed amount per season week,
    # unearned allowance carries over), so a raider is "capped" when this reaches that week's
    # cumulative cap plus whatever one-time uncapped sources they've hit. Null until a sync
    # gets the stat back from Blizzard; weeks synced before this column existed stay null.
    hero_crests_earned: Mapped[int | None] = mapped_column(Integer, nullable=True)
    myth_crests_earned: Mapped[int | None] = mapped_column(Integer, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set once bot/cogs/vault_reminders.py has sent this raider their Tuesday-8am-London gentle
    # nudge for this week (missing the 3-M+-slots-at-+10 requirement): naturally scoped per week
    # since it lives on this same (raider, week_start) row, so a fresh week's row starts False
    # with no explicit reset needed.
    mplus_reminder_sent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    season: Mapped["Season | None"] = relationship()

    def __repr__(self) -> str:
        return f"<WeeklyVault raider={self.raider_id} week={self.week_start}>"


class RequiredBuffGroup(Base):
    """An officer-configured requirement checked by /logs/'s Buffs tab: every player in that
    pull must have at least one buff from `ability_ids` at some point during it. Managed from
    /settings/: read fresh from the database on every tab load, so editing it never requires a
    bot restart.

    `boss_id` and `tier_id` are both nullable and mutually exclusive, giving three scopes: both
    null means the group applies to every pull regardless of boss (e.g. a world-buff/flask/food
    group, whose ability id is the same everywhere); `boss_id` set scopes it to only that boss's
    pulls (e.g. a Vantus Rune, which WoW gives a distinct spell id per raid tier/boss rather than
    one shared id, so checking it against an unrelated boss's pull would always report it as
    wrongly missing); `tier_id` set scopes it to every boss in that raid (e.g. a raid-wide buff
    that only one of a tier's raids grants, not the other). `bot/wcl_buffs.py:missing_buffs_for_fight`
    filters rows to `boss_id`/`tier_id` both None, or matching the pull's own boss/tier (resolved
    from `Fight.boss_name` the same case-insensitive way `_fight_view_context` does) before
    checking them.

    Adding/editing/deleting a group triggers the same background reanalyze as a TrackedAbility
    change (`POST /settings/buff-groups*`), which recomputes `Fight.buff_check` for already-
    ingested pulls at no WCL cost, since `FightRawEvents.buff_tables` is stored unfiltered.
    """

    __tablename__ = "required_buff_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(50))
    ability_ids: Mapped[list] = mapped_column(JSON)
    boss_id: Mapped[int | None] = mapped_column(ForeignKey("bosses.id"), nullable=True)
    tier_id: Mapped[int | None] = mapped_column(ForeignKey("tiers.id"), nullable=True)

    boss: Mapped["Boss | None"] = relationship()
    tier: Mapped["Tier | None"] = relationship()

    def __repr__(self) -> str:
        return f"<RequiredBuffGroup {self.label}>"


class RequiredEnchant(Base):
    """An officer-configured requirement checked by /logs/'s Buffs tab: every player's equipped
    item in `slot` this pull should carry a `permanentEnchant` from `rank2_enchant_ids` (the
    current best-available enchant(s) for that slot -- a slot can have more than one acceptable
    enchant, e.g. a choice of stat options, so this is a list not a single id). `rank1_enchant_ids`
    is the older/weaker tier of the same enchant choices: still a real enchant, so distinct from
    having none at all, but flagged as worth upgrading (see bot/wcl_enchants.py:EnchantStatus).
    Any `permanentEnchant` matching neither list -- including no enchant at all -- reports as
    missing.

    Managed from /settings/: read fresh from the database on every tab load, same as
    RequiredBuffGroup, but computed live from `FightRawEvents.player_details` every request
    rather than cached on `Fight.buff_check` -- unlike buff-aura uptime, `permanentEnchant` is
    already present on the per-pull gear data captured at ingestion for every pull, so there's no
    per-pull WCL cost to defer or cache against.

    Not boss-scoped like RequiredBuffGroup: an enchant requirement doesn't vary by boss.

    `slot` is one of `bot/wcl_enchants.py:ENCHANT_SLOT_IDS`'s keys (head/shoulder/chest/feet/
    ring/weapon), not a raw WCL slot index -- "ring" and "weapon" each cover more than one actual
    gear slot (see that module for why). Unique: since one row's id lists already cover every
    acceptable enchant choice for that slot (e.g. all 3 stat options), there's no case for more
    than one row per slot, so there's no separate `label` either -- /settings/ and the Buffs tab
    both just display `slot`'s own human-readable name.
    """

    __tablename__ = "required_enchants"
    __table_args__ = (UniqueConstraint("slot"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    slot: Mapped[str] = mapped_column(String(20))
    rank2_enchant_ids: Mapped[list] = mapped_column(JSON)
    rank1_enchant_ids: Mapped[list] = mapped_column(JSON)

    def __repr__(self) -> str:
        return f"<RequiredEnchant {self.slot}>"


class Quiz(Base):
    """An officer-built multiple-choice quiz run live in Discord from /quiz/ (super-admin only).

    Lifecycle is derived from timestamps rather than a status column: draft until `started_at`
    is set, running until `finished_at` is set. Which question is live is likewise derived from
    QuizQuestion.posted_at/closed_at (the last posted question, by sort_order), so there's no
    separate current-question pointer to keep in sync.

    `channel_id` is the Discord text channel every question and the final leaderboard are posted
    to, picked from a channel list when the quiz is created.
    """

    __tablename__ = "quizzes"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(100))
    channel_id: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    questions: Mapped[list["QuizQuestion"]] = relationship(
        back_populates="quiz",
        cascade="all, delete-orphan",
        order_by="QuizQuestion.sort_order, QuizQuestion.id",
    )

    def __repr__(self) -> str:
        return f"<Quiz {self.title}>"


class QuizQuestion(Base):
    """One question of a Quiz, either `kind` "choice" or "text" (shared/quiz.py's
    CHOICE/TEXT).

    A choice question has 2-10 `options` with `correct_index` into that list, and a correct
    answer scores `points` (officer-set per question, so multiple choice can be weighted against
    free text). A text question has no options/correct_index (`options` is `[]`,
    `correct_index` NULL, `points` unused): each answer is marked 0-5 by an officer after it
    closes (QuizAnswer.score).

    `message_id` is the Discord message the question was posted as (set alongside `posted_at`
    when the officer advances to it). Its buttons carry a `quiz:<question id>:<option index>`
    (choice) or `quiz:<question id>:text` (text, opens a modal) custom_id that bot/cogs/quiz.py
    routes back to this row; answers are only accepted while `posted_at` is set and
    `closed_at` isn't.
    """

    __tablename__ = "quiz_questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    quiz_id: Mapped[int] = mapped_column(ForeignKey("quizzes.id", ondelete="CASCADE"))
    sort_order: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(String(500))
    kind: Mapped[str] = mapped_column(String(10))
    options: Mapped[list] = mapped_column(JSON)
    correct_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    points: Mapped[int] = mapped_column(Integer)
    message_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    quiz: Mapped["Quiz"] = relationship(back_populates="questions")
    answers: Mapped[list["QuizAnswer"]] = relationship(
        back_populates="question", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<QuizQuestion {self.quiz_id}#{self.sort_order}>"


class QuizAnswer(Base):
    """One Discord user's answer to one QuizQuestion, keyed on (question, discord_id) so a
    re-click while the question is open overwrites rather than adds.

    Stored by Discord id rather than raider id so anyone in the channel can play, linked or not;
    the leaderboard shows a linked raider's character name and falls back to
    `discord_display_name` (captured at answer time) otherwise.

    A choice question's answer sets `choice_index`; a text question's sets `text_answer`, and
    `score` (0-5) stays NULL until an officer marks it, which /quiz/'s Finish requires first.
    """

    __tablename__ = "quiz_answers"
    __table_args__ = (UniqueConstraint("question_id", "discord_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey("quiz_questions.id", ondelete="CASCADE")
    )
    discord_id: Mapped[str] = mapped_column(String(20))
    discord_display_name: Mapped[str] = mapped_column(String(100))
    choice_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    text_answer: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    answered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    question: Mapped["QuizQuestion"] = relationship(back_populates="answers")

    def __repr__(self) -> str:
        return f"<QuizAnswer {self.discord_id} q{self.question_id}>"
