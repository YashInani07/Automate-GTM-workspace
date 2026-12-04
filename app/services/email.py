import logging
from datetime import datetime, timezone
from email.mime.text import MIMEText
from email.utils import make_msgid

import aiosmtplib

from app.core.config import settings

logger = logging.getLogger(__name__)


class GmailService:
    @property
    def is_configured(self) -> bool:
        return settings.smtp_configured

    async def send_email(self, recipient_email: str, subject: str, body: str) -> dict:
        """Send a plain-text email via Gmail SMTP. Returns the Message-ID used for reply threading."""
        if not self.is_configured:
            logger.info("SMTP not configured; email delivery skipped.")
            return {"status": "skipped", "message": "Gmail integration not configured"}

        sender_domain = settings.GMAIL_USER.split("@")[-1] if "@" in settings.GMAIL_USER else "gtmworkflow.local"
        msg_id = make_msgid(domain=sender_domain)

        message = MIMEText(body, "plain", "utf-8")
        message["From"] = settings.GMAIL_USER
        message["To"] = recipient_email
        message["Subject"] = subject
        message["Message-ID"] = msg_id

        try:
            await aiosmtplib.send(
                message,
                hostname="smtp.gmail.com",
                port=465,
                use_tls=True,
                username=settings.GMAIL_USER,
                password=settings.GMAIL_APP_PASSWORD,
                timeout=30,
            )
            logger.info("Email sent to %s", recipient_email)
            return {"status": "sent", "timestamp": datetime.now(timezone.utc), "message_id": msg_id}
        except Exception as e:
            logger.error("SMTP send to %s failed: %s", recipient_email, e)
            return {"status": "failed", "error": str(e)}


gmail_service = GmailService()
