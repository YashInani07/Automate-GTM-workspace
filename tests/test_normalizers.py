from app.normalizers import get_normalizer
from app.normalizers.base import bare_host, clean_company_name, extract_emails, guess_industry

HTML = """
<html><head>
  <title>Acme | Payments API</title>
  <meta name="description" content="Acme builds payment software for SaaS teams.">
</head><body>
  <a href="/pricing">Pricing</a>
  <a href="https://acme.com/blog/launch">Blog</a>
  <a href="/careers">Join us</a>
  <a href="https://www.linkedin.com/company/acme">LinkedIn</a>
  <a href="mailto:sales@acme.com?subject=hi">Email</a>
  <a href="tel:+1-415-555-0100">Call</a>
  <img src="logo@2x.png"> Contact support@acme.com
</body></html>
"""

MARKDOWN = """Title: Acme - Payments API

URL Source: https://acme.com

Markdown Content:
# Acme

Acme is a fintech platform for global payments.

[Pricing](https://acme.com/pricing) [Press](https://acme.com/news) hello@acme.com
"""


def test_website_normalizer():
    p = get_normalizer("website").normalize({"html": HTML, "domain": "https://acme.com"})
    assert p["company"] == "Acme"
    assert p["description"].startswith("Acme builds payment software")
    assert p["industry"] == "Finance"  # "payment" outranks generic "software"
    assert "https://acme.com/pricing" in p["products"]
    assert "https://acme.com/blog/launch" in p["recent_news"]
    assert "https://acme.com/careers" in p["careers"]
    assert any("linkedin.com" in s for s in p["social_links"])
    assert p["contact_information"]["emails"] == ["sales@acme.com", "support@acme.com"]
    assert "+1-415-555-0100" in p["contact_information"]["phones"]


def test_jina_normalizer():
    p = get_normalizer("jina").normalize({"markdown": MARKDOWN, "domain": "acme.com"})
    assert p["company"] == "Acme"
    assert p["description"] == "Acme is a fintech platform for global payments."
    assert p["industry"] == "Finance"
    assert p["products"] == ["https://acme.com/pricing"]
    assert p["recent_news"] == ["https://acme.com/news"]
    assert p["contact_information"]["emails"] == ["hello@acme.com"]


def test_empty_payload_falls_back_to_domain_name():
    p = get_normalizer("jina").normalize({"markdown": "", "domain": "https://www.stripe.com"})
    assert p["company"] == "Stripe"
    assert p["products"] == [] and p["contact_information"]["emails"] == []


def test_helpers():
    assert bare_host("https://www.acme.com/blog") == "www.acme.com"
    assert bare_host("acme.com") == "acme.com"
    assert clean_company_name("Stripe | Financial Infrastructure") == "Stripe"
    assert guess_industry("A modern clinic network") == "Healthcare"
    assert guess_industry("") == "Enterprise"
    assert extract_emails("icon@2x.png a@b.io") == ["a@b.io"]
