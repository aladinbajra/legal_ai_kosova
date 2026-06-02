"""SQLite-backed ingestion tracker — records which documents have been processed."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from src.core.config import settings
from src.core.observability import get_logger

log = get_logger(__name__)


class IngestionStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class Base(DeclarativeBase):
    pass


class IngestionRecord(Base):
    __tablename__ = "ingestion_records"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    document_hash: Mapped[str] = mapped_column(unique=True, index=True)
    source_url: Mapped[str] = mapped_column(index=True)
    law_name: Mapped[Optional[str]] = mapped_column(nullable=True)
    law_number: Mapped[Optional[str]] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(default=IngestionStatus.PENDING)
    qdrant_ids: Mapped[Optional[str]] = mapped_column(nullable=True)  # JSON list
    error_message: Mapped[Optional[str]] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


_engine = create_async_engine(
    settings.tracker_db_url,
    echo=False,
    connect_args={"check_same_thread": False},
)
_session_factory = async_sessionmaker(_engine, expire_on_commit=False)


async def init_db() -> None:
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    log.info("tracker_db_initialized")


def compute_document_hash(url: str, content: bytes) -> str:
    return hashlib.sha256(f"{url}:{content}".encode()).hexdigest()


class IngestionTracker:
    """Repository for managing ingestion state."""

    async def is_already_processed(self, document_hash: str) -> bool:
        async with _session_factory() as session:
            result = await session.execute(
                select(IngestionRecord).where(
                    IngestionRecord.document_hash == document_hash,
                    IngestionRecord.status == IngestionStatus.COMPLETED,
                )
            )
            return result.scalar_one_or_none() is not None

    async def create_record(
        self,
        document_hash: str,
        source_url: str,
        law_name: Optional[str] = None,
        law_number: Optional[str] = None,
    ) -> IngestionRecord:
        async with _session_factory() as session:
            record = IngestionRecord(
                document_hash=document_hash,
                source_url=source_url,
                law_name=law_name,
                law_number=law_number,
                status=IngestionStatus.PROCESSING,
            )
            session.add(record)
            await session.commit()
            await session.refresh(record)
            return record

    async def mark_completed(
        self,
        document_hash: str,
        qdrant_ids: list[str],
    ) -> None:
        import json
        async with _session_factory() as session:
            await session.execute(
                update(IngestionRecord)
                .where(IngestionRecord.document_hash == document_hash)
                .values(
                    status=IngestionStatus.COMPLETED,
                    qdrant_ids=json.dumps(qdrant_ids),
                    updated_at=datetime.now(timezone.utc),
                )
            )
            await session.commit()

    async def mark_failed(self, document_hash: str, error: str) -> None:
        async with _session_factory() as session:
            await session.execute(
                update(IngestionRecord)
                .where(IngestionRecord.document_hash == document_hash)
                .values(
                    status=IngestionStatus.FAILED,
                    error_message=error[:2000],
                    updated_at=datetime.now(timezone.utc),
                )
            )
            await session.commit()

    async def get_all_records(self, limit: int = 100) -> list[IngestionRecord]:
        async with _session_factory() as session:
            result = await session.execute(
                select(IngestionRecord)
                .order_by(IngestionRecord.created_at.desc())
                .limit(limit)
            )
            return list(result.scalars().all())
