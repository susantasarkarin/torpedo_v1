"""
Daily refresh of the Panel journey chart's ad results (services/panel_ads.py) from
the Supermetrics API: Quora, Facebook, Reddit and ChatGPT Ads.

The API key is entered on Marketing > Integrations > Supermetrics. Each run re-reads
the last 14 days, because platforms correct recent spend and clicks. A platform that
fails keeps its stored rows and is named in the integration's last error.

API (docs.supermetrics.com): POST /enterprise/v2/query/data/json, Bearer key;
meta.status_code says SUCCESS / RUNNING / FAILURE, data is a list of rows.
"""
import re
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from services import panel_ads

URL = "https://api.supermetrics.com/enterprise/v2/query/data/json"
WINDOW_DAYS = 14
SYNC_SECONDS = 120
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# fields, in order: date, currency, campaign id, campaign name, [destination,] impressions, clicks, spend
SOURCES: Dict[str, Dict[str, Any]] = {
    "quora": {"ds_id": "QA", "accounts": "527765583188141", "settings": {"report_type": "Campaign"},
              "fields": "date,accountCurrency,campaignId,campaignName,impressions,clicks,spend"},
    # Facebook also runs ads that do not lead to the Panel (e.g. to WhatsApp): keep only Panel destinations.
    "meta": {"ds_id": "FA", "accounts": "act_113922662499513,act_567952238752994", "settings": {}, "destination": True,
             "fields": "Date,currency,adcampaignID,adcampaign_name,destinationURL,impressions,action_link_click,cost"},
    "reddit": {"ds_id": "RDA", "accounts": "a2_k24tyf2yclpn", "settings": {"report_type": "main_report"},
               "fields": "date,currency,campaign_id,campaign_name,impressions,clicks,spend"},
    "chatgpt": {"ds_id": "CGPTA", "accounts": "adacct_6b0e4648ae1081a390fbc88deb1f0c1a", "settings": {"report_type": "campaign"},
                "fields": "date,ad_account_currency_code,campaign_id,campaign_name,impressions,clicks,spend"},
}
PANEL_DESTINATIONS = ("surveyfieldwork.com", "torpedo.cogentixresearch.com/takesurvey")


def to_rows(platform: str, data: List[List[Any]]) -> List[Dict[str, Any]]:
    """API rows -> one clean row per campaign and day. Header and all-zero rows are dropped."""
    has_destination = SOURCES[platform].get("destination", False)
    width = 8 if has_destination else 7
    by: Dict[tuple, Dict[str, Any]] = {}
    for r in data:
        if not r or not _DATE.match(str(r[0] or "")):
            continue                                                    # the header row
        if len(r) != width:
            raise ValueError(f"expected {width} columns, got {len(r)}")
        if has_destination and not any(d in str(r[4] or "") for d in PANEL_DESTINATIONS):
            continue
        row = panel_ads.clean_row({"platform": platform, "date": r[0], "currency": r[1], "campaignId": r[2], "campaign": r[3],
                                   "impressions": r[-3], "clicks": r[-2], "spend": r[-1]})
        if not (row["impressions"] or row["clicks"] or row["spend"]):
            continue
        have = by.setdefault((row["campaignId"], row["date"]), row)
        if have is not row:                                             # one campaign, several destinations
            for k in ("impressions", "clicks", "spend"):
                have[k] += row[k]
    return list(by.values())


def fetch(platform: str, key: str, start: str, end: str, post: Callable) -> List[Dict[str, Any]]:
    src = SOURCES[platform]
    body = {"ds_id": src["ds_id"], "ds_accounts": src["accounts"], "fields": src["fields"], "start_date": start, "end_date": end,
            "max_rows": 10000, "sync_timeout": SYNC_SECONDS}
    if src["settings"]:
        body["settings"] = src["settings"]
    res = post(URL, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=SYNC_SECONDS + 30)
    try:
        out = res.json()
    except ValueError:
        raise RuntimeError(f"HTTP {res.status_code}, not JSON")
    if out.get("error"):
        raise RuntimeError(f"{out['error'].get('code')}: {out['error'].get('message')}")
    state = (out.get("meta") or {}).get("status_code")
    if state != "SUCCESS":
        raise RuntimeError(f"query not finished ({state})")
    return to_rows(platform, out.get("data") or [])


def run(gd: Optional[Callable] = None, *, post: Optional[Callable] = None, now: Optional[datetime] = None,
        min_hours: float = 20) -> Dict[str, Any]:
    """Refresh every platform. Skips without a key, or when the last good run is under min_hours old."""
    if gd is None:
        from database import get_database as gd
    if post is None:
        import requests
        post = requests.post
    from marketing import credentials
    now = now or datetime.utcnow()
    doc = gd("email_automation")[credentials.COLLECTION].find_one({"_id": "supermetrics"}) or {}
    if not (doc.get("secrets") or {}).get("api_key"):
        return {"skipped": "no Supermetrics API key (Marketing > Integrations)"}
    last = doc.get("last_ok_at")
    if isinstance(last, datetime) and now - last.replace(tzinfo=None) < timedelta(hours=min_hours):
        return {"skipped": "already refreshed today"}
    key = credentials.secrets("supermetrics", gd)["api_key"]
    start, end = panel_ads.since_date(WINDOW_DAYS, now), panel_ads.since_date(1, now)
    col = gd("email_automation")[panel_ads.COLLECTION]
    rep: Dict[str, Any] = {"rows": {}, "errors": []}
    for platform in SOURCES:
        try:
            rows = fetch(platform, key, start, end, post)
            for r in rows:
                col.replace_one({k: r[k] for k in ("platform", "campaignId", "date")}, {**r, "importedAt": now}, upsert=True)
            rep["rows"][platform] = len(rows)
        except Exception as e:
            rep["errors"].append(f"{platform}: {str(e).replace(key, '***')[:150]}")
    credentials.mark("supermetrics", ok=not rep["errors"], error="; ".join(rep["errors"]) or None, gd=gd)
    return rep
