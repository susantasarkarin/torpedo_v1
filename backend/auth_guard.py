"""
Login required for every data-changing request (2026-10-19).

Found live: an outside scanner (178.63.197.160, 797 requests) called
POST /api/cold-outreach/dual-fit/enroll with no login and got 200 -- it
enrolled 817 old leads with guessed addresses, and 289 first emails went out
(51 bounced) the same morning. 425 POST/PUT/PATCH/DELETE routes carried no
login dependency at all, including sending mail from company mailboxes
(/gmail/emails/send, /gmail-ws/send, /api/v1/email-sync/send), changing app
settings and replacing the Google service account.

This middleware checks the admin session (session_state.verify_session) on
every POST/PUT/PATCH/DELETE except the public endpoints listed below, and on
GET/HEAD under READ_PROTECTED_PREFIXES.

2026-12-01: enforced everywhere by default. Six weeks of "report" mode logged
no legitimate caller without a login -- only scanners -- while a security
audit (2026-11-25) created records through /vendor-leads and /api/vendors and
reached /email-campaigns/send-bulk and /api/mcp/actions. Reads were open too:
/api/rfq (every RFQ with client emails), /sales/accounts, /sales/dashboard,
/vendor-leads and /api/vendors/unified answered without a login.

  enforce  -- (default) refused with 401 without a login;
  report   -- AUTH_GUARD_MODE=report: writes outside ENFORCED_PREFIXES are
              allowed and logged as "auth-guard: would block ...". Reads under
              READ_PROTECTED_PREFIXES are always enforced.

Settings (backend/.env):
  AUTH_GUARD_MODE              "enforce" (default) or "report"
  AUTH_GUARD_ENFORCE_PREFIXES  comma list replacing ENFORCED_PREFIXES (report mode)
  AUTH_GUARD_OFF               "true" disables the guard entirely (emergency)
"""
import logging
import os
import re
from typing import Iterable

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("auth_guard")

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
READING = {"GET", "HEAD"}

# Admin data that must not be readable without a login (Sales, Campaign,
# Vendors, CRM). Public links under these (mail tracking, unsubscribe) are in
# PUBLIC and stay open.
READ_PROTECTED_PREFIXES = (
    "/sales", "/rfq", "/vendor-leads", "/vendors", "/contacts", "/lists", "/mcp",
    "/email-campaigns", "/templates", "/leads", "/crm", "/lead-export", "/email-patterns",
    "/cold-outreach", "/sales-outreach", "/campaigns",
)

# Reads a server makes with the shared internal key instead of an admin login:
# the Panel (surveyService.getPanelVendorConfig) looks up its own vendor ID
# with GET /api/vendors?search=... and X-Internal-Key (SFW_INTERNAL_KEY, the
# key the Panel already sends to /api/panel-admin/respondents/*). This list
# was open to anyone until 2026-12-01.
INTERNAL_KEY_READS = [re.compile(p) for p in (r"^/vendors/?$",)]


def has_internal_key(request) -> bool:
    import hmac
    key = os.getenv("SFW_INTERNAL_KEY", "")
    sent = request.headers.get("x-internal-key", "")
    return bool(key and sent and hmac.compare_digest(sent, key))


def internal_key_allowed(method: str, path: str) -> bool:
    return method in READING and any(p.search(f) for f in _forms(path) for p in INTERNAL_KEY_READS)

# Endpoints that must work without an admin login: respondents, panel members
# (their own auth), vendors/clients/platforms calling back, mail links,
# login itself. Matched against the path with and without a leading "/api".
PUBLIC = [re.compile(p) for p in (
    r"^/store/?$", r"^/routing/inapp-event$", r"^/prefetch-ip",
    r"^/adpixel/", r"^/panel(/|$)", r"^/panel-join", r"^/confirm",
    r"^/webhooks?/", r"^/panel-ses", r"^/sns", r"^/cint/webhook", r"^/cint-response", r"^/cpx-response",
    r"^/cpx-postback", r"^/vendor-response", r"^/response", r"^/survey-status",
    r"^/surveycomplete", r"^/surveyterminate", r"^/surveyquotafull", r"^/surveysecurity",
    r"^/login", r"^/logout", r"^/auth/", r"^/token", r"^/register",
    r"^/cold-outreach/unsubscribe/", r"^/unsubscribe", r"^/sales-outreach/event$",
    r"^/cold-outreach/track/(open|click)/", r"^/campaigns/unsubscribe/",
    r"^/marketing/newsletter/(unsubscribe|img)/",
    r"^/campaigns/automation/tracking/", r"^/track",
    r"^/gmail/oauth/callback", r"^/mystery-shopping/public/",
    r"^/quota-view/",  # client quota page: counts only, random link (routers/survey_dashboards.py)
    r"^/ai-queue/",  # Claude Code queue: own key (X-AI-Queue-Key) checked in routers/ai_queue.py
)]

ENFORCED_PREFIXES = (
    "/cold-outreach", "/sales-outreach", "/gmail", "/gmail-ws", "/v1/email-sync", "/email-sync",
    "/settings", "/performance", "/operations", "/campaigns", "/mail/", "/inbox", "/classified-gmail",
    "/users", "/roles",
)


def _forms(path: str) -> Iterable[str]:
    yield path
    if path.startswith("/api/"):
        yield path[4:]


def is_public(path: str) -> bool:
    return any(p.search(f) for f in _forms(path) for p in PUBLIC)


def enforced_prefixes():
    raw = os.getenv("AUTH_GUARD_ENFORCE_PREFIXES")
    if raw is None:
        return ENFORCED_PREFIXES
    return tuple(x.strip() for x in raw.split(",") if x.strip())


def is_enforced(path: str) -> bool:
    if os.getenv("AUTH_GUARD_MODE", "enforce").lower() != "report":
        return True
    prefixes = enforced_prefixes()
    return any(f == p or f.startswith(p.rstrip("/") + "/") or f.startswith(p)
               for f in _forms(path) for p in prefixes)


def is_read_protected(path: str) -> bool:
    return any(f == p or f.startswith(p + "/") for f in _forms(path) for p in READ_PROTECTED_PREFIXES)


def needs_login(method: str, path: str) -> bool:
    if is_public(path):
        return False
    if method in MUTATING:
        return True
    return method in READING and is_read_protected(path)


class AuthGuard(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if (os.getenv("AUTH_GUARD_OFF", "").lower() == "true"
                or not needs_login(request.method, request.url.path)):
            return await call_next(request)
        if internal_key_allowed(request.method, request.url.path) and has_internal_key(request):
            return await call_next(request)
        from session_state import verify_session
        try:
            await verify_session(request)
            return await call_next(request)
        except HTTPException as e:
            ip = (request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "").split(",")[0]
                  or (request.client.host if request.client else ""))
            ua = (request.headers.get("user-agent") or "")[:80]
            if request.method in READING or is_enforced(request.url.path):
                logger.warning("auth-guard: refused %s %s ip=%s ua=%s (%s)", request.method,
                               request.url.path, ip, ua, e.detail)
                return JSONResponse(status_code=401, content={"detail": "Login required"})
            logger.warning("auth-guard: would block %s %s ip=%s ua=%s (%s)", request.method,
                           request.url.path, ip, ua, e.detail)
            return await call_next(request)
