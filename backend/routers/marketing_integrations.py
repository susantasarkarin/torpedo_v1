"""Admin > Marketing > Integrations (MARKETING_PLAN working rules: "Secrets").

GET shows which credentials are set (never their values). PUT / DELETE need
the approve capability and are audit-logged. Secrets are encrypted at rest
by marketing.credentials.
"""
import hashlib
import secrets as tokens
from datetime import timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse

from app.security import require
from marketing import credentials
from marketing.schema import utcnow
from services import panel_ads_sync, reddit_ads
from session_state import verify_session

router = APIRouter(prefix="/api/marketing/integrations", tags=["Marketing"])
require_approve = require("approve")
PAGE = "/admin/marketing/integrations"
CONNECT_MINUTES = 10


@router.get("")
async def list_integrations(user: str = Depends(verify_session)) -> Dict[str, Any]:
    return credentials.status()


@router.put("/{platform}")
async def save_integration(platform: str, body: Dict[str, Any] = Body(...), user: str = Depends(require_approve)):
    try:
        return credentials.save(platform, secrets=body.get("secrets"), settings=body.get("settings"), actor=user)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except credentials.CredentialsUnavailable as e:
        raise HTTPException(503, str(e))


@router.delete("/{platform}")
async def clear_integration(platform: str, field: Optional[str] = Query(None), user: str = Depends(require_approve)):
    try:
        return credentials.clear(platform, field, actor=user)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, f"unknown secret field {e}")


@router.post("/reddit_ads/connect")
def connect_reddit(user: str = Depends(require_approve)) -> Dict[str, str]:
    """Reddit's approval page. The state ties the answer to this request: one use, 10 minutes."""
    cred = credentials.secrets("reddit_ads")
    client_id = str(cred["settings"].get("client_id") or "").strip()
    if not (client_id and cred.get("client_secret")):
        raise HTTPException(400, "Save the Reddit App ID (client ID) and client secret first")
    state = tokens.token_urlsafe(32)
    credentials._col().update_one({"_id": "reddit_ads"}, {"$set": {"connect": {
        "state": hashlib.sha256(state.encode()).hexdigest(), "by": user, "at": utcnow()}}})
    return {"url": reddit_ads.authorize_url(client_id, state)}


@router.get("/reddit_ads/callback")
def reddit_callback(state: str = Query(""), code: str = Query(""), error: str = Query("")):
    """Reddit sends the admin's browser here. No login header on a redirect: the one-time state is the proof."""
    asked = credentials._col().find_one_and_update(
        {"_id": "reddit_ads", "connect.state": hashlib.sha256(state.encode()).hexdigest(),
         "connect.at": {"$gte": utcnow() - timedelta(minutes=CONNECT_MINUTES)}}, {"$unset": {"connect": ""}})
    if not asked:
        raise HTTPException(400, "This Reddit link has expired. Press Connect again on the Integrations page.")
    cred: Dict[str, Any] = {}
    try:
        if error or not code:
            raise RuntimeError("Reddit access was not approved")
        import requests
        cred = credentials.secrets("reddit_ads")
        got = reddit_ads.token(cred, requests, grant_type="authorization_code", code=code, redirect_uri=reddit_ads.redirect_uri())
        if not got.get("refresh_token"):
            raise RuntimeError("Reddit sent no lasting access; press Connect again")
        credentials.save("reddit_ads", secrets={"refresh_token": got["refresh_token"]}, actor=asked["connect"]["by"])
    except Exception as e:
        credentials.mark("reddit_ads", ok=False, error=panel_ads_sync.hide_secrets(str(e), {**cred, "code": code}))
    return RedirectResponse(PAGE, status_code=303)
