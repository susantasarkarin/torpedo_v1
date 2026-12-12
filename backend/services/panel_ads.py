"""
Ad platform results for the Panel journey chart (owner, 2026-12-11): daily
impressions, clicks and spend per campaign whose ads land on the SurveyFieldwork
Panel, keyed to the same channel names the Panel uses for sign-ups.

Kept apart from marketing's ad_metrics_daily on purpose: that collection drives
the paid-ads rules (pause / budget suggestions); this one is reporting only.
Collection: email_automation.panel_ad_metrics, one doc per (platform, campaignId, date).
Loaded by services/panel_ads_sync.py (each platform's own API) and
scripts/import_panel_ads.py (a CSV).
"""
import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set

COLLECTION = "panel_ad_metrics"
# platform key -> channel name (Panel backend services/signupChannel.js)
CHANNELS = {"quora": "Quora", "reddit": "Reddit", "meta": "Facebook", "chatgpt": "ChatGPT", "google": "Google"}
WINDOW_DAYS = 14                  # days each refresh re-reads
PANEL_DESTINATIONS = ("surveyfieldwork.com", "torpedo.cogentixresearch.com/takesurvey")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_IST = timedelta(hours=5, minutes=30)


def clean_row(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Validated row; ValueError says what is wrong."""
    platform = str(raw.get("platform") or "").strip().lower()
    if platform not in CHANNELS:
        raise ValueError(f"unknown platform {platform!r}")
    day = str(raw.get("date") or "").strip()
    if not _DATE.match(day):
        raise ValueError(f"date must be YYYY-MM-DD, got {day!r}")
    datetime.strptime(day, "%Y-%m-%d")
    campaign_id = str(raw.get("campaignId") or "").strip()
    currency = str(raw.get("currency") or "").strip().upper()
    if not campaign_id or not re.match(r"^[A-Z]{3}$", currency):
        raise ValueError("campaignId and a 3-letter currency are required")
    numbers = {k: float(raw.get(k) or 0) for k in ("impressions", "clicks", "spend")}
    if any(v < 0 for v in numbers.values()):
        raise ValueError("numbers cannot be negative")
    return {"platform": platform, "date": day, "campaignId": campaign_id,
            "campaign": str(raw.get("campaign") or "").strip()[:200], "currency": currency,
            "impressions": int(numbers["impressions"]), "clicks": int(numbers["clicks"]), "spend": round(numbers["spend"], 4)}


def opens_panel(ad: Any) -> bool:
    """Does this ad (any JSON describing it) link to the Panel?"""
    text = json.dumps(ad or {})
    return any(d in text for d in PANEL_DESTINATIONS)


def known_campaigns(gd, platform: str) -> Set[str]:
    """Campaigns already stored as Panel campaigns (an ad made from an existing post does not show its link)."""
    return {str(c) for c in gd("email_automation")[COLLECTION].distinct("campaignId", {"platform": platform})}


def store(db, rows: List[Dict[str, Any]], now: datetime) -> None:
    """Write clean rows; a (platform, campaign, date) row is replaced, never added twice."""
    for r in rows:
        db[COLLECTION].replace_one({k: r[k] for k in ("platform", "campaignId", "date")}, {**r, "importedAt": now}, upsert=True)


def since_date(days: int, now: datetime) -> Optional[str]:
    """First India day of a `days`-long window ending today (None = all time). now is UTC."""
    return (now + _IST - timedelta(days=days - 1)).strftime("%Y-%m-%d") if days > 0 else None


def summarise(rows: List[Dict[str, Any]], rates: Dict[str, float]) -> Dict[str, Any]:
    """Totals per channel. spendInr is None when a currency has no exchange rate (never a wrong sum)."""
    by: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        c = by.setdefault(CHANNELS.get(r["platform"], r["platform"]),
                          {"impressions": 0, "clicks": 0, "spendInr": 0.0, "dataTo": "", "importedAt": None})
        c["impressions"] += r.get("impressions") or 0
        c["clicks"] += r.get("clicks") or 0
        c["dataTo"] = max(c["dataTo"], r.get("date") or "")
        at = r.get("importedAt")
        if isinstance(at, datetime):
            c["importedAt"] = max(c["importedAt"] or "", at.isoformat() + "Z")
        rate = rates.get(r.get("currency") or "")
        if not rate and r.get("spend"):
            c["spendInr"] = None
        elif c["spendInr"] is not None:
            c["spendInr"] += (r.get("spend") or 0) * (rate or 0)
    channels = [{"name": name, **c, "spendInr": None if c["spendInr"] is None else round(c["spendInr"], 2)}
                for name, c in by.items()]
    return {"channels": sorted(channels, key=lambda c: -c["clicks"])}


def load(db, days: int, rates: Dict[str, float], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Channel totals for the window, plus when the figures were last imported. Every platform is listed, also without ads."""
    start = since_date(days, now or datetime.utcnow())
    rows = list(db[COLLECTION].find({"date": {"$gte": start}} if start else {}, {"_id": 0}))
    out = summarise(rows, rates)
    have = {c["name"] for c in out["channels"]}
    out["channels"] += [{"name": name, "impressions": 0, "clicks": 0, "spendInr": 0.0, "dataTo": "", "importedAt": None}
                        for name in CHANNELS.values() if name not in have]
    latest = db[COLLECTION].find_one({}, {"importedAt": 1}, sort=[("importedAt", -1)])
    at = (latest or {}).get("importedAt")
    out["importedAt"] = at.isoformat() + "Z" if isinstance(at, datetime) else None
    return out
