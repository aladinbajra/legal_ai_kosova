"""
Shared pytest fixtures.

Keeps test modules lean — they import fixtures by name, not by path.
"""
from __future__ import annotations

import asyncio
import os
import tempfile
from typing import AsyncGenerator

import pytest
import pytest_asyncio


# ── Event-loop policy ─────────────────────────────────────────────────────────
# Use a single event loop for the entire test session so async fixtures that
# create DB engines don't clash with per-test loop teardown.

@pytest.fixture(scope="session")
def event_loop_policy():
    return asyncio.DefaultEventLoopPolicy()


# ── Temp SQLite DB for tracker tests ─────────────────────────────────────────

@pytest_asyncio.fixture
async def tmp_tracker_db(tmp_path):
    """
    Yields an IngestionTracker backed by a fresh in-memory SQLite database.
    The file is automatically cleaned up after the test.
    """
    db_file = tmp_path / "test_tracker.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"

    # Patch the module-level engine before importing
    import src.db.tracker as tracker_mod
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine(db_url, echo=False, connect_args={"check_same_thread": False})
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(tracker_mod.Base.metadata.create_all)

    # Monkey-patch the module globals so IngestionTracker uses our test engine
    original_engine = tracker_mod._engine
    original_factory = tracker_mod._session_factory
    tracker_mod._engine = engine
    tracker_mod._session_factory = session_factory

    yield tracker_mod.IngestionTracker()

    tracker_mod._engine = original_engine
    tracker_mod._session_factory = original_factory
    await engine.dispose()


# ── Sample chunk fixtures ─────────────────────────────────────────────────────

@pytest.fixture
def labor_chunk() -> dict:
    """A realistic Qdrant payload dict for a labor law article."""
    return {
        "chunk_id": "chunk-labor-001",
        "text": (
            "Punëdhënësi mund ta ndërpresë kontratën e punës me paralajmërim të "
            "punëtorit, duke respektuar afatin e njoftimit të parashikuar me këtë Ligj. "
            "Afati i njoftimit nuk mund të jetë më pak se 30 ditë."
        ),
        "law_name": "Ligji Nr. 03/L-212 për Marrëdhëniet e Punës",
        "law_number": "03/L-212",
        "article_number": "72",
        "article_title": "Ndërprerja e kontratës me paralajmërim",
        "chapter": "Kreu VII",
        "date_enacted": "2010-10-28",
        "amendment_status": "current",
        "legal_domain": "labor",
        "language": "sq",
        "relevance_score": 0.91,
        "source_url": "https://gzk.rks-gov.net/ActDetail.aspx?ActID=2796",
        "official_gazette_ref": "GZK Nr. 77 / 28 Tetor 2010",
    }


@pytest.fixture
def criminal_chunk() -> dict:
    """A realistic Qdrant payload dict for a criminal law article."""
    return {
        "chunk_id": "chunk-criminal-001",
        "text": (
            "Personi i cili me dashje merr pasurinë e luajtshme të personit tjetër, "
            "me qëllim të ushtrimit të posedimit të paligjshëm mbi të, dënohet me burgim "
            "deri në pesë vjet."
        ),
        "law_name": "Kodi Penal i Republikës së Kosovës",
        "law_number": "04/L-082",
        "article_number": "327",
        "article_title": "Vjedhja",
        "chapter": "Kreu XXIV",
        "date_enacted": "2012-04-20",
        "amendment_status": "current",
        "legal_domain": "criminal",
        "language": "sq",
        "relevance_score": 0.85,
        "source_url": "https://gzk.rks-gov.net/ActDetail.aspx?ActID=2872",
        "official_gazette_ref": "GZK Nr. 19 / 20 Prill 2012",
    }
