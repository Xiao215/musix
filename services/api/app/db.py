from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, event, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from services.mir_worker.sample_scores import CURATED_SEED_WORKS
from services.mir_worker.score_parser import parse_score_bytes

from .config import config
from .storage import storage


class Base(DeclarativeBase):
    pass


class UserRow(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    google_sub: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    email: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), default="")
    avatar_url: Mapped[str] = mapped_column(String(512), default="")
    b2_config_json: Mapped[str] = mapped_column(Text, default="{}")
    google_access_token_enc: Mapped[str] = mapped_column(Text, default="")
    google_refresh_token_enc: Mapped[str] = mapped_column(Text, default="")
    google_token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    drive_folder_id: Mapped[str] = mapped_column(String(128), default="")
    last_drive_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class TagRow(Base):
    __tablename__ = "tags"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    name_lower: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    hue: Mapped[int] = mapped_column(Integer, default=212)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class WorkTagRow(Base):
    __tablename__ = "work_tags"

    work_id: Mapped[str] = mapped_column(
        ForeignKey("works.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[str] = mapped_column(
        ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True
    )
    source: Mapped[str] = mapped_column(String(32), default="user")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    tag: Mapped[TagRow] = relationship(lazy="selectin")


class WorkRow(Base):
    __tablename__ = "works"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    composer: Mapped[str] = mapped_column(String(255), default="Unknown Composer")
    genre_profile: Mapped[str] = mapped_column(String(32), default="classical")
    difficulty: Mapped[str] = mapped_column(String(64), default="Intermediate")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    editions: Mapped[list[EditionRow]] = relationship(
        back_populates="work", cascade="all, delete-orphan", lazy="selectin"
    )
    work_tags: Mapped[list[WorkTagRow]] = relationship(
        cascade="all, delete-orphan", lazy="selectin"
    )


class EditionRow(Base):
    __tablename__ = "editions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id", ondelete="CASCADE"), nullable=False)
    label: Mapped[str] = mapped_column(String(255), default="Primary Edition")
    source_type: Mapped[str] = mapped_column(String(32), default="musicxml")
    measure_count: Mapped[int] = mapped_column(Integer, default=1)
    key_signature: Mapped[str] = mapped_column(String(64), default="C major")
    time_signature: Mapped[str] = mapped_column(String(32), default="4/4")
    tempo_bpm: Mapped[float] = mapped_column(Float, default=96.0)
    has_dynamics: Mapped[bool] = mapped_column(Boolean, default=False)
    has_pedal_markings: Mapped[bool] = mapped_column(Boolean, default=False)
    qa_score: Mapped[float] = mapped_column(Float, default=100.0)
    qa_issues_json: Mapped[str] = mapped_column(Text, default="[]")
    pitch_contour_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    source_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    drive_file_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    drive_synced_sha256: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    work: Mapped[WorkRow] = relationship(back_populates="editions")
    overlays: Mapped[list[OverlayRow]] = relationship(
        back_populates="edition", cascade="all, delete-orphan", lazy="selectin"
    )
    sessions: Mapped[list[PracticeSessionRow]] = relationship(
        back_populates="edition", cascade="all, delete-orphan"
    )


class OverlayRow(Base):
    __tablename__ = "overlays"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    edition_id: Mapped[str] = mapped_column(
        ForeignKey("editions.id", ondelete="CASCADE"), nullable=False
    )
    layer_type: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    source: Mapped[str] = mapped_column(String(128), default="musix_mir")
    visible: Mapped[bool] = mapped_column(Boolean, default=True)
    items_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    edition: Mapped[EditionRow] = relationship(back_populates="overlays")


class PracticeSessionRow(Base):
    __tablename__ = "practice_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    edition_id: Mapped[str] = mapped_column(
        ForeignKey("editions.id", ondelete="CASCADE"), nullable=False
    )
    genre_profile: Mapped[str] = mapped_column(String(32), default="classical")
    input_source: Mapped[str] = mapped_column(String(32), default="audio_mic")
    overall_score: Mapped[float] = mapped_column(Float, default=0.0)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    audio_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    report_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    edition: Mapped[EditionRow] = relationship(back_populates="sessions", lazy="selectin")


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine(database_url: str | None = None) -> AsyncEngine:
    global _engine, _session_factory
    url = database_url or config.resolved_database_url
    if _engine is None or str(_engine.url) != url:
        _engine = create_async_engine(url, future=True)
        if url.startswith("sqlite"):

            @event.listens_for(_engine.sync_engine, "connect")
            def _enable_sqlite_fks(dbapi_conn, _conn_record):
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

        _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_session_factory(database_url: str | None = None) -> async_sessionmaker[AsyncSession]:
    get_engine(database_url)
    assert _session_factory is not None
    return _session_factory


