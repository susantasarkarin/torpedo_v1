"""
ChatGPT Ads results for the Panel journey chart, straight from OpenAI's Ads API.

The key is created in ChatGPT Ads Manager > Settings (one key per ad account) and entered
on Marketing > Integrations > ChatGPT Ads. Each run re-reads the last 14 days, because
OpenAI finalises spend later than impressions and clicks. A failed run keeps the stored
rows and shows its reason on the Integrations page.

API (developers.openai.com/ads): GET /v1/ad_account/insights, Bearer key; one row per
campaign and day, days in the ad account's timezone, spend in the account's currency.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from services import panel_ads

URL = "https://api.ads.openai.com/v1"
PLATFORM = "chatgpt_ads"          # integration name; rows are stored as platform "chatgpt"
WINDOW_DAYS = 14
MAX_PAGES = 20
FIELDS = ("campaign_id", "campaign_name", "readable_time", "impressions", "clicks", "spend")


def _get(get: Callable, key: str, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    res = get(f"{URL}/{path}", params=params or {}, headers={"Authorization": f"Bearer {key}"}, timeout=60)
    if res.status_code in (401, 403):
        raise RuntimeError(f"OpenAI refused the key (HTTP {res.status_code}): create a new one in ChatGPT Ads Manager > Settings")
    if res.status_code != 200:
        raise RuntimeError(f"HTTP {res.status_code}: {str(res.text)[:150]}")
    try:
        return res.json()
    except ValueError:
        raise RuntimeError("the answer was not JSON")


def _today(tz: Optional[str], now: datetime) -> datetime:
    """Today in the ad account's timezone (OpenAI refuses dates in the future). now is UTC."""
    from zoneinfo import ZoneInfo
    try:
        zone = ZoneInfo(tz or "UTC")
    except Exception:
        zone = timezone.utc
    return now.replace(tzinfo=timezone.utc).astimezone(zone)


def fetch(key: str, now: datetime, get: Callable) -> List[Dict[str, Any]]:
    """One clean row per campaign and day for the last WINDOW_DAYS days."""
    account = _get(get, key, "ad_account")
    today = _today(account.get("timezone"), now)
    span = {"type": "date_range", "since": (today - timedelta(days=WINDOW_DAYS - 1)).strftime("%Y-%m-%d"), "until": today.strftime("%Y-%m-%d")}
    params = {"aggregation_level": "campaign", "time_granularity": "daily", "time_ranges[]": json.dumps(span),
              "fields[]": list(FIELDS), "limit": 2000}
    rows: List[Dict[str, Any]] = []
    for _ in range(MAX_PAGES):
        page = _get(get, key, "ad_account/insights", params)
        for r in page.get("data") or []:
            row = panel_ads.clean_row({"platform": "chatgpt", "date": str(r.get("readable_time") or "")[:10], "currency": account.get("currency_code"),
                                       "campaignId": r.get("campaign_id"), "campaign": r.get("campaign_name"),
                                       "impressions": r.get("impressions"), "clicks": r.get("clicks"), "spend": r.get("spend")})
            if row["impressions"] or row["clicks"] or row["spend"]:
                rows.append(row)
        if not page.get("has_more"):
            return rows
        params = {**params, "after": page["last_id"]}
    raise RuntimeError(f"more than {MAX_PAGES} pages of results")


def run(gd: Optional[Callable] = None, *, get: Optional[Callable] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Refresh the stored ChatGPT rows. Skips without a key."""
    if gd is None:
        from database import get_database as gd
    if get is None:
        import requests
        get = requests.get
    from marketing import credentials
    now = now or datetime.utcnow()
    doc = gd("email_automation")[credentials.COLLECTION].find_one({"_id": PLATFORM}) or {}
    if not (doc.get("secrets") or {}).get("api_key"):
        return {"skipped": "no ChatGPT Ads key (Marketing > Integrations)"}
    key = credentials.secrets(PLATFORM, gd)["api_key"]
    try:
        rows = fetch(key, now, get)
        panel_ads.store(gd("email_automation"), rows, now)
    except Exception as e:
        error = str(e).replace(key, "***")[:250]
        credentials.mark(PLATFORM, ok=False, error=error, gd=gd)
        return {"error": error}
    credentials.mark(PLATFORM, ok=True, gd=gd)
    return {"rows": len(rows)}
