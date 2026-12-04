"""End-to-end enrichment pipeline (runs inside a Celery worker).

    scrape (connector) -> normalize -> merge sources -> Gemini analysis
    -> Gemini cold email -> Zapier / CRM webhooks -> send now | draft | enroll in sequence

Every stage writes an audit row so the UI can stream progress and failures are traceable.
"""

import logging
from datetime import datetime, timezone
from typing import List, Optional

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

import app.crud as crud
from app.connectors.registry import registry as connector_registry
from app.core.config import settings
from app.core.database import SessionLocal
from app.crm.registry import crm_registry
from app.models.company import Company
from app.normalizers import get_normalizer
from app.services.email import gmail_service
from app.services.llm import llm_service

logger = logging.getLogger(__name__)

LIST_FIELDS = ("products", "recent_news", "social_links", "careers")


class PipelineError(Exception):
    """Raised to abort the pipeline after the failure has been audited."""


def merge_profiles(base: dict, extra: dict) -> dict:
    """Union list fields of `extra` into `base` (order-preserving, de-duplicated)."""
    merged = dict(base)
    for field in LIST_FIELDS:
        merged[field] = list(dict.fromkeys((base.get(field) or []) + (extra.get(field) or [])))
    contacts = {}
    for key in ("emails", "phones"):
        a = (base.get("contact_information") or {}).get(key) or []
        b = (extra.get("contact_information") or {}).get(key) or []
        contacts[key] = list(dict.fromkeys(a + b))
    merged["contact_information"] = contacts
    return merged


def pick_recipient(profile: dict, company: Company, override: Optional[str] = None) -> str:
    """Explicit contact > company contact > first scraped email > our own inbox (safe self-send)."""
    scraped = (profile.get("contact_information") or {}).get("emails") or []
    return override or company.contact_email or (scraped[0] if scraped else "") or settings.GMAIL_USER


def build_source_urls(company: Company, saved: List[str], additional: Optional[List[str]]) -> List[str]:
    main = company.domain if company.domain.startswith("http") else f"https://{company.domain}"
    urls = [main, *saved, *(u.strip() for u in (additional or []))]
    return list(dict.fromkeys(u for u in urls if u))


async def _audit(db: AsyncSession, company_id: int, action: str, ok: bool = True, **details) -> None:
    await crud.create_audit_log(db, company_id, action, "success" if ok else "failed", details or None)


async def _enrich(db, company: Company, connector_name: str, additional_urls) -> dict:
    connector = connector_registry.get_connector(connector_name)
    if not connector:
        await _audit(db, company.id, "enriched", False, error=f"Unknown connector '{connector_name}'")
        raise PipelineError(connector_name)
    normalizer = get_normalizer(connector_name)

    saved = [s.url for s in await crud.get_company_sources(db, company.id)]
    urls = build_source_urls(company, saved, additional_urls)

    profile: dict = {}
    sources_mapping, source_blocks = {}, []
    for idx, url in enumerate(urls):
        await _audit(db, company.id, "enrichment_started", url=url, connector=connector_name)
        try:
            raw = await connector.fetch(url)
            clean = normalizer.normalize(raw)
        except Exception as e:
            logger.warning("Scrape failed for %s: %s", url, e)
            await _audit(db, company.id, "enriched", False, url=url, error=str(e))
            if idx == 0:  # main site is mandatory
                raise PipelineError(str(e))
            continue

        await crud.create_enrichment(db, company.id, connector_name, raw, clean)
        profile = clean if idx == 0 else merge_profiles(profile, clean)
        key = str(len(sources_mapping))
        sources_mapping[key] = url
        source_blocks.append(f"[Source #{key}] URL: {url}\nContent:\n{clean.get('description') or ''}")
        await _audit(db, company.id, "enriched", url=url,
                     emails_found=len(clean["contact_information"]["emails"]))

    profile["description"] = "\n\n".join(source_blocks)
    profile["sources_mapping"] = sources_mapping
    # Persist the merged profile LAST so it is the newest enrichment; follow-up
    # generation reads it to keep citations consistent.
    await crud.create_enrichment(db, company.id, f"{connector_name}:merged", None, profile)
    return profile


async def _analyze(db, company: Company, profile: dict) -> dict:
    await _audit(db, company.id, "ai_analysis_started")
    try:
        analysis = await llm_service.analyze_company_profile(profile)
    except Exception as e:
        logger.exception("Analysis failed for company %s", company.id)
        await _audit(db, company.id, "ai_analyzed", False, error=str(e))
        raise PipelineError(str(e))

    record = await crud.create_ai_analysis(
        db=db,
        company_id=company.id,
        summary=analysis.get("summary", ""),
        pain_points=analysis.get("pain_points", []),
        buying_signals=analysis.get("buying_signals", []),
        outreach_context=analysis.get("outreach_context", ""),
    )
    company.notes = company.notes or analysis.get("summary")
    company.industry = company.industry or profile.get("industry")
    db.add(company)
    await db.commit()
    await _audit(db, company.id, "ai_analyzed", analysis_id=record.id)
    return analysis


