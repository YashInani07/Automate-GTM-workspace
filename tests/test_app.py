from fastapi.testclient import TestClient

from app.connectors.registry import registry
from app.crm.registry import crm_registry
from app.main import app


def test_plugins_auto_discovered():
    assert set(registry.list_connectors()) == {"jina", "website"}
    assert crm_registry.list_crms() == ["webhook"]


def test_routes_registered():
    paths = set(app.openapi()["paths"])
    assert "/api/v1/companies/{company_id}/enrich" in paths
    assert "/api/v1/companies/{company_id}/send-draft" in paths
    assert "/api/v1/messages/{message_id}/send" in paths


def test_ui_served():
    resp = TestClient(app).get("/")
    assert resp.status_code == 200 and "<html" in resp.text.lower()
