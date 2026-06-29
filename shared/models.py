import math
from datetime import datetime
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Expansion(Base):
    __tablename__ = "expansions"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(50), unique=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False)

    tiers: Mapped[list["Tier"]] = relationship(back_populates="expansion")

    def __repr__(self) -> str:
        return f"<Expansion {self.name}>"


class Tier(Base):
    """A raid tier within an expansion, e.g. 'Nerub'ar Palace'."""

    __tablename__ = "tiers"

    id: Mapped[int] = mapped_column(primary_key=True)
    expansion_id: Mapped[int] = mapped_column(ForeignKey("expansions.id"))
    name: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(50), unique=True)
    season: Mapped[str] = mapped_column(String(20))  # e.g. "Season 1"
    is_current: Mapped[bool] = mapped_column(Boolean, default=False)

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
    order: Mapped[int] = mapped_column(Integer)  # position within the raid (1-based)
    is_final: Mapped[bool] = mapped_column(Boolean, default=False)

    tier: Mapped["Tier"] = relationship(back_populates="bosses")
    mounts: Mapped[list["Mount"]] = relationship(back_populates="boss")
    kills: Mapped[list["BossKill"]] = relationship(back_populates="boss")

    def __repr__(self) -> str:
        return f"<Boss {self.name}>"


class Mount(Base):
    __tablename__ = "mounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id"))
    name: Mapped[str] = mapped_column(String(100))
    drops_per_kill: Mapped[int] = mapped_column(Integer, default=3)

    boss: Mapped["Boss"] = relationship(back_populates="mounts")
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
    # Blizzard guild rank (0 = GM, lower number = higher rank).
    # Which ranks count as officers is configured via BNET_OFFICER_MAX_RANK.
    bnet_rank: Mapped[int] = mapped_column(Integer, default=9)
    discord_id: Mapped[str | None] = mapped_column(
        String(20), unique=True, nullable=True
    )
    discord_id_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    mount_statuses: Mapped[list["MountStatus"]] = relationship(back_populates="raider")
    kill_attendances: Mapped[list["BossKillAttendance"]] = relationship(
        back_populates="raider"
    )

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


class BossKill(Base):
    """A recorded kill of a boss, with the raiders who were present."""

    __tablename__ = "boss_kills"

    id: Mapped[int] = mapped_column(primary_key=True)
    boss_id: Mapped[int] = mapped_column(ForeignKey("bosses.id"))
    killed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)

    boss: Mapped["Boss"] = relationship(back_populates="kills")
    attendees: Mapped[list["BossKillAttendance"]] = relationship(back_populates="kill")


class BossKillAttendance(Base):
    """Which raiders were present for a specific boss kill."""

    __tablename__ = "boss_kill_attendances"
    __table_args__ = (UniqueConstraint("kill_id", "raider_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kill_id: Mapped[int] = mapped_column(ForeignKey("boss_kills.id"))
    raider_id: Mapped[int] = mapped_column(ForeignKey("raiders.id"))

    kill: Mapped["BossKill"] = relationship(back_populates="attendees")
    raider: Mapped["Raider"] = relationship(back_populates="kill_attendances")
