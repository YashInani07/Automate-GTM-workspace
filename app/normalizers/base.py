import re
from abc import ABC, abstractmethod
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
PHONE_REGEX = re.compile(r"\+?\d{1,4}[-.\s]?\(?\d{1,3}?\)?[-.\s]?\d{1,4}[-.\s]?\d{1,4}[-.\s]?\d{1,9}")

SOCIAL_DOMAINS = ("linkedin.com", "twitter.com", "x.com", "facebook.com", "github.com", "youtube.com")
LINK_CATEGORIES = {
    "careers": ("career", "job", "join-us", "work-at"),
    "products": ("product", "features", "solutions", "pricing"),
    "recent_news": ("blog", "news", "press", "media"),
}
LIMITS = {"products": 10, "recent_news": 5, "careers": 5, "emails": 5, "phones": 5}
# Checked in order: specific verticals first, generic "Technology" last.
INDUSTRY_KEYWORDS = {
    "Finance": ("fintech", "finance", "bank", "payment", "insurance"),
    "Healthcare": ("health", "medical", "clinic", "pharma"),
    "E-commerce": ("e-commerce", "ecommerce", "retail", "shop"),
    "Technology": ("software", "saas", "platform", "cloud", "api", "tech"),
}
# Image/asset suffixes that EMAIL_REGEX picks up from things like "logo@2x.png".
_FAKE_EMAIL_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")


def bare_host(domain_or_url: str) -> str:
    """'https://www.stripe.com/blog' -> 'www.stripe.com'; 'stripe.com' -> 'stripe.com'."""
    value = (domain_or_url or "").strip()
    if "://" not in value:
        value = f"https://{value}"
    return urlparse(value).netloc


def fallback_company_name(domain_or_url: str) -> str:
    host = bare_host(domain_or_url).removeprefix("www.")
    return host.split(".")[0].capitalize() if host else ""


def clean_company_name(raw: str) -> str:
    """'Stripe | Payments Infrastructure' -> 'Stripe'."""
    return re.split(r"\s[|\-–]\s|\s?\|\s?", raw.strip(), maxsplit=1)[0].strip()


def guess_industry(text: str) -> str:
    text = (text or "").lower()
    for industry, keywords in INDUSTRY_KEYWORDS.items():
        if any(k in text for k in keywords):
            return industry
    return "Enterprise"


def extract_emails(text: str) -> List[str]:
    found = (e.strip(".") for e in EMAIL_REGEX.findall(text or ""))
    return dedupe(e for e in found if not e.lower().endswith(_FAKE_EMAIL_SUFFIXES))


def extract_phones(text: str) -> List[str]:
    return dedupe(p.strip() for p in PHONE_REGEX.findall(text or "") if len(re.sub(r"\D", "", p)) >= 7)


def dedupe(items: Iterable[str]) -> List[str]:
    """Order-preserving de-duplication, dropping empties."""
    return list(dict.fromkeys(i for i in items if i))


def classify_links(links: Iterable[Tuple[str, str]], domain: str) -> Dict[str, List[str]]:
    """Bucket (anchor_text, href) pairs into socials / careers / products / news."""
    host = bare_host(domain)
    buckets: Dict[str, List[str]] = {"social_links": [], **{k: [] for k in LINK_CATEGORIES}}
    for text, href in links:
        href = href.strip()
        if href.startswith("//"):
            href = f"https:{href}"
        elif href.startswith("/"):
            href = f"https://{host}{href}"
        if not href.startswith("http"):
            continue
        haystack = f"{href} {text}".lower()
        if any(s in href.lower() for s in SOCIAL_DOMAINS):
            buckets["social_links"].append(href)
        for category, keywords in LINK_CATEGORIES.items():
            if any(k in haystack for k in keywords):
                buckets[category].append(href)
    return {k: dedupe(v) for k, v in buckets.items()}


def build_profile(
    company: str,
    domain: str,
    industry: str = "Unknown",
    description: str = "",
    links: Optional[Dict[str, List[str]]] = None,
    emails: Optional[List[str]] = None,
    phones: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Assemble the canonical GTM profile schema shared by all normalizers."""
    links = links or {}
    return {
        "company": company or fallback_company_name(domain),
        "industry": industry,
        "description": description,
        "products": links.get("products", [])[: LIMITS["products"]],
        "recent_news": links.get("recent_news", [])[: LIMITS["recent_news"]],
        "social_links": links.get("social_links", []),
        "careers": links.get("careers", [])[: LIMITS["careers"]],
        "contact_information": {
            "emails": (emails or [])[: LIMITS["emails"]],
            "phones": (phones or [])[: LIMITS["phones"]],
        },
    }


class BaseNormalizer(ABC):
    """Maps a connector's raw payload onto the canonical profile (see `build_profile`)."""

    @abstractmethod
    def normalize(self, raw_data: Dict[str, Any]) -> Dict[str, Any]:
        ...
