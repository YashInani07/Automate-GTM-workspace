import logging

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.core.config import settings
from app.crm.base import BaseCRM

logger = logging.getLogger(__name__)


class WebhookCRM(BaseCRM):
    """Generic CRM adapter: POSTs JSON events to CRM_WEBHOOK_URL (Zapier, HubSpot, n8n, ...)."""

    @property
    def name(self) -> str:
        return "webhook"

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((httpx.HTTPStatusError, httpx.RequestError)),
        reraise=True,
    )
    async def _post(self, payload: dict) -> dict:
        url = settings.CRM_WEBHOOK_URL
        if not url:
            return {"status": "skipped", "message": "CRM_WEBHOOK_URL not set"}

        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()

        is_json = "application/json" in response.headers.get("content-type", "").lower()
        try:
            body = response.json() if is_json else response.text
        except ValueError:
            body = response.text
        return {"status": "success", "status_code": response.status_code, "response": body}

    async def sync_company(self, company_data: dict, analysis_data: dict, email_data: dict) -> dict:
        logger.info("CRM sync for %s", company_data.get("name"))
        return await self._post(
            {"event": "crm_sync", "company": company_data, "analysis": analysis_data, "email_draft": email_data}
        )

    async def trigger_event(self, event_type: str, company_data: dict, extra_data: dict = None) -> dict:
        logger.info("CRM event %s for %s", event_type, company_data.get("name"))
        return await self._post({"event": event_type, "company": company_data, **(extra_data or {})})
