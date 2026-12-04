"""Celery entrypoints. Each wraps async service code with asyncio.run().

A fresh event loop per task is why the DB engine uses NullPool: pooled asyncpg
connections are bound to the loop that created them.
"""

import asyncio
import logging

from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="app.worker.tasks.run_enrichment_pipeline")
def run_enrichment_pipeline(**kwargs):
    from app.services.pipeline import run_enrichment_pipeline as pipeline

    asyncio.run(pipeline(**kwargs))


@celery_app.task(name="app.worker.tasks.execute_outreach_step", bind=True, max_retries=3)
def execute_outreach_step(self, message_id: int):
    from app.services.sequence_engine import sequence_engine

    try:
        asyncio.run(sequence_engine.execute_step(message_id))
    except Exception as exc:
        logger.exception("execute_outreach_step failed for message %s", message_id)
        raise self.retry(exc=exc, countdown=60 * (2 ** self.request.retries))


@celery_app.task(name="app.worker.tasks.dispatch_due_messages")
def dispatch_due_messages():
    from app.services.sequence_engine import sequence_engine

    asyncio.run(sequence_engine.sweep_due_messages())


@celery_app.task(name="app.worker.tasks.poll_inbox_for_replies")
def poll_inbox_for_replies():
    from app.services.reply_detector import reply_detector

    asyncio.run(reply_detector.poll_inbox())
