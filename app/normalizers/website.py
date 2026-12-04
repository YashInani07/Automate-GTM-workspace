from typing import Any, Dict

from bs4 import BeautifulSoup

from app.normalizers.base import (
    BaseNormalizer,
    build_profile,
    classify_links,
    clean_company_name,
    dedupe,
    extract_emails,
    extract_phones,
    guess_industry,
)


class WebsiteNormalizer(BaseNormalizer):
    """Parses raw HTML (from the `website` connector) with BeautifulSoup."""

    def normalize(self, raw_data: Dict[str, Any]) -> Dict[str, Any]:
        html = raw_data.get("html", "")
        domain = raw_data.get("domain", "")
        if not html:
            return build_profile("", domain)

        soup = BeautifulSoup(html, "html.parser")

        company = ""
        og_site = soup.find("meta", property="og:site_name")
        if og_site and og_site.get("content"):
            company = og_site["content"].strip()
        elif soup.title and soup.title.string:
            company = clean_company_name(soup.title.string)

        meta_desc = soup.find("meta", attrs={"name": "description"}) or soup.find(
            "meta", property="og:description"
        )
        description = meta_desc["content"].strip() if meta_desc and meta_desc.get("content") else ""

        keywords = soup.find("meta", attrs={"name": "keywords"})
        if keywords and keywords.get("content"):
            industry = keywords["content"].split(",")[0].strip().capitalize()
        else:
            industry = guess_industry(description)

        anchors = soup.find_all("a", href=True)
        mailto = [a["href"][7:].split("?")[0].strip() for a in anchors if a["href"].startswith("mailto:")]
        tel = [a["href"][4:].split("?")[0].strip() for a in anchors if a["href"].startswith("tel:")]
        web_links = [
            (a.get_text(" ", strip=True), a["href"])
            for a in anchors
            if not a["href"].startswith(("mailto:", "tel:"))
        ]

        body_text = soup.get_text(" ")
        return build_profile(
            company=company,
            domain=domain,
            industry=industry,
            description=description,
            links=classify_links(web_links, domain),
            emails=dedupe(extract_emails(" ".join(mailto)) + extract_emails(body_text)),
            phones=dedupe(tel + extract_phones(body_text)),
        )
