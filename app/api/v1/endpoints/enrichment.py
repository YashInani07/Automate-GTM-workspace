from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

import app.crud as crud
import app.schemas as schemas
from app.connectors.registry import registry as connector_registry
from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import limiter
from app.services.pipeline import pick_recipient, send_draft
from app.worker.celery_app import celery_app

router = APIRouter()


@router.post("/{company_id}/enrich", status_code=status.HTTP_202_ACCEPTED)
@limiter.limit(settings.ENRICH_RATE_LIMIT)
async def trigger_enrichment(
    request: Request,  # required by slowapi
    company_id: int,
    payload: schemas.EmailSendRequest,
    connector: str = Query("jina", description="Connector to use: 'jina' or 'website'"),
    db: AsyncSession = Depends(get_db),
):
    """Queue the full enrich -> analyze -> draft -> sync pipeline on a Celery worker."""
    if not await crud.get_company(db, company_id):
        raise HTTPException(status_code=404, detail="Company not found")

    available = connector_registry.list_connectors()
    if connector not in available:
        raise HTTPException(status_code=400, detail=f"Unknown connector '{connector}'. Choose from: {available}")

    task = celery_app.send_task(
        "app.worker.tasks.run_enrichment_pipeline",
        kwargs={
            "company_id": company_id,
            "connector_name": connector,
            "outreach_objective": payload.outreach_objective,
            "draft_only": payload.draft_only,
            "additional_urls": payload.additional_urls,
            "sequence_id": payload.sequence_id,
            "contact_email": payload.contact_email,
        },
    )
    return {"message": "Pipeline queued.", "company_id": company_id, "connector": connector,
            "task_id": task.id, "status": "processing"}


@router.post("/{company_id}/send-draft", response_model=schemas.EmailDraftResponse)
async def send_latest_draft(
    company_id: int,
    payload: schemas.SendDraftRequest = schemas.SendDraftRequest(),
    db: AsyncSession = Depends(get_db),
):
    """Send the latest generated draft exactly as reviewed (no re-generation)."""
    company = await crud.get_company(db, company_id)
    if not company:
        raise HTTPException(status_code=404, detail="Company not found")
    if not settings.smtp_configured:
        raise HTTPException(status_code=400, detail="SMTP (GMAIL_USER / GMAIL_APP_PASSWORD) is not configured")

    drafts = await crud.get_email_drafts_by_company(db, company_id)
    draft = next((d for d in drafts if d.status in ("draft", "failed")), None)
    if not draft:
        raise HTTPException(status_code=404, detail="No unsent draft found; run the pipeline first")

    enrichments = await crud.get_enrichments_by_company(db, company_id)
    profile = (enrichments[0].clean_data or {}) if enrichments else {}
    recipient = pick_recipient(profile, company, payload.recipient_email)

    if not await send_draft(db, company, draft, recipient):
        await db.refresh(draft)
        raise HTTPException(status_code=502, detail=draft.error_message or "Email delivery failed")
    await db.refresh(draft)
    return draft
