"""IMAP reply detection: stops a sequence when the prospect answers.

Matching tiers (most to least reliable):
  1. `In-Reply-To` header == Message-ID of an email we sent
  2. any ID in `References` == Message-ID of an email we sent
  3. sender == enrollment contact AND subject (minus Re:/Fwd:) == a sent subject
"""

import asyncio
import email
import imaplib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr
from typing import List, Optional

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

import app.crud as crud
from app.core.config import settings
from app.core.database import SessionLocal
from app.models.outreach_message import OutreachMessage
from app.models.reply_event import ReplyEvent
from app.models.sequence_enrollment import SequenceEnrollment
from app.services.sequence_engine import sequence_engine

logger = logging.getLogger(__name__)

LOOKBACK_DAYS = 7
SNIPPET_CHARS = 300
_REPLY_PREFIXES = ("re:", "fwd:", "fw:")


@dataclass
class ParsedEmail:
    message_id: str
    in_reply_to: str
    references: List[str]
    from_email: str
    subject: str
    snippet: str


def decode_mime_header(raw: Optional[str]) -> str:
    if not raw:
        return ""
    out = []
    for part, enc in decode_header(raw):
        if isinstance(part, bytes):
            out.append(part.decode(enc or "utf-8", errors="ignore"))
        else:
            out.append(part)
    return "".join(out).strip()


def normalize_subject(subject: str) -> str:
    s = (subject or "").strip().lower()
    changed = True
    while changed:  # handles "Re: Fwd: Re: ..."
        changed = False
        for p in _REPLY_PREFIXES:
            if s.startswith(p):
                s, changed = s[len(p):].strip(), True
    return s


def _plain_text(msg: Message) -> str:
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_type() == "text/plain":
            payload = part.get_payload(decode=True)
            if payload:
                return payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
    return ""


def parse_email(raw_bytes: bytes) -> ParsedEmail:
    msg = email.message_from_bytes(raw_bytes)
    return ParsedEmail(
        message_id=decode_mime_header(msg.get("Message-ID")),
        in_reply_to=decode_mime_header(msg.get("In-Reply-To")),
        references=decode_mime_header(msg.get("References")).split(),
        from_email=parseaddr(decode_mime_header(msg.get("From")))[1].lower(),
        subject=decode_mime_header(msg.get("Subject")),
        snippet=_plain_text(msg)[:SNIPPET_CHARS].strip(),
    )


def fetch_recent_emails() -> List[bytes]:
    """Blocking IMAP fetch. Uses BODY.PEEK so the user's mail is NOT marked as read."""
    since = (datetime.now() - timedelta(days=LOOKBACK_DAYS)).strftime("%d-%b-%Y")
    imap = imaplib.IMAP4_SSL(settings.IMAP_HOST, settings.IMAP_PORT)
    try:
        imap.login(settings.IMAP_USER, settings.IMAP_PASSWORD)
        imap.select("INBOX", readonly=True)
        status, data = imap.search(None, f"(SINCE {since})")
        if status != "OK":
            logger.error("IMAP search failed")
            return []
        emails = []
        for num in data[0].split():
            status, msg_data = imap.fetch(num, "(BODY.PEEK[])")
            if status == "OK" and msg_data and isinstance(msg_data[0], tuple):
                emails.append(msg_data[0][1])
        return emails
    finally:
        try:
            imap.logout()
        except Exception:
            pass


class ReplyDetector:
    async def _match_enrollment(self, db: AsyncSession, mail: ParsedEmail):
        """Return (enrollment_id, matched_sent_message_id) or (None, None)."""
        thread_ids = [i for i in [mail.in_reply_to, *mail.references] if i]
        if thread_ids:
            sent = (
                await db.execute(select(OutreachMessage).where(OutreachMessage.message_id.in_(thread_ids)))
            ).scalars().first()
            if sent:
                return sent.enrollment_id, sent.message_id

        if not mail.from_email:
            return None, None
        enrollments = (
            await db.execute(
                select(SequenceEnrollment)
                .where(SequenceEnrollment.contact_email == mail.from_email)
                .where(SequenceEnrollment.status == "active")
                .options(selectinload(SequenceEnrollment.messages))
            )
        ).scalars().all()
        subject = normalize_subject(mail.subject)
        for enrollment in enrollments:
            for sent in enrollment.messages:
                if sent.status == "sent" and normalize_subject(sent.subject) == subject:
                    return enrollment.id, sent.message_id
        return None, None

    async def poll_inbox(self) -> None:
        if not settings.imap_configured:
            logger.info("IMAP not configured; reply detection skipped.")
            return

        try:
            raw_emails = await asyncio.to_thread(fetch_recent_emails)
        except Exception as e:
            logger.error("IMAP poll failed: %s", e)
            return
        logger.info("IMAP poll: %d recent messages", len(raw_emails))

        own_address = (settings.GMAIL_USER or "").lower()
        async with SessionLocal() as db:
            for raw in raw_emails:
                mail = parse_email(raw)
                if mail.from_email == own_address:
                    continue
                enrollment_id, sent_ref = await self._match_enrollment(db, mail)
                if not enrollment_id:
                    continue

                already_seen = (
                    await db.execute(
                        select(ReplyEvent.id)
                        .where(ReplyEvent.enrollment_id == enrollment_id)
                        .where(ReplyEvent.from_email == mail.from_email)
                        .where(ReplyEvent.subject == mail.subject)
                    )
                ).first()
                if already_seen:
                    continue

                logger.info("Reply from %s on enrollment %s", mail.from_email, enrollment_id)
                reply = await crud.create_reply_event(
                    db=db,
                    enrollment_id=enrollment_id,
                    from_email=mail.from_email,
                    subject=mail.subject,
                    snippet=mail.snippet,
                    in_reply_to=sent_ref,
                    raw_headers=(
                        f"Message-ID: {mail.message_id}\nIn-Reply-To: {mail.in_reply_to}\n"
                        f"References: {' '.join(mail.references)}"
                    ),
                )
                await sequence_engine.pause_on_reply(db, enrollment_id, reply)


reply_detector = ReplyDetector()
