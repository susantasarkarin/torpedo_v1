"""
Reddit Ads: login and results for Panel > Overview, straight from the Reddit Ads API v3.

Set up on Marketing > Integrations > Reddit Ads: create an app in Reddit Ads Manager >
Business > Developer Portal with REDIRECT_PATH on this server as its redirect URI, enter its
App ID and Secret, then press Connect. Reddit sends the browser back with a one-time code,
which is exchanged here for a refresh token (read-only: scope adsread).

Days are UTC. Spend comes in millionths of the account's currency.
"""
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode, urlparse

from services import panel_ads

API = "https://ads-api.reddit.com/api/v3"
AUTHORIZE_URL = "https://www.reddit.com/api/v1/authorize"
TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
AGENT = "web:torpedo-ad-report:v1.0"
ACCOUNT = "a2_k24tyf2yclpn"       # the Panel's ad account, used until another is entered
REDIRECT_PATH = "/api/marketing/integrations/reddit_ads/callback"
MAX_PAGES = 20


def redirect_uri() -> str:
    return os.getenv("FRONTEND_URL", "https://torpedo.cogentixresearch.com").rstrip("/") + REDIRECT_PATH


def authorize_url(client_id: str, state: str) -> str:
    return f"{AUTHORIZE_URL}?" + urlencode({"client_id": client_id, "response_type": "code", "state": state,
                                            "redirect_uri": redirect_uri(), "duration": "permanent", "scope": "adsread"})


def _json(res, what: str) -> Dict[str, Any]:
    if res.status_code != 200:
        hint = ": connect Reddit again on this page" if res.status_code in (400, 401, 403) else ""
        raise RuntimeError(f"Reddit {what} failed (HTTP {res.status_code}){hint}. {str(res.text)[:120]}")
    body = res.json()
    if body.get("error"):
        raise RuntimeError(f"Reddit {what} failed ({str(body['error'])[:80]}): connect Reddit again on this page")
    return body


def token(cred: Dict[str, Any], http, **grant) -> Dict[str, Any]:
    """Exchange a one-time code or the refresh token for an access token."""
    res = http.post(TOKEN_URL, data=grant, auth=(str(cred["settings"].get("client_id") or ""), cred.get("client_secret") or ""),
                    headers={"User-Agent": AGENT}, timeout=30)
    return _json(res, "login")


def _pages(call, url: str) -> List[Dict[str, Any]]:
    """Every page of an answer; the next page's address must stay on Reddit's API (it gets our token)."""
    out: List[Dict[str, Any]] = []
    nxt: Optional[str] = url
    for _ in range(MAX_PAGES):
        body = call(nxt)
        out.append(body)
        nxt = (body.get("pagination") or {}).get("next_url")
        if not nxt:
            return out
        if urlparse(nxt)[:2] != urlparse(API)[:2]:
            raise RuntimeError("Reddit's next page points to another site")
    raise RuntimeError(f"more than {MAX_PAGES} pages of Reddit results")


def fetch(cred: Dict[str, Any], now: datetime, http, gd) -> List[Dict[str, Any]]:
    got = token(cred, http, grant_type="refresh_token", refresh_token=cred["refresh_token"])
    if got.get("refresh_token") and got["refresh_token"] != cred["refresh_token"]:      # Reddit may replace it
        from marketing import credentials
        credentials.save("reddit_ads", secrets={"refresh_token": got["refresh_token"]}, actor="reddit_refresh", gd=gd)
    headers = {"Authorization": f"Bearer {got['access_token']}", "User-Agent": AGENT}
    account = f"{API}/ad_accounts/{str(cred['settings'].get('ad_account_id') or ACCOUNT).strip()}"
    currency = _json(http.get(account, headers=headers, timeout=60), "account")["data"]["currency"]
    names = {c["id"]: c.get("name") for page in _pages(lambda u: _json(http.get(u, headers=headers, timeout=60), "campaign list"),
                                                       f"{account}/campaigns") for c in page.get("data") or []}
    start = (now - timedelta(days=panel_ads.WINDOW_DAYS - 1)).strftime("%Y-%m-%dT00:00:00Z")
    body = {"data": {"starts_at": start, "ends_at": now.strftime("%Y-%m-%dT%H:00:00Z"), "time_zone_id": "GMT",
                     "breakdowns": ["CAMPAIGN_ID", "DATE"], "fields": ["IMPRESSIONS", "CLICKS", "SPEND"]}}
    rows = []
    for page in _pages(lambda u: _json(http.post(u, json=body, headers=headers, timeout=60), "report"), f"{account}/reports"):
        for r in (page.get("data") or {}).get("metrics") or []:
            row = panel_ads.clean_row({"platform": "reddit", "date": str(r.get("date") or "")[:10], "currency": currency,
                                       "campaignId": r.get("campaign_id"), "campaign": names.get(r.get("campaign_id")),
                                       "impressions": r.get("impressions"), "clicks": r.get("clicks"), "spend": (r.get("spend") or 0) / 1e6})
            if row["impressions"] or row["clicks"] or row["spend"]:
                rows.append(row)
    return rows
