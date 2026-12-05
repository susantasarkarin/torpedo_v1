"""
Ad Traffic spend and results (2026-12-05, Ad Traffic stage 5).

Spend is entered by hand per day, source and (optionally) campaign -- we run CPA
campaigns and the platforms' own spend reports are the source of truth. Stored in
`ad_spend` (email_automation db), one doc per (date, source, campaign), in the
module's one reporting currency (ad_traffic_settings.currency, default INR).

Results come from url_parameters records with paidAds=True (every ad vendor, not
only "Ad Traffic"), bucketed by India day (Asia/Kolkata; ad accounts report in
local time). A visit is the first record of a routing session (re-route attempts
carry routingAttempt > 1); completes and terminates count every attempt.
"""
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

SPEND = "ad_spend"
CURRENCIES = ("INR", "USD", "GBP")
IST = timedelta(hours=5, minutes=30)
MAX_DAYS = 92
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RESULT_FIELDS = {"traffic_source": 1, "adTracking.utm_campaign": 1, "routingAttempt": 1, "status": 1,
                 "assignedSurveyId": 1, "deadEnd": 1, "createdAt": 1}
METRICS = ("visits", "blocked", "inSurvey", "completes", "terminates", "panelSignup")


def parse_day(value: Any) -> Optional[date]:
    value = str(value or "").strip()
    if not _DATE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def day_range(start: Any, end: Any, today: Optional[date] = None) -> Tuple[date, date, str]:
    """(from, to, error). Default: the last 7 India days including today."""
    today = today or (datetime.utcnow() + IST).date()
    d_to = parse_day(end) or today
    d_from = parse_day(start) or d_to - timedelta(days=6)
    if d_from > d_to:
        return d_from, d_to, "from is after to"
    if (d_to - d_from).days >= MAX_DAYS:
        return d_from, d_to, f"range is limited to {MAX_DAYS} days"
    return d_from, d_to, ""


def utc_bounds(d_from: date, d_to: date) -> Tuple[datetime, datetime]:
    """India days [from, to] as a UTC [start, end) window."""
    start = datetime.combine(d_from, datetime.min.time()) - IST
    return start, datetime.combine(d_to + timedelta(days=1), datetime.min.time()) - IST


def clean_campaign(value: Any) -> str:
    value = str(value or "").strip()[:100]
    return "" if "{{" in value else value


def clean_spend(raw: Any, sources: List[str]) -> Tuple[Optional[Dict[str, Any]], str]:
    raw = raw if isinstance(raw, dict) else {}
    day = parse_day(raw.get("date"))
    if not day:
        return None, "date must be YYYY-MM-DD"
    source = str(raw.get("source") or "").strip().lower()
    if source not in sources:
        return None, "unknown source"
    try:
        amount = round(float(raw.get("amount")), 2)
    except (TypeError, ValueError):
        return None, "amount must be a number"
    if amount < 0 or amount > 10_000_000:
        return None, "amount must be between 0 and 10,000,000"
    return {"date": day.isoformat(), "source": source, "campaign": clean_campaign(raw.get("campaign")),
            "amount": amount, "notes": str(raw.get("notes") or "")[:300]}, ""


def summarise(records: List[Dict[str, Any]], spend: List[Dict[str, Any]], by_campaign: bool) -> List[Dict[str, Any]]:
    """One row per source (or source + campaign): funnel counts, spend and unit costs."""
    rows: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def row(source: str, campaign: str) -> Dict[str, Any]:
        key = (source or "unknown", campaign if by_campaign else "")
        if key not in rows:
            rows[key] = {"source": key[0], "campaign": key[1], "spend": 0.0, **{m: 0 for m in METRICS}}
        return rows[key]

    for rec in records:
        r = row(str(rec.get("traffic_source") or ""), clean_campaign((rec.get("adTracking") or {}).get("utm_campaign")))
        status = rec.get("status")
        first = int(rec.get("routingAttempt") or 1) <= 1
        if first:
            r["visits"] += 1
            if status == "SFW_BLOCKED":
                r["blocked"] += 1
            elif rec.get("assignedSurveyId") and status != "NOT_ROUTED":
                r["inSurvey"] += 1
        if status == "COMPLETE":
            r["completes"] += 1
        elif status in ("TERMINATED", "OVERQUOTA"):
            r["terminates"] += 1
        if rec.get("deadEnd") == "panel_signup":
            r["panelSignup"] += 1
    for s in spend:
        row(s.get("source"), s.get("campaign") or "")["spend"] += float(s.get("amount") or 0)

    out = []
    for r in rows.values():
        r["spend"] = round(r["spend"], 2)
        r["costPerComplete"] = round(r["spend"] / r["completes"], 2) if r["completes"] and r["spend"] else None
        r["costPerVisit"] = round(r["spend"] / r["visits"], 2) if r["visits"] and r["spend"] else None
        r["completeRate"] = round(100 * r["completes"] / r["visits"], 1) if r["visits"] else None
        out.append(r)
    return sorted(out, key=lambda r: (-r["spend"], -r["visits"], r["source"], r["campaign"]))


def totals(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    t = {"spend": round(sum(r["spend"] for r in rows), 2), **{m: sum(r[m] for r in rows) for m in METRICS}}
    t["costPerComplete"] = round(t["spend"] / t["completes"], 2) if t["completes"] and t["spend"] else None
    t["costPerVisit"] = round(t["spend"] / t["visits"], 2) if t["visits"] and t["spend"] else None
    t["completeRate"] = round(100 * t["completes"] / t["visits"], 1) if t["visits"] else None
    return t
