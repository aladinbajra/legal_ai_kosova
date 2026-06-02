"""
Admin / Operations endpoints.

POST /admin/sync          — trigger ingestion pipeline (background task)
GET  /admin/sync/{run_id} — poll a specific sync run's status
GET  /admin/ingestion-records — list recent SQLite tracker records
GET  /admin/health         — liveness + dependency check

STATE MANAGEMENT
────────────────
Run state is stored in a SyncRunRegistry (src/db/sync_registry.py).
In production with REDIS_URL configured: RedisRegistry — survives restarts
and works correctly across multiple API instances (Kubernetes, load balancer).
In development / single-instance: InMemoryRegistry — zero dependencies.
"""
from __future__ import annotations

import uuid
from datetime import date
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status

from src.middleware.auth import require_api_key

from src.api.models import (
    HealthResponse,
    IngestionRecordResponse,
    SyncRequest,
    SyncStatusResponse,
)
from src.core.config import settings
from src.core.observability import get_logger
from src.db.qdrant import get_qdrant_client
from src.db.sync_registry import get_sync_registry
from src.db.tracker import IngestionTracker

log = get_logger(__name__)

router = APIRouter(prefix="/admin", tags=["Administration"])


# ── Background helpers ────────────────────────────────────────────────────────

async def _run_pipeline_background(
    run_id: str,
    since_date: Optional[date],
    force_reprocess: bool,
) -> None:
    """Execute the full ingestion pipeline and write final status to registry."""
    from datetime import datetime, timezone

    from src.ingestion.pipeline import IngestionPipeline

    registry = await get_sync_registry()
    run_record = await registry.get(run_id)
    if run_record is None:
        log.error("pipeline_background_run_not_found", run_id=run_id)
        return

    try:
        pipeline = IngestionPipeline()
        result = await pipeline.run(since=since_date, force_reprocess=force_reprocess)

        run_record.status = "completed"
        run_record.total_discovered = result.total_discovered
        run_record.already_processed = result.already_processed
        run_record.successfully_ingested = result.successfully_ingested
        run_record.failed = result.failed
        run_record.errors = result.errors
        run_record.completed_at = datetime.now(timezone.utc).isoformat()

        log.info(
            "admin_sync_complete",
            run_id=run_id,
            ingested=result.successfully_ingested,
            failed=result.failed,
        )
    except Exception as exc:
        from datetime import datetime, timezone
        run_record.status = "failed"
        run_record.errors = [str(exc)]
        run_record.completed_at = datetime.now(timezone.utc).isoformat()
        log.error("admin_sync_failed", run_id=run_id, error=str(exc))

    await registry.set(run_id, run_record)


async def _run_single_url_background(run_id: str, url: str) -> None:
    """Ingest a single document URL and write final status to registry."""
    from datetime import datetime, timezone

    from src.ingestion.pipeline import IngestionPipeline

    registry = await get_sync_registry()
    run_record = await registry.get(run_id)
    if run_record is None:
        return

    try:
        pipeline = IngestionPipeline()
        result = await pipeline.ingest_single_url(url)

        run_record.status = "completed"
        run_record.total_discovered = result.total_discovered
        run_record.successfully_ingested = result.successfully_ingested
        run_record.failed = result.failed
        run_record.errors = result.errors
        run_record.completed_at = datetime.now(timezone.utc).isoformat()
    except Exception as exc:
        run_record.status = "failed"
        run_record.errors = [str(exc)]
        run_record.completed_at = datetime.now(timezone.utc).isoformat()

    await registry.set(run_id, run_record)


# ── Routes ────────────────────────────────────────────────────────────────────

@router.post(
    "/sync",
    response_model=SyncStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger ingestion pipeline",
    description=(
        "Kicks off a background ingestion run. Returns immediately with a `run_id`. "
        "Poll `GET /admin/sync/{run_id}` to check completion status."
    ),
)
async def trigger_sync(
    request: SyncRequest,
    background_tasks: BackgroundTasks,
    _key: str = Depends(require_api_key),
) -> SyncStatusResponse:
    run_id = str(uuid.uuid4())

    since_date: Optional[date] = None
    if request.since_date:
        try:
            since_date = date.fromisoformat(request.since_date)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid since_date: {request.since_date!r}. Use YYYY-MM-DD.",
            )

    run_record = SyncStatusResponse(run_id=run_id, status="started")
    registry = await get_sync_registry()
    await registry.set(run_id, run_record)

    if request.specific_url:
        background_tasks.add_task(_run_single_url_background, run_id, request.specific_url)
    else:
        background_tasks.add_task(
            _run_pipeline_background,
            run_id=run_id,
            since_date=since_date,
            force_reprocess=request.force_reprocess,
        )

    log.info("admin_sync_triggered", run_id=run_id, since=str(since_date))
    return run_record


@router.get(
    "/sync/{run_id}",
    response_model=SyncStatusResponse,
    summary="Get sync run status",
    description="Poll the status of a background ingestion run. Works across multiple API instances.",
)
async def get_sync_status(run_id: str, _key: str = Depends(require_api_key)) -> SyncStatusResponse:
    registry = await get_sync_registry()
    record = await registry.get(run_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Sync run '{run_id}' not found. It may have expired (TTL: 7 days).",
        )
    return record


@router.get(
    "/ingestion-records",
    response_model=list[IngestionRecordResponse],
    summary="List recent ingestion records",
    description="Returns the most recent records from the SQLite ingestion tracker.",
)
async def list_ingestion_records(limit: int = 50, _key: str = Depends(require_api_key)) -> list[IngestionRecordResponse]:
    tracker = IngestionTracker()
    records = await tracker.get_all_records(limit=min(limit, 200))
    return [
        IngestionRecordResponse(
            id=r.id,
            document_hash=r.document_hash[:16] + "...",
            source_url=r.source_url,
            law_name=r.law_name,
            status=r.status,
            created_at=r.created_at.isoformat(),
            updated_at=r.updated_at.isoformat(),
        )
        for r in records
    ]


@router.get(
    "/health",
    response_model=HealthResponse,
    tags=["Health"],
    summary="Service health check",
)
async def health_check() -> HealthResponse:
    services: dict[str, str] = {}

    try:
        client = get_qdrant_client()
        await client.get_collections()
        services["qdrant"] = "healthy"
    except Exception as exc:
        services["qdrant"] = f"unhealthy: {str(exc)[:100]}"

    registry = await get_sync_registry()
    services["sync_registry"] = (
        "redis" if registry.__class__.__name__ == "RedisRegistry" else "in_memory"
    )

    overall = "healthy" if services["qdrant"] == "healthy" else "degraded"
    return HealthResponse(status=overall, services=services)
