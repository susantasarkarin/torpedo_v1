"""Login required for data-changing requests (2026-10-19 incident: an outside
scanner enrolled 817 leads via an unauthenticated POST)."""
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import auth_guard
import session_state


@pytest.fixture
def client(monkeypatch):
    async def fake_verify(request):
        if request.headers.get("Authorization") != "good-token":
            raise HTTPException(status_code=401, detail="Missing session token")
        return "admin"
    monkeypatch.setattr(session_state, "verify_session", fake_verify)
    monkeypatch.delenv("AUTH_GUARD_MODE", raising=False)
    monkeypatch.delenv("AUTH_GUARD_ENFORCE_PREFIXES", raising=False)
    monkeypatch.delenv("AUTH_GUARD_OFF", raising=False)
    app = FastAPI()
    app.add_middleware(auth_guard.AuthGuard)

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def any_route(path: str):
        return {"ok": True, "path": path}
    return TestClient(app)


@pytest.mark.parametrize("path", [
    "/api/cold-outreach/dual-fit/enroll",     # the one the scanner used
    "/gmail/emails/send", "/gmail-ws/send", "/api/v1/email-sync/send",
    "/settings/app", "/gmail-ws/config/service-account", "/api/operations/async/1/cancel",
    "/performance/clear-cache", "/api/sales-outreach/send/1",
])
def test_scanner_targets_are_refused_without_login(client, path):
    assert client.post(path).status_code == 401
    assert client.post(path, headers={"Authorization": "bad"}).status_code == 401
    assert client.post(path, headers={"Authorization": "good-token"}).status_code == 200


@pytest.mark.parametrize("path", [
    "/api/store", "/api/routing/inapp-event", "/api/panel/login", "/panel/signup",
    "/api/cold-outreach/unsubscribe/abc/one-click", "/campaigns/automation/tracking/events",
    "/api/sales-outreach/event", "/gmail/oauth/callback", "/webhooks/ses", "/login", "/api/login",
    "/api/mystery-shopping/public/new", "/api/prefetch-ip",
])
def test_public_endpoints_still_work_without_login(client, path):
    assert client.post(path).status_code == 200


# 2026-12-01: these answered without a login (security audit 2026-11-25).
@pytest.mark.parametrize("path", [
    "/api/rfq/", "/sales/accounts", "/sales/dashboard", "/vendor-leads", "/api/vendors/unified",
    "/contacts/all", "/api/cold-outreach/campaigns", "/leads", "/api/mcp/actions/1",
    "/email-campaigns/templates", "/templates/",
])
def test_admin_reads_need_login(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "good-token"}).status_code == 200


@pytest.mark.parametrize("path", [
    "/api/cold-outreach/track/open/abc", "/api/cold-outreach/track/click/abc",
    "/api/cold-outreach/unsubscribe/tok", "/campaigns/unsubscribe/c1/r1",
    "/salesforce", "/cpx/redirect", "/panel/surveys", "/",
])
def test_public_and_unrelated_reads_stay_open(client, path):
    assert client.get(path).status_code == 200


def test_writes_are_enforced_everywhere_by_default(client):
    for path in ("/api/vendors/1", "/vendor-leads", "/email-campaigns/send-bulk", "/api/mcp/actions",
                 "/templates/", "/leads/manual-contact", "/api/v1/validate/code"):
        assert client.post(path).status_code == 401, path


def test_report_mode_still_available_for_writes_only(client, monkeypatch, caplog):
    import logging
    monkeypatch.setenv("AUTH_GUARD_MODE", "report")
    with caplog.at_level(logging.WARNING, logger="auth_guard"):
        r = client.post("/api/vendors/1")
    assert r.status_code == 200
    assert any("would block POST /api/vendors/1" in m for m in caplog.messages)
    assert client.post("/api/cold-outreach/dual-fit/enroll").status_code == 401   # enforced prefix
    assert client.get("/sales/accounts").status_code == 401                         # reads always


def test_full_enforce_and_emergency_off(client, monkeypatch):
    monkeypatch.setenv("AUTH_GUARD_MODE", "enforce")
    assert client.post("/api/vendors/1").status_code == 401
    assert client.post("/api/store").status_code == 200          # public stays public
    monkeypatch.setenv("AUTH_GUARD_OFF", "true")
    assert client.post("/api/cold-outreach/dual-fit/enroll").status_code == 200


def test_panel_admin_is_not_mistaken_for_public_panel(client, monkeypatch):
    assert not auth_guard.is_public("/panel-admin/redemptions/1/hold")
    assert auth_guard.is_public("/api/panel/profile")


def test_panel_vendor_lookup_needs_internal_key(client, monkeypatch):
    monkeypatch.setenv("SFW_INTERNAL_KEY", "k-123")
    for path in ("/api/vendors", "/api/vendors/"):
        assert client.get(path).status_code == 401                                   # anyone
        assert client.get(path, headers={"X-Internal-Key": "wrong"}).status_code == 401
        assert client.get(path, headers={"X-Internal-Key": "k-123"}).status_code == 200   # the Panel
        assert client.get(path, headers={"Authorization": "good-token"}).status_code == 200  # admin page
    # the key opens only that list
    assert client.get("/api/vendors/unified", headers={"X-Internal-Key": "k-123"}).status_code == 401
    assert client.get("/api/rfq/", headers={"X-Internal-Key": "k-123"}).status_code == 401
    assert client.post("/api/vendors/", headers={"X-Internal-Key": "k-123"}).status_code == 401
    monkeypatch.setenv("SFW_INTERNAL_KEY", "")
    assert client.get("/api/vendors", headers={"X-Internal-Key": ""}).status_code == 401  # unset key opens nothing
