"""Titles, the reports about them, and what the one admin needs to sign in.

A verdict is never stored: it is always worked out from the reports (app/verdict.py), so
removing a report corrects everything that depended on it.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    type_annotation_map = {str: Text, datetime: DateTime(timezone=True)}


class Title(Base):
    __tablename__ = "title"
    __table_args__ = (
        CheckConstraint("kind IN ('movie', 'series')", name="title_kind"),
        CheckConstraint("numbers_from IN ('wikidata', 'admin')", name="title_numbers_from"),
        # A name without a year counts as one title too.
        UniqueConstraint("kind", "key", "year", name="title_once", postgresql_nulls_not_distinct=True),
        Index("ix_title_key_trgm", "key", postgresql_using="gin",
              postgresql_ops={"key": "gin_trgm_ops"}),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    name: Mapped[str]
    year: Mapped[int | None]
    key: Mapped[str]  # the name in a form that ignores capitals, accents and punctuation
    hidden: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # See app/numbers.py. From the admin and both empty: it has none.
    imdb: Mapped[str | None]
    tmdb: Mapped[int | None]
    numbers_from: Mapped[str | None]
    numbers_checked_at: Mapped[datetime | None]
    numbers_found: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))  # not clear enough
    reports: Mapped[list[Report]] = relationship(
        back_populates="title", cascade="all, delete-orphan", passive_deletes=True)


class Alias(Base):
    """An earlier name of a corrected title, so the next import does not bring it back."""

    __tablename__ = "alias"
    __table_args__ = (
        UniqueConstraint("kind", "key", "year", name="alias_once", postgresql_nulls_not_distinct=True),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    key: Mapped[str]
    year: Mapped[int | None]
    title_id: Mapped[int] = mapped_column(ForeignKey("title.id", ondelete="CASCADE"), index=True)


class Report(Base):
    __tablename__ = "report"
    __table_args__ = (
        CheckConstraint("answer IN ('needed', 'optional', 'not_needed')", name="report_answer"),
        CheckConstraint("source IN ('sheet', 'admin', 'verified')", name="report_source"),
        # One verification for each movie or episode. It decides the verdict (app/verdict.py).
        Index("report_verified_once", "title_id", "season", "episode", unique=True,
              postgresql_where=text("source = 'verified'"), postgresql_nulls_not_distinct=True),
        CheckConstraint("episode IS NULL OR season IS NOT NULL", name="report_episode"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("title.id", ondelete="CASCADE"), index=True)
    season: Mapped[int | None]
    episode: Mapped[int | None]  # without one, the report is about the whole season
    source: Mapped[str]
    answer: Mapped[str]
    # Set once the admin has corrected a report from the sheet: the season and episode it had there.
    corrected_from: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    title: Mapped[Title] = relationship(back_populates="reports")
    copies: Mapped[list[Copy]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="Copy.id", lazy="selectin")


def way(delivery: str | None) -> str | None:
    """How a copy has the subtitles, as it is shown. The sheet also tells a track of its own from
    lines marked within a full track. That stays stored, but it is not sure enough to show."""
    return "track" if delivery in ("separate", "forced") else delivery


class Copy(Base):
    """What a report says about one copy, such as the US Blu-ray."""

    __tablename__ = "copy"
    __table_args__ = (
        CheckConstraint("delivery IN ('track', 'separate', 'forced', 'burned_in', 'missing')",
                        name="copy_delivery"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("report.id", ondelete="CASCADE"), index=True)
    media: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    regions: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    delivery: Mapped[str | None]  # shown as way(delivery)
    edition: Mapped[str | None]
    languages: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    starts: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default="{}")  # seconds

    @property
    def way(self) -> str | None:
        return way(self.delivery)


class SheetRow(Base):
    """What the sheet says about one title. It is kept apart from the reports, so a correction is
    not taken for a change in the sheet, and nothing changes before the admin has seen it."""

    __tablename__ = "sheet_row"
    __table_args__ = (
        UniqueConstraint("kind", "key", "year", name="sheet_row_once", postgresql_nulls_not_distinct=True),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    key: Mapped[str]
    year: Mapped[int | None]
    said: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))  # used or ignored by the admin
    found: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))  # at the last look
    title_id: Mapped[int | None] = mapped_column(ForeignKey("title.id", ondelete="SET NULL"), index=True)


class News(Base):
    """What the page of recent changes shows. The first import is not news."""

    __tablename__ = "news"
    __table_args__ = (
        CheckConstraint("what IN ('added', 'answer', 'details', 'verified')", name="news_what"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    title_id: Mapped[int] = mapped_column(ForeignKey("title.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)
    what: Mapped[str]
    before: Mapped[str | None]  # the earlier answer, if that changed
    title: Mapped[Title] = relationship()


class Change(Base):
    """One row that counts up with every change to the data, so the download knows its age."""

    __tablename__ = "change"
    __table_args__ = (CheckConstraint("id = 1", name="change_single"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(BigInteger)
    at: Mapped[datetime]


class SheetState(Base):
    """One row, or none while all is well."""

    __tablename__ = "sheet_state"
    __table_args__ = (CheckConstraint("id = 1", name="sheet_state_single"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    problem: Mapped[str | None]  # why the last check failed. The next one that works clears it.
    lasting: Mapped[bool] = mapped_column(default=False)  # not just an outage
    at: Mapped[datetime | None]
    retired: Mapped[bool] = mapped_column(default=False)  # the admin says that it is gone for good
    hidden: Mapped[bool] = mapped_column(default=False)  # visitors don't see what came from the sheet


class Details(Base):
    """What somebody who runs their own index says about it (app/details.py)."""

    __tablename__ = "details"
    __table_args__ = (CheckConstraint("id = 1", name="details_single"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    about: Mapped[str]
    privacy: Mapped[str]
    privacy_at: Mapped[datetime | None]  # when that text last changed
    checked: Mapped[bool] = mapped_column(default=False)  # the admin says that the Privacy page is right


class Banner(Base):
    """The announcement at the top of every page, if there is one (app/banner.py)."""

    __tablename__ = "banner"
    __table_args__ = (CheckConstraint("id = 1", name="banner_single"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str]
    link: Mapped[str | None]
    until: Mapped[datetime | None]
    at: Mapped[datetime] = mapped_column(server_default=func.now())


class Passkey(Base):
    __tablename__ = "passkey"
    id: Mapped[int] = mapped_column(primary_key=True)
    credential_id: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    sign_count: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    used_at: Mapped[datetime | None]


class Token(Base):
    """Sessions, setup links and passkey challenges. Only a hash of each is kept."""

    __tablename__ = "token"
    __table_args__ = (
        CheckConstraint("purpose IN ('session', 'setup', 'challenge')", name="token_purpose"),
    )
    hash: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    purpose: Mapped[str]
    expires_at: Mapped[datetime]


class AdminLog(Base):
    __tablename__ = "admin_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)
    action: Mapped[str]
