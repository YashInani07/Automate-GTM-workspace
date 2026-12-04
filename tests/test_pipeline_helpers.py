from types import SimpleNamespace

from app.services.pipeline import build_source_urls, merge_profiles, pick_recipient


def _profile(products=(), emails=()):
    return {"products": list(products), "contact_information": {"emails": list(emails), "phones": []}}


def test_merge_profiles_dedupes_and_keeps_order():
    merged = merge_profiles(_profile(["a", "b"], ["x@a.com"]), _profile(["b", "c"], ["x@a.com", "y@a.com"]))
    assert merged["products"] == ["a", "b", "c"]
    assert merged["contact_information"]["emails"] == ["x@a.com", "y@a.com"]


def test_pick_recipient_priority():
    company = SimpleNamespace(contact_email=None)
    assert pick_recipient(_profile(emails=["s@a.com"]), company, "o@a.com") == "o@a.com"
    assert pick_recipient(_profile(emails=["s@a.com"]), company) == "s@a.com"
    company.contact_email = "c@a.com"
    assert pick_recipient(_profile(emails=["s@a.com"]), company) == "c@a.com"


def test_build_source_urls():
    company = SimpleNamespace(domain="acme.com")
    urls = build_source_urls(company, ["https://acme.com/blog"], [" https://acme.com/blog ", "", "https://x.com"])
    assert urls == ["https://acme.com", "https://acme.com/blog", "https://x.com"]
