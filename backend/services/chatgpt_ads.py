"""
ChatGPT Ads results for the Panel journey chart, straight from OpenAI's Ads API.

The key is created in ChatGPT Ads Manager > Settings (one key per ad account) and entered
on Marketing > Integrations > ChatGPT Ads. OpenAI finalises spend later than impressions
and clicks, so today's spend can be low. Run by services/panel_ads_sync.py.

API (developers.openai.com/ads): GET /v1/ad_account/insights, Bearer key; one row per
campaign and day, days in the ad account's timezone, spend in the account's currency.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from services import panel_ads

URL = "https://api.ads.openai.com/v1"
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


def fetch(cred: Dict[str, Any], now: datetime, http, gd) -> List[Dict[str, Any]]:
    """One clean row per campaign and day for the last 14 days."""
    key, get = cred["api_key"], http.get
    account = _get(get, key, "ad_account")
    today = _today(account.get("timezone"), now)
    span = {"type": "date_range", "since": (today - timedelta(days=panel_ads.WINDOW_DAYS - 1)).strftime("%Y-%m-%d"), "until": today.strftime("%Y-%m-%d")}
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

