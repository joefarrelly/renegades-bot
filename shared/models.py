import math
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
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

    def __repr__(self) -> str:
        return f"<Boss {self.name}>"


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
    """One row per (raider, mount) pair — created on first interaction."""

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


class RaiderKill(Base):
    """Records that a raider has killed a boss on mythic. One row = they've done it."""

    __tablename__ = "raider_kills"
    __table_args__ = (UniqueConstraint("raider_id", "boss_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id"))
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id"))

    raider: Mapped["Raider"] = relationship(back_populates="boss_kills")
    boss: Mapped["Boss"] = relationship(back_populates="raider_kills")
