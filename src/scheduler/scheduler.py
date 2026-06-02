"""
APScheduler-based background job scheduler.
Runs the ingestion pipeline daily at the configured time.
Can be run as a standalone process or embedded in the FastAPI app.
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from src.core.config import settings
from src.core.observability import get_logger, setup_observability
from src.db.qdrant import ensure_collection_exists
from src.db.tracker import init_db
from src.ingestion.pipeline import IngestionPipeline, PipelineRunResult

log = get_logger(__name__)


async def daily_ingestion_job() -> PipelineRunResult:
    """
    Scheduled job: ingest all documents published in the last 2 days.
    2-day window provides overlap to catch any documents missed in previous run.
    """
    since_date = date.today() - timedelta(days=2)
    log.info("scheduled_ingestion_start", since=str(since_date))

    pipeline = IngestionPipeline()
    result = await pipeline.run(since=since_date)

    log.info(
        "scheduled_ingestion_complete",
        since=str(since_date),
        discovered=result.total_discovered,
        ingested=result.successfully_ingested,
        failed=result.failed,
    )
    return result


def build_scheduler() -> AsyncIOScheduler:
    """Build and configure the APScheduler instance."""
    scheduler = AsyncIOScheduler(timezone="Europe/Tirane")

    scheduler.add_job(
        daily_ingestion_job,
        trigger=CronTrigger(
            hour=settings.ingestion_cron_hour,
            minute=settings.ingestion_cron_minute,
            timezone="Europe/Tirane",
        ),
        id="daily_gazette_ingestion",
        name="Daily Kosovo Gazette Ingestion",
        replace_existing=True,
        misfire_grace_time=3600,    # Allow up to 1 hour late start
        coalesce=True,              # Run once if multiple misfires occurred
    )

    return scheduler


async def run_scheduler_standalone() -> None:
    """Run the scheduler as a standalone async process."""
    setup_observability()
    await init_db()
    await ensure_collection_exists()

    scheduler = build_scheduler()
    scheduler.start()

    log.info(
        "scheduler_started",
        next_run=str(
            scheduler.get_job("daily_gazette_ingestion").next_run_time
        ),
    )

    try:
        # Keep running until interrupted
        while True:
            await asyncio.sleep(60)
    except (KeyboardInterrupt, SystemExit):
        log.info("scheduler_stopping")
        scheduler.shutdown(wait=False)


if __name__ == "__main__":
    asyncio.run(run_scheduler_standalone())
