import re
from typing import Any, Dict

from app.normalizers.base import (
    BaseNormalizer,
    build_profile,
    classify_links,
    clean_company_name,
    extract_emails,
    extract_phones,
    guess_industry,
)

MD_LINK_REGEX = re.compile(r"\[([^\]]+)\]\((https?://[^\)\s]+)\)")
_SKIP_PREFIXES = ("#", "Title:", "URL:", "URL Source:", "Published Time:", "Markdown Content:", "![", "[")


class JinaNormalizer(BaseNormalizer):
    """Parses the clean Markdown returned by the Jina Reader API."""

    def normalize(self, raw_data: Dict[str, Any]) -> Dict[str, Any]:
        markdown = raw_data.get("markdown", "")
        domain = raw_data.get("domain", "")
        if not markdown:
            return build_profile("", domain)

        company = ""
        for pattern in (r"^Title:\s+(.+)$", r"^#\s+(.+)$"):
            match = re.search(pattern, markdown, re.MULTILINE)
            if match:
                company = clean_company_name(match.group(1))
                break

        # First real prose paragraph = description.
        description = next(
            (
                p.strip()
                for p in markdown.split("\n\n")
                if p.strip() and not p.strip().startswith(_SKIP_PREFIXES)
            ),
            "",
        )

        return build_profile(
            company=company,
            domain=domain,
            industry=guess_industry(description),
            description=description,
            links=classify_links(MD_LINK_REGEX.findall(markdown), domain),
            emails=extract_emails(markdown),
            phones=extract_phones(markdown),
        )