async def _draft_email(db, company: Company, profile: dict, analysis: dict, objective: str):
    await _audit(db, company.id, "email_drafting_started")
    try:
        email = await llm_service.generate_cold_email(
            company_name=profile.get("company") or company.name,
            summary=analysis.get("summary", ""),
            pain_points=analysis.get("pain_points", []),
            buying_signals=analysis.get("buying_signals", []),
            products=profile.get("products", []),
            recent_news=profile.get("recent_news", []),
            outreach_objective=objective,
            sources_mapping=profile.get("sources_mapping", {}),
        )
    except Exception as e:
        logger.exception("Email generation failed for company %s", company.id)
        await _audit(db, company.id, "email_drafted", False, error=str(e))
        raise PipelineError(str(e))

    draft = await crud.create_email_draft(
        db=db,
        company_id=company.id,
        subject=email.get("subject", ""),
        body=email.get("email", ""),
        cta=email.get("cta", ""),
        outreach_objective=objective,
        status="draft",
    )
    await _audit(db, company.id, "email_drafted", draft_id=draft.id)
    return email, draft


async def _push_webhooks(db, company: Company, profile: dict, analysis: dict, email: dict) -> None:
    payload_company = {"id": company.id, "name": company.name, "domain": company.domain}

    if settings.ZAPIER_WEBHOOK_URL:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(settings.ZAPIER_WEBHOOK_URL, json={
                    **payload_company, "profile": profile, "ai_summary": analysis, "email_draft": email,
                })
                resp.raise_for_status()
            await _audit(db, company.id, "zapier_webhook_completed")
        except Exception as e:
            await _audit(db, company.id, "zapier_webhook_completed", False, error=str(e))

    crm = crm_registry.get_crm("webhook")
    if not crm:
        return
    try:
        result = await crm.sync_company(payload_company, analysis, email)
        error = result.get("error")
    except Exception as e:
        result, error = {"status": "failed"}, str(e)
    await crud.create_crm_sync(
        db=db, company_id=company.id, provider=crm.name,
        status=result.get("status", "failed"), response_payload=result, error_message=error,
    )
    await _audit(db, company.id, "crm_synced", result.get("status") in ("success", "skipped"), status=result.get("status"))


async def send_draft(db: AsyncSession, company: Company, draft, recipient: str) -> bool:
    """Send an existing EmailDraft as-is and record the outcome."""
    await crud.update_email_draft_status(db, draft.id, "sending")
    result = await gmail_service.send_email(recipient, draft.subject, f"{draft.body}\n\n{draft.cta}")
    if result.get("status") == "sent":
        await crud.update_email_draft_status(db, draft.id, "sent", sent_at=datetime.now(timezone.utc))
        await _audit(db, company.id, "email_sent", recipient=recipient)
        return True
    error = result.get("error") or result.get("message", "delivery failure")
    await crud.update_email_draft_status(db, draft.id, "failed", error_message=error)
    await _audit(db, company.id, "email_sent", False, error=error)
    return False


async def run_enrichment_pipeline(
    company_id: int,
    connector_name: str,
    outreach_objective: str,
    draft_only: bool = True,
    additional_urls: Optional[list] = None,
    sequence_id: Optional[int] = None,
    contact_email: Optional[str] = None,
) -> None:
    async with SessionLocal() as db:
        company = await crud.get_company(db, company_id)
        if not company:
            logger.error("Company %s not found; pipeline aborted", company_id)
            return

        await _audit(db, company_id, "pipeline_started", connector=connector_name, objective=outreach_objective,
                     draft_only=draft_only, sequence_id=sequence_id)
        try:
            profile = await _enrich(db, company, connector_name, additional_urls)
            analysis = await _analyze(db, company, profile)
            email, draft = await _draft_email(db, company, profile, analysis, outreach_objective)
        except PipelineError:
            await _audit(db, company_id, "pipeline_completed", False)
            return

        await _push_webhooks(db, company, profile, analysis, email)
        recipient = pick_recipient(profile, company, contact_email)

        if sequence_id:
            from app.services.sequence_engine import sequence_engine  # avoid circular import
            try:
                await sequence_engine.enroll_company_from_pipeline(
                    db=db, company_id=company_id, sequence_id=sequence_id, contact_email=recipient,
                    draft_subject=draft.subject, draft_body=draft.body, draft_cta=draft.cta, draft_only=draft_only,
                )
            except Exception as e:
                logger.exception("Sequence enrollment failed for company %s", company_id)
                await _audit(db, company_id, "sequence_enroll_failed", False, error=str(e))
        elif not draft_only and gmail_service.is_configured:
            await send_draft(db, company, draft, recipient)
        else:
            await _audit(db, company_id, "email_sending_skipped",
                         reason="draft_only mode" if draft_only else "SMTP not configured")

        await _audit(db, company_id, "pipeline_completed")
        logger.info("Pipeline completed for company %s", company_id)