async def init_db_and_seed(database_url: str | None = None) -> None:
    from sqlalchemy import text

    engine = get_engine(database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if str(engine.url).startswith("sqlite"):
            cols = (await conn.execute(text("PRAGMA table_info(editions)"))).fetchall()
            col_names = {c[1] for c in cols}
            if "source_storage_key" not in col_names:
                await conn.execute(
                    text("ALTER TABLE editions ADD COLUMN source_storage_key VARCHAR(512)")
                )
            if "drive_file_id" not in col_names:
                await conn.execute(
                    text("ALTER TABLE editions ADD COLUMN drive_file_id VARCHAR(128)")
                )
            if "drive_synced_sha256" not in col_names:
                await conn.execute(
                    text("ALTER TABLE editions ADD COLUMN drive_synced_sha256 VARCHAR(64) DEFAULT ''")
                )
            user_cols = {
                c[1] for c in (await conn.execute(text("PRAGMA table_info(users)"))).fetchall()
            }
            for col_name, col_ddl in (
                ("google_access_token_enc", "TEXT DEFAULT ''"),
                ("google_refresh_token_enc", "TEXT DEFAULT ''"),
                ("google_token_expires_at", "DATETIME"),
                ("drive_folder_id", "VARCHAR(128) DEFAULT ''"),
                ("last_drive_sync_at", "DATETIME"),
            ):
                if col_name not in user_cols:
                    await conn.execute(text(f"ALTER TABLE users ADD COLUMN {col_name} {col_ddl}"))
            work_cols = {c[1] for c in (await conn.execute(text("PRAGMA table_info(works)"))).fetchall()}
            if "owner_user_id" not in work_cols:
                await conn.execute(text("ALTER TABLE works ADD COLUMN owner_user_id VARCHAR(64)"))
            sess_cols = {
                c[1]
                for c in (await conn.execute(text("PRAGMA table_info(practice_sessions)"))).fetchall()
            }
            if "owner_user_id" not in sess_cols:
                await conn.execute(
                    text("ALTER TABLE practice_sessions ADD COLUMN owner_user_id VARCHAR(64)")
                )

    factory = get_session_factory(database_url)
    async with factory() as session:
        existing = (await session.execute(select(WorkRow).limit(1))).scalar_one_or_none()
        if existing is not None:
            return

        for spec in CURATED_SEED_WORKS:
            xml_bytes = spec["builder"]()
            parsed = parse_score_bytes(xml_bytes, f"{spec['title']}.musicxml")
            work_id = f"work-{uuid.uuid4().hex[:10]}"
            edition_id = f"ed-{uuid.uuid4().hex[:10]}"
            storage_key = f"sheets/{work_id}/{edition_id}/canonical.musicxml"
            storage.put_bytes(storage_key, xml_bytes, "application/vnd.recordare.musicxml+xml")

            work = WorkRow(
                id=work_id,
                title=spec["title"],
                composer=spec["composer"],
                genre_profile=spec["genre_profile"],
                difficulty=spec["difficulty"],
            )
            edition = EditionRow(
                id=edition_id,
                work_id=work_id,
                label=spec["edition_label"],
                source_type="catalog",
                measure_count=parsed.measure_count,
                key_signature=parsed.key_signature,
                time_signature=parsed.time_signature,
                tempo_bpm=parsed.tempo_bpm,
                has_dynamics=len(parsed.dynamics) > 0,
                has_pedal_markings=len(parsed.pedal_marks) > 0,
                qa_score=parsed.qa_score,
                qa_issues_json=json.dumps([i.to_dict() for i in parsed.qa_issues]),
                pitch_contour_hash=parsed.pitch_contour_hash,
                storage_key=storage_key,
            )
            work.editions.append(edition)
            session.add(work)

        await session.commit()


def serialize_overlay(row: OverlayRow) -> dict:
    return {
        "id": row.id,
        "editionId": row.edition_id,
        "layerType": row.layer_type,
        "name": row.name,
        "source": row.source,
        "visible": row.visible,
        "items": json.loads(row.items_json or "[]"),
        "createdAt": row.created_at.isoformat(),
    }


def serialize_edition(row: EditionRow) -> dict:
    return {
        "id": row.id,
        "workId": row.work_id,
        "label": row.label,
        "sourceType": row.source_type,
        "measureCount": row.measure_count,
        "keySignature": row.key_signature,
        "timeSignature": row.time_signature,
        "tempoBpm": row.tempo_bpm,
        "hasDynamics": row.has_dynamics,
        "hasPedalMarkings": row.has_pedal_markings,
        "qaScore": row.qa_score,
        "qaIssues": json.loads(row.qa_issues_json or "[]"),
        "pitchContourHash": row.pitch_contour_hash,
        "storageKey": row.storage_key,
        "driveFileId": row.drive_file_id or None,
        "overlays": [serialize_overlay(o) for o in row.overlays],
        "createdAt": row.created_at.isoformat(),
    }


def serialize_user(row: UserRow) -> dict:
    drive_connected = bool(
        (row.google_refresh_token_enc or "").strip()
        or (row.google_access_token_enc or "").strip()
    )
    return {
        "id": row.id,
        "email": row.email,
        "name": row.name,
        "avatarUrl": row.avatar_url,
        "driveConnected": drive_connected,
        "driveFolderId": row.drive_folder_id or "",
        "lastDriveSyncAt": row.last_drive_sync_at.isoformat() if row.last_drive_sync_at else None,
        "createdAt": row.created_at.isoformat(),
    }


def serialize_tag(row: TagRow, sheet_count: int = 0) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "hue": row.hue,
        "sheetCount": sheet_count,
    }


def serialize_work(row: WorkRow) -> dict:
    tags_out = [
        {"id": wt.tag.id, "name": wt.tag.name, "hue": wt.tag.hue}
        for wt in (row.work_tags or [])
        if wt.tag is not None
    ]
    tags_out.sort(key=lambda t: t["name"].lower())
    return {
        "id": row.id,
        "ownerUserId": row.owner_user_id,
        "title": row.title,
        "composer": row.composer,
        "genreProfile": row.genre_profile,
        "difficulty": row.difficulty,
        "tags": tags_out,
        "editions": [serialize_edition(e) for e in row.editions],
        "createdAt": row.created_at.isoformat(),
    }
