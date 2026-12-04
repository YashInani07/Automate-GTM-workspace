"""Multi-step outreach sequences.

Design:
  * The database is the source of truth for scheduling. Each step is an
    `OutreachMessage` row with `scheduled_at`; a Celery beat sweeper dispatches
    due rows every minute. We avoid long Celery ETA tasks because the Redis
    broker re-delivers unacked tasks after its visibility timeout (1h default),
    which would duplicate multi-day follow-ups.
  * Sends are idempotent: `execute_step` atomically claims a message
    (UPDATE ... WHERE status IN eligible RETURNING id). Duplicate or late tasks
    simply no-op, and cancelling is just a status change.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

import app.crud as crud
from app.core.database import SessionLocal
from app.crm.registry import crm_registry
from app.models.company import Company
from app.models.outreach_message import OutreachMessage
from app.models.reply_event import ReplyEvent
from app.models.sequence_enrollment import SequenceEnrollment
from app.models.sequence_step import SequenceStep
from app.services.email import gmail_service
from app.services.llm import llm_service
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)

EXECUTE_TASK = "app.worker.tasks.execute_outreach_step"
EXECUTABLE_STATUSES = ("scheduled", "draft", "failed")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _company_payload(company: Company) -> dict:
    return {"id": company.id, "name": company.name, "domain": company.domain}


async def emit_crm_event(event: str, company: Company, extra: Optional[dict] = None) -> None:
    """Fire-and-forget CRM lifecycle event; failures are logged, never raised."""
    crm = crm_registry.get_crm("webhook")
    if not crm:
        return
    try:
        await crm.trigger_event(event, _company_payload(company), extra or {})
    except Exception as e:
        logger.warning("CRM event %s failed for company %s: %s", event, company.id, e)


def dispatch(message: OutreachMessage) -> None:
    """Queue a message for immediate execution if it is due; otherwise the sweeper will pick it up."""
    if message.scheduled_at and message.scheduled_at > _now():
        return
    try:
        message.celery_task_id = celery_app.send_task(EXECUTE_TASK, args=[message.id]).id
    except Exception as e:
        # Broker down: leave it 'scheduled' and let the sweeper retry.
        logger.error("Failed to enqueue message %s: %s", message.id, e)


async def close_enrollment(
    db: AsyncSession, enrollment: SequenceEnrollment, status: str, audit_action: str, details: Optional[dict] = None
) -> SequenceEnrollment:
    """End an enrollment (paused/cancelled/replied/completed) and cancel its pending messages."""
    enrollment.status = status
    if status != "paused":
        enrollment.completed_at = _now()
    for msg in enrollment.messages:
        if msg.status == "scheduled":
            msg.status = "cancelled"
    db.add(enrollment)
    await crud.create_audit_log(
        db, enrollment.company_id, audit_action, "success", {"enrollment_id": enrollment.id, **(details or {})}
    )
    return enrollment


class SequenceEngine:
    # ------------------------------------------------------------------ enrollment

    async def _start_enrollment(
        self, db: AsyncSession, company_id: int, sequence_id: int, contact_email: str, source: str
    ):
        sequence = await crud.get_sequence(db, sequence_id)
        if not sequence or not sequence.is_active:
            raise ValueError(f"Sequence {sequence_id} not found or inactive.")
        company = await crud.get_company(db, company_id)
        if not company:
            raise ValueError(f"Company {company_id} not found.")

        company.contact_email = contact_email
        db.add(company)

        active = await crud.get_active_enrollment_by_company(db, company_id)
        if active:
            await close_enrollment(db, active, "cancelled", "sequence_cancelled", {"reason": f"Re-enrolled via {source}"})

        enrollment = await crud.create_enrollment(
            db, company_id=company_id, sequence_id=sequence_id, contact_email=contact_email
        )
        await crud.create_audit_log(db, company_id, "sequence_enrolled", "success", {
            "enrollment_id": enrollment.id,
            "sequence_name": sequence.name,
            "contact_email": contact_email,
            "source": source,
        })
        step_1 = next((s for s in sequence.steps if s.step_number == 1), None)
        return enrollment, step_1

    async def enroll_company(
        self, db: AsyncSession, company_id: int, sequence_id: int, contact_email: str, start_immediately: bool = True
    ) -> SequenceEnrollment:
        enrollment, step_1 = await self._start_enrollment(db, company_id, sequence_id, contact_email, "api")
        if not step_1:
            enrollment.status, enrollment.completed_at = "completed", _now()
            await db.commit()
            return enrollment

        delay = timedelta(0) if start_immediately else timedelta(days=step_1.delay_days)
        message = await crud.create_outreach_message(
            db=db,
            enrollment_id=enrollment.id,
            step_id=step_1.id,
            step_number=1,
            recipient_email=contact_email,
            status="scheduled",
            scheduled_at=_now() + delay,
        )
        dispatch(message)
        await db.commit()
        return await crud.get_enrollment(db, enrollment.id)

    async def enroll_company_from_pipeline(
        self,
        db: AsyncSession,
        company_id: int,
        sequence_id: int,
        contact_email: str,
        draft_subject: str,
        draft_body: str,
        draft_cta: str,
        draft_only: bool = True,
    ) -> SequenceEnrollment:
        """Enroll using the pipeline's already-generated email as step 1."""
        enrollment, step_1 = await self._start_enrollment(db, company_id, sequence_id, contact_email, "pipeline")
        message = await crud.create_outreach_message(
            db=db,
            enrollment_id=enrollment.id,
            step_id=step_1.id if step_1 else None,
            step_number=1,
            recipient_email=contact_email,
            status="draft",
            scheduled_at=_now(),
            subject=draft_subject,
            body=draft_body,
            cta=draft_cta,
        )
        await crud.create_audit_log(db, company_id, "follow_up_drafted", "success", {
            "message_id": message.id, "step_number": 1,
        })
        await db.commit()

        if not draft_only:
            await self.execute_step(message.id, manual_send=True)
        return await crud.get_enrollment(db, enrollment.id)

    # ------------------------------------------------------------------ scheduling

    async def schedule_next_step(self, db: AsyncSession, enrollment_id: int) -> None:
        enrollment = await crud.get_enrollment(db, enrollment_id)
        if not enrollment or enrollment.status != "active":
            return
        sequence = await crud.get_sequence(db, enrollment.sequence_id)
        if not sequence:
            return

        next_step = next(
            (s for s in sorted(sequence.steps, key=lambda s: s.step_number) if s.step_number > enrollment.current_step),
            None,
        )
        if not next_step:
            await close_enrollment(db, enrollment, "completed", "sequence_completed", {"sequence_name": sequence.name})
            company = await crud.get_company(db, enrollment.company_id)
            if company:
                await emit_crm_event("sequence_completed", company, {
                    "enrollment_id": enrollment.id, "sequence_name": sequence.name,
                })
            await db.commit()
            return

        scheduled_at = _now() + timedelta(days=next_step.delay_days)
        message = await crud.create_outreach_message(
            db=db,
            enrollment_id=enrollment.id,
            step_id=next_step.id,
            step_number=next_step.step_number,
            recipient_email=enrollment.contact_email,
            status="scheduled",
            scheduled_at=scheduled_at,
        )
        enrollment.current_step = next_step.step_number
        db.add(enrollment)
        dispatch(message)
        await crud.create_audit_log(db, enrollment.company_id, "follow_up_scheduled", "success", {
            "message_id": message.id, "step_number": next_step.step_number, "scheduled_at": scheduled_at.isoformat(),
        })
        await db.commit()

    async def sweep_due_messages(self) -> None:
        """Beat task: dispatch every scheduled message whose time has come."""
        async with SessionLocal() as db:
            result = await db.execute(
                select(OutreachMessage)
                .join(SequenceEnrollment)
                .where(OutreachMessage.status == "scheduled")
                .where(OutreachMessage.scheduled_at <= _now())
                .where(SequenceEnrollment.status == "active")
            )
            due = result.scalars().all()
            if due:
                logger.info("Sweeper dispatching %d due messages", len(due))
            for msg in due:
                dispatch(msg)
            await db.commit()

    # ------------------------------------------------------------------ execution

    async def _claim(self, db: AsyncSession, message_id: int) -> bool:
        """Atomically move an executable message to 'processing'. Returns False if another worker got it."""
        result = await db.execute(
            update(OutreachMessage)
            .where(OutreachMessage.id == message_id, OutreachMessage.status.in_(EXECUTABLE_STATUSES))
            .values(status="processing")
            .returning(OutreachMessage.id)
        )
        await db.commit()
        return result.scalar_one_or_none() is not None

    async def _generate_content(self, db: AsyncSession, message: OutreachMessage, step, enrollment, company) -> None:
        enrichments = await crud.get_enrichments_by_company(db, company.id)
        profile = enrichments[0].clean_data if enrichments else {}
        analyses = await crud.get_ai_analyses_by_company(db, company.id)
        analysis = analyses[0] if analyses else None

        sent = await db.execute(
            select(OutreachMessage)
            .where(OutreachMessage.enrollment_id == enrollment.id, OutreachMessage.status == "sent")
            .order_by(OutreachMessage.step_number)
        )
        latest_reply = (
            await db.execute(
                select(ReplyEvent)
                .where(ReplyEvent.enrollment_id == enrollment.id)
                .order_by(ReplyEvent.detected_at.desc())
            )
        ).scalars().first()

        generated = await llm_service.generate_follow_up_email(
            company_name=company.name,
            summary=analysis.summary if analysis else "",
            pain_points=analysis.pain_points if analysis else [],
            buying_signals=analysis.buying_signals if analysis else [],
            prompt_template=step.prompt_template if step else "Write a professional follow-up email.",
            prior_messages=[{"subject": m.subject, "body": m.body} for m in sent.scalars().all()],
            reply_snippet=latest_reply.snippet if latest_reply else None,
            sources_mapping=(profile or {}).get("sources_mapping", {}),
        )
        message.subject = generated.get("subject", "")
        message.body = generated.get("email", "")
        message.cta = generated.get("cta", "")

    async def _fail(self, db: AsyncSession, message: OutreachMessage, company_id: int, error: str) -> None:
        message.status, message.error_message = "failed", error
        db.add(message)
        await crud.create_audit_log(db, company_id, "follow_up_failed", "failed", {
            "message_id": message.id, "error": error,
        })

    async def execute_step(self, message_id: int, manual_send: bool = False) -> None:
        async with SessionLocal() as db:
            if not await self._claim(db, message_id):
                logger.info("Message %s already handled or not executable; skipping", message_id)
                return
            try:
                await self._execute_claimed(db, message_id, manual_send)
            except Exception:
                # Never leave a message stuck in 'processing'; 'failed' is retryable.
                await db.rollback()
                await db.execute(
                    update(OutreachMessage)
                    .where(OutreachMessage.id == message_id, OutreachMessage.status == "processing")
                    .values(status="failed", error_message="Unexpected error during execution")
                )
                await db.commit()
                raise

    async def _execute_claimed(self, db: AsyncSession, message_id: int, manual_send: bool) -> None:
        message = await crud.get_outreach_message(db, message_id)
        enrollment = await crud.get_enrollment(db, message.enrollment_id)
        company = await crud.get_company(db, enrollment.company_id) if enrollment else None
        # Load the step explicitly: reloading the enrollment refreshes its messages,
        # so relying on the lazy `message.step` relationship is unsafe under asyncio.
        step = await db.get(SequenceStep, message.step_id) if message.step_id else None

        if not enrollment or enrollment.status != "active" or not company:
            message.status = "cancelled"
            await db.commit()
            return

        if not message.subject or not message.body:
            try:
                await self._generate_content(db, message, step, enrollment, company)
            except Exception as e:
                logger.exception("LLM follow-up generation failed for message %s", message_id)
                await self._fail(db, message, company.id, f"LLM generation failed: {e}")
                await db.commit()
                return

        auto_send = step.auto_send if step else True
        if not (auto_send or manual_send):
            message.status = "draft"
            await crud.create_audit_log(db, company.id, "follow_up_drafted", "success", {
                "message_id": message.id, "step_number": message.step_number,
            })
            await db.commit()
            return

        result = await gmail_service.send_email(
            recipient_email=message.recipient_email,
            subject=message.subject,
            body=f"{message.body}\n\n{message.cta}",
        )
        if result.get("status") != "sent":
            await self._fail(db, message, company.id, result.get("error") or result.get("message", "SMTP delivery failed"))
            await db.commit()
            return

        message.status, message.sent_at, message.message_id = "sent", _now(), result.get("message_id")
        db.add(message)
        await crud.create_audit_log(db, company.id, "follow_up_sent", "success", {
            "message_id": message.id, "step_number": message.step_number, "recipient": message.recipient_email,
        })
        await emit_crm_event("follow_up_sent", company, {
            "step_number": message.step_number, "subject": message.subject, "recipient": message.recipient_email,
        })
        await self.schedule_next_step(db, enrollment.id)
        await db.commit()

    # ------------------------------------------------------------------ replies

    async def pause_on_reply(self, db: AsyncSession, enrollment_id: int, reply_event: ReplyEvent) -> None:
        enrollment = await crud.get_enrollment(db, enrollment_id)
        if not enrollment or enrollment.status == "replied":
            return
        logger.info("Stopping enrollment %s: reply from %s", enrollment_id, reply_event.from_email)
        await close_enrollment(db, enrollment, "replied", "prospect_replied", {
            "reply_from": reply_event.from_email, "subject": reply_event.subject,
        })
        company = await crud.get_company(db, enrollment.company_id)
        if company:
            await emit_crm_event("prospect_replied", company, {
                "enrollment_id": enrollment.id,
                "reply_from": reply_event.from_email,
                "subject": reply_event.subject,
                "snippet": reply_event.snippet,
            })
        await db.commit()


sequence_engine = SequenceEngine()
