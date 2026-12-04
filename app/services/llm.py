"""Gemini-backed generation: company analysis, cold emails and follow-ups.

Every call goes through `_generate_json`, which:
  * uses the google-genai SDK's native async client (non-blocking),
  * forces JSON output via `response_mime_type`,
  * retries with exponential backoff (tenacity).
"""

import json
import logging
from typing import Dict, List, Optional

from google import genai
from google.genai import types
from tenacity import retry, stop_after_attempt, wait_exponential

from app.core.config import settings

logger = logging.getLogger(__name__)

CITATION_RULES = """
CITATION RULES:
- Context sources are labelled [Source #0], [Source #1], ...
- Add inline citations like [0] or [1] next to facts drawn from a source.
- Only cite indexes that exist in the source mapping table.
"""

JSON_ONLY = "Return ONLY a valid JSON object with exactly this structure (no markdown fences, no commentary):"

EMAIL_RULES = """
- Subject: specific, relevant and professional.
- Body: under {max_words} words, conversational, tied to a concrete pain point or signal; not generic or salesy.
- CTA: clear, low-friction and open-ended.
- No placeholders such as [My Name] or [Your Company]; use a generic professional sign-off.
"""


def parse_llm_json(text: str) -> dict:
    """Parse model output as JSON, tolerating stray ```json fences."""
    text = (text or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        cleaned = text.replace("```json", "").replace("```", "").strip()
        return json.loads(cleaned)


def format_bibliography(sources_mapping: Optional[Dict[str, str]], title: str = "Sources") -> str:
    if not sources_mapping:
        return ""
    lines = "\n".join(f"[{k}] {v}" for k, v in sources_mapping.items())
    return f"\n\n{title}:\n{lines}"


class LLMService:
    def __init__(self, api_key: str = settings.GEMINI_API_KEY, model: str = settings.GEMINI_MODEL):
        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.config = types.GenerateContentConfig(response_mime_type="application/json", temperature=0.4)

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10), reraise=True)
    async def _generate_json(self, prompt: str) -> dict:
        response = await self.client.aio.models.generate_content(
            model=self.model, contents=prompt, config=self.config
        )
        return parse_llm_json(response.text)

    async def analyze_company_profile(self, profile: dict) -> dict:
        logger.info("Gemini analysis for %s", profile.get("company"))
        sources = profile.get("sources_mapping", {})
        prompt = f"""
You are an expert B2B sales analyst. Analyze this company:

Company: {profile.get('company')}
Industry: {profile.get('industry')}
Products/Features: {profile.get('products')}
Recent News/Blogs: {profile.get('recent_news')}
Content:
{profile.get('description')}

Source mapping table: {sources}

Produce:
1. A concise company summary (2-3 sentences).
2. 3-5 specific, realistic business pain points.
3. 2-3 buying signals (hiring, expansion, launches, tech-stack hints).
4. Outreach context: why reach out now and which angle to use.
{CITATION_RULES}
{JSON_ONLY}
{{"summary": "...", "pain_points": ["..."], "buying_signals": ["..."], "outreach_context": "..."}}
"""
        result = await self._generate_json(prompt)
        result["outreach_context"] = (result.get("outreach_context") or "") + format_bibliography(
            sources, "Sources Cited"
        )
        return result

    async def generate_cold_email(
        self,
        company_name: str,
        summary: str,
        pain_points: List[str],
        buying_signals: List[str],
        products: List[str],
        recent_news: List[str],
        outreach_objective: str,
        sources_mapping: Optional[dict] = None,
    ) -> dict:
        logger.info("Gemini cold email for %s", company_name)
        sources = sources_mapping or {}
        prompt = f"""
You are an expert sales representative. Write a personalized cold email.

Target company: {company_name}
Summary: {summary}
Pain points: {pain_points}
Buying signals: {buying_signals}
Products/Services: {products}
Latest news: {recent_news}
Objective: {outreach_objective}

Source mapping table: {sources}

Requirements:{EMAIL_RULES.format(max_words=150)}
{CITATION_RULES}
{JSON_ONLY}
{{"subject": "...", "email": "...", "cta": "..."}}
"""
        result = await self._generate_json(prompt)
        result["email"] = (result.get("email") or "") + format_bibliography(sources)
        return result

    async def generate_follow_up_email(
        self,
        company_name: str,
        summary: str,
        pain_points: List[str],
        buying_signals: List[str],
        prompt_template: str,
        prior_messages: List[dict],
        reply_snippet: Optional[str] = None,
        sources_mapping: Optional[dict] = None,
    ) -> dict:
        logger.info("Gemini follow-up for %s", company_name)
        sources = sources_mapping or {}
        thread = "".join(
            f"\n--- Sent email #{i} ---\nSubject: {m.get('subject')}\nBody:\n{m.get('body')}\n"
            for i, m in enumerate(prior_messages, 1)
        )
        first_subject = prior_messages[0]["subject"] if prior_messages else "Quick follow-up"
        reply_context = (
            f"\nThe prospect replied: '{reply_snippet}'. Address their point or steer back to the objective."
            if reply_snippet
            else ""
        )
        prompt = f"""
You are an expert sales representative. Write a follow-up email in an existing thread.

Target company: {company_name}
Summary: {summary}
Pain points: {pain_points}
Buying signals: {buying_signals}

Prior messages:{thread}
{reply_context}

Step guidelines:
{prompt_template}

Source mapping table: {sources}

Requirements:
- Keep the thread subject, e.g. "Re: {first_subject}".
- Add new value; do not repeat earlier emails or sound pushy.{EMAIL_RULES.format(max_words=120)}
{CITATION_RULES}
{JSON_ONLY}
{{"subject": "...", "email": "...", "cta": "..."}}
"""
        result = await self._generate_json(prompt)
        result["email"] = (result.get("email") or "") + format_bibliography(sources)
        return result


llm_service = LLMService()
