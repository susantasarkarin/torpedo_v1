"""
River sampling: the publisher business layer (2026-12-05).

Publishers send open traffic to the router link
    /takesurvey?api=false&route=1&vid=<vid>&rid=<publisher click id>
and the existing engine (services/survey_routing.py) profiles each visitor and
routes them, re-routing up to ROUTING_MAX_ATTEMPTS times after a terminate or
quota-full. This module adds what makes it a business:

* A publisher is a vendor whose vendorType is "Publisher". Its settings live on
  the vendor document under `river` (rates per country, postback, dashboard
  token, Panel offer, pause).
* `river_payouts` is the ledger: one row per complete (keyed by our RID), frozen
  at the rate agreed when the complete happened, status
  held -> approved | rejected -> paid.
* A publisher is paid only for completes the client accepts: a row stays `held`
  until its project reaches reconciliation's end (closed / invoiced), then it is
  approved, or rejected if the client rejected that RID.
* Quality: once enough completes are decided, a publisher whose client reject
  rate is above RIVER_MAX_REJECT_RATE is paused automatically.
* Visitors no survey fits are offered Panel membership with the publisher's
  Panel supplier slug, so the publisher can earn the Panel's per-recruit rate.
"""
from __future__ import annotations

import asyncio
import os
import secrets
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode, urlsplit

import httpx

PUBLISHER_TYPE = "Publisher"
LEDGER = "river_payouts"

HELD, APPROVED, REJECTED, PAID = "held", "approved", "rejected", "paid"
STATUSES = (HELD, APPROVED, REJECTED, PAID)
# Project lifecycle statuses (ops/lifecycle.py) after which the client's count is final.
RECONCILED = {"closed", "invoiced"}

DEFAULTS: Dict[str, Any] = {
    "currency": "USD",
    "defaultPayoutCents": 0,       # rate for any country without its own row
    "countryRates": [],            # [{"country": "US", "payoutCents": 150}]
    "postbackUrl": "",             # {CLICK_ID} {EVENT} {PAYOUT} {CURRENCY} {TXN_ID} substituted
    "postbackEnabled": False,
    # CPA networks bill on every postback they receive: by default only an approved
    # (client-accepted, reconciled) complete fires one, so a network never bills a
    # complete the client later rejects. "complete" / "rejected" are opt-in.
    "postbackEvents": ["approved"],
    "panelOffer": True,            # no survey fits -> Panel signup instead of the terminate URL
    "panelSlug": "",               # the publisher's Supplier slug in the Panel
    "paused": False,
    "pausedReason": "",
    "dashboardToken": "",
}
_CURRENCIES = {"USD", "INR", "GBP", "EUR", "AUD", "CAD", "SGD", "AED"}
POSTBACK_EVENTS = ("complete", APPROVED, REJECTED)
_TOKENS = ("{CLICK_ID}", "{EVENT}", "{PAYOUT}", "{CURRENCY}", "{TXN_ID}")


def max_reject_rate() -> float:
    try:
        return float(os.getenv("RIVER_MAX_REJECT_RATE", "0.25"))
    except ValueError:
        return 0.25


def min_decided() -> int:
    try:
        return max(1, int(os.getenv("RIVER_MIN_DECIDED", "20")))
    except ValueError:
        return 20


def panel_signup_url() -> str:
    return os.getenv("PANEL_SIGNUP_URL", "https://panel.surveyfieldwork.com/signup")


def public_base_url() -> str:
    return os.getenv("RIVER_PUBLIC_BASE_URL", "https://torpedo.cogentixresearch.com").rstrip("/")


# ---------------------------------------------------------------------------
# Publisher settings
# ---------------------------------------------------------------------------

def is_publisher(vendor: Optional[Dict[str, Any]]) -> bool:
    return bool(vendor) and str(vendor.get("vendorType") or "").strip().lower() == PUBLISHER_TYPE.lower()


def settings(vendor: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {**DEFAULTS, **((vendor or {}).get("river") or {})}


def norm_country(value: Any) -> str:
    value = str(value or "").strip().upper()
    return "UK" if value == "GB" else value


def rate_for(vendor: Optional[Dict[str, Any]], country: Any) -> int:
    """Payout in minor units (cents / paise) for a complete from this country."""
    s = settings(vendor)
    cc = norm_country(country)
    for row in s.get("countryRates") or []:
        if norm_country(row.get("country")) == cc:
            return int(row.get("payoutCents") or 0)
    return int(s.get("defaultPayoutCents") or 0)


def _cents(value: Any, field: str) -> Tuple[Optional[int], str]:
    try:
        cents = int(round(float(value)))
    except (TypeError, ValueError):
        return None, f"{field} must be a number"
    if cents < 0 or cents > 10_000_00:
        return None, f"{field} must be between 0 and 1,000,000"
    return cents, ""


def _valid_postback(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc) and "{CLICK_ID}" in url


def clean_settings(raw: Any, current: Optional[Dict[str, Any]] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """Validate an admin edit of a publisher's settings; unknown keys are dropped.
    Token and pause state are not editable here (rotate-token / pause endpoints)."""
    if not isinstance(raw, dict):
        return None, "settings must be an object"
    out = {**DEFAULTS, **(current or {})}

    if "currency" in raw:
        cur = str(raw.get("currency") or "").strip().upper()
        if cur not in _CURRENCIES:
            return None, f"currency must be one of {', '.join(sorted(_CURRENCIES))}"
        out["currency"] = cur
    if "defaultPayoutCents" in raw:
        cents, err = _cents(raw.get("defaultPayoutCents"), "defaultPayoutCents")
        if err:
            return None, err
        out["defaultPayoutCents"] = cents
    if "countryRates" in raw:
        rows = raw.get("countryRates") or []
        if not isinstance(rows, list):
            return None, "countryRates must be a list"
        by_country: Dict[str, int] = {}
        for row in rows:
            cc = norm_country((row or {}).get("country"))
            if len(cc) != 2 or not cc.isalpha():
                return None, f"bad country code: {row!r}"
            cents, err = _cents((row or {}).get("payoutCents"), f"payoutCents for {cc}")
            if err:
                return None, err
            by_country[cc] = cents  # last row for a country wins
        out["countryRates"] = [{"country": c, "payoutCents": v} for c, v in sorted(by_country.items())]
    if "postbackUrl" in raw:
        url = str(raw.get("postbackUrl") or "").strip()
        if url and not _valid_postback(url):
            return None, "postbackUrl must be an http(s) URL containing {CLICK_ID}"
        out["postbackUrl"] = url
    if "postbackEvents" in raw:
        events = raw.get("postbackEvents") or []
        if not isinstance(events, list) or any(e not in POSTBACK_EVENTS for e in events):
            return None, f"postbackEvents must be a list of {', '.join(POSTBACK_EVENTS)}"
        out["postbackEvents"] = [e for e in POSTBACK_EVENTS if e in events]
    if "postbackEnabled" in raw:
        out["postbackEnabled"] = bool(raw.get("postbackEnabled"))
    if out["postbackEnabled"] and not out["postbackUrl"]:
        return None, "set a postbackUrl before enabling postbacks"
    if "panelOffer" in raw:
        out["panelOffer"] = bool(raw.get("panelOffer"))
    if "panelSlug" in raw:
        slug = str(raw.get("panelSlug") or "").strip().lower()
        if slug and not all(c.isalnum() or c in "-_" for c in slug):
            return None, "panelSlug may contain only letters, digits, - and _"
        out["panelSlug"] = slug[:41]
    if not out.get("dashboardToken"):
        out["dashboardToken"] = new_token()
    return out, ""


def new_token() -> str:
    return secrets.token_hex(24)


def entry_link(vendor: Dict[str, Any]) -> str:
    """The link a publisher drops its click-id macro into (replace CLICK_ID)."""
    return f"{public_base_url()}/takesurvey?api=false&route=1&vid={quote(str(vendor.get('vid') or ''))}&rid=CLICK_ID"


def dashboard_link(vendor: Dict[str, Any]) -> str:
    token = settings(vendor).get("dashboardToken")
    return f"{public_base_url()}/api/river/p/{token}" if token else ""


def vid_values(vid: Any) -> List[Any]:
    """Traffic records carry vendorId as the raw query value (str), older ones as int."""
    s = str(vid or "").strip()
    out: List[Any] = [s]
    if s.isdigit():
        out.append(int(s))
    return out


# ---------------------------------------------------------------------------
# Panel offer
# ---------------------------------------------------------------------------

def panel_offer_url(vendor: Optional[Dict[str, Any]], record: Optional[Dict[str, Any]]) -> Optional[str]:
    """Panel signup link for a publisher visitor no survey fits, or None.
    Never for an SFW-blocked visitor (they are not panel material)."""
    if not is_publisher(vendor):
        return None
    s = settings(vendor)
    if not s.get("panelOffer") or not s.get("panelSlug"):
        return None
    if (record or {}).get("sfwBand") == "block":
        return None
    query = {"src": s["panelSlug"]}
    click_id = str((record or {}).get("respondentId") or "").strip()
    if click_id:
        query["sid"] = click_id[:100]
    base = panel_signup_url()
    return f"{base}{'&' if '?' in base else '?'}{urlencode(query)}"


# ---------------------------------------------------------------------------
# Postbacks
# ---------------------------------------------------------------------------

def postback_url(vendor: Dict[str, Any], row: Dict[str, Any], event: str) -> Optional[str]:
    s = settings(vendor)
    if not s.get("postbackEnabled") or not s.get("postbackUrl") or event not in (s.get("postbackEvents") or []):
        return None
    values = {
        "{CLICK_ID}": row.get("clickId") or "",
        "{EVENT}": event,
        "{PAYOUT}": f"{(row.get('payoutCents') or 0) / 100:.2f}" if event != REJECTED else "0.00",
        "{CURRENCY}": row.get("currency") or s.get("currency") or "USD",
        "{TXN_ID}": str(row.get("_id") or ""),
    }
    url = s["postbackUrl"]
    for token in _TOKENS:
        url = url.replace(token, quote(str(values[token]), safe=""))
    return url


async def send_postback(ledger, vendor: Dict[str, Any], row: Dict[str, Any], event: str,
                        client: Optional[httpx.AsyncClient] = None) -> Optional[str]:
    """Fire one postback and log it on the ledger row. Never raises."""
    url = postback_url(vendor, row, event)
    if not url:
        return None
    status = "failed"
    code = None
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as c:
                resp = await c.get(url)
        else:
            resp = await client.get(url)
        code = resp.status_code
        status = "sent" if 200 <= code < 300 else "failed"
    except Exception as e:  # network errors are logged, never surface to the respondent
        print(f"[warn] river postback {event} for {row.get('_id')} failed: {e}")
    try:
        await ledger.update_one({"_id": row["_id"]}, {"$push": {"postbacks": {
            "event": event, "status": status, "httpStatus": code, "at": datetime.utcnow()}}})
    except Exception as e:
        print(f"[warn] river postback log failed: {e}")
    return status


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------

_BACKGROUND: set = set()  # strong refs so fire-and-forget postbacks are not garbage-collected


async def record_complete(db, vendor: Dict[str, Any], record: Dict[str, Any],
                          client: Optional[httpx.AsyncClient] = None,
                          wait_postback: bool = False) -> Optional[Dict[str, Any]]:
    """A publisher visitor completed: add a held ledger row at today's rate (once per RID).
    The postback runs in the background unless wait_postback (tests), so a slow
    publisher endpoint never delays the respondent's redirect."""
    if not is_publisher(vendor) or not record or not record.get("_id"):
        return None
    ledger = db[LEDGER]
    rid = str(record["_id"])
    existing = await ledger.find_one({"_id": rid})
    if existing:
        return existing
    country = norm_country(record.get("countryCode") or record.get("geoIpCountry") or record.get("cfIpCountry"))
    now = datetime.utcnow()
    row = {
        "_id": rid,
        "vid": str(vendor.get("vid") or ""),
        "publisher": vendor.get("vendorName") or "",
        "clickId": str(record.get("respondentId") or ""),
        "surveyNo": str(record.get("assignedSurveyId") or (record.get("params") or {}).get("pid") or ""),
        "projectId": str(record.get("projectId") or ""),
        "routingAttempt": record.get("routingAttempt") or 1,
        "country": country,
        "payoutCents": rate_for(vendor, country),
        "currency": settings(vendor).get("currency") or "USD",
        "status": HELD,
        "completedAt": now,
        "createdAt": now,
        "history": [{"status": HELD, "at": now}],
        "postbacks": [],
    }
    await ledger.insert_one(row)
    if wait_postback:
        await send_postback(ledger, vendor, row, "complete", client)
    elif postback_url(vendor, row, "complete"):
        task = asyncio.create_task(send_postback(ledger, vendor, dict(row), "complete", client))
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)
    return row


def _project_status(project: Optional[Dict[str, Any]]) -> str:
    if not project:
        return ""
    try:
        from ops.lifecycle import legacy_status
        return legacy_status(project)
    except Exception:
        return str(project.get("lifecycle_status") or "").lower()


async def reconcile(db, projects_col, vendors_col, vid: Optional[str] = None,
                    client: Optional[httpx.AsyncClient] = None) -> Dict[str, Any]:
    """
    Decide held rows whose project is reconciled (closed / invoiced): approved, or
    rejected when the client rejected that RID. Rows of open projects stay held.
    Then re-check each touched publisher's quality.
    """
    from bson import ObjectId
    ledger = db[LEDGER]
    url_col = db["url_parameters"]
    flt: Dict[str, Any] = {"status": HELD}
    if vid:
        flt["vid"] = str(vid)
    rows = await ledger.find(flt).to_list(length=20000)
    projects: Dict[str, Optional[Dict[str, Any]]] = {}
    vendors: Dict[str, Optional[Dict[str, Any]]] = {}
    summary = {"checked": len(rows), "approved": 0, "rejected": 0, "stillHeld": 0, "paused": []}
    for row in rows:
        pid = row.get("projectId") or ""
        if pid not in projects:
            project = None
            try:
                project = await projects_col.find_one({"_id": ObjectId(pid)}) if pid else None
            except Exception:
                project = None
            if not project and row.get("surveyNo"):
                project = await projects_col.find_one({"surveyNo": row["surveyNo"], "is_deleted": {"$ne": True}})
            projects[pid] = project
        if _project_status(projects[pid]) not in RECONCILED:
            summary["stillHeld"] += 1
            continue
        try:
            rec = await url_col.find_one({"_id": ObjectId(row["_id"])})
        except Exception:
            rec = await url_col.find_one({"_id": row["_id"]})
        rejected = bool((rec or {}).get("clientRejected")) or (rec or {}).get("status") != "COMPLETE"
        new_status = REJECTED if rejected else APPROVED
        now = datetime.utcnow()
        update = {"$set": {"status": new_status, "decidedAt": now},
                  "$push": {"history": {"status": new_status, "at": now,
                                        "reason": (rec or {}).get("clientRejectReason") or ""}}}
        await ledger.update_one({"_id": row["_id"], "status": HELD}, update)
        summary[new_status] += 1
        v = row.get("vid") or ""
        if v not in vendors:
            vendors[v] = await _find_vendor(vendors_col, v)
        if vendors[v]:
            await send_postback(ledger, vendors[v], {**row, "status": new_status}, new_status, client)
    for v, vendor in vendors.items():
        if vendor and await check_quality(db, vendors_col, vendor):
            summary["paused"].append(v)
    return summary


async def _find_vendor(vendors_col, vid: Any) -> Optional[Dict[str, Any]]:
    for value in vid_values(vid):
        vendor = await vendors_col.find_one({"vid": value})
        if vendor:
            return vendor
    return None


async def mark_paid(db, vid: str, reference: str, by: str = "", up_to: Optional[datetime] = None) -> int:
    """Mark every approved row of a publisher (decided up to `up_to`) as paid."""
    ledger = db[LEDGER]
    flt: Dict[str, Any] = {"vid": str(vid), "status": APPROVED}
    rows = await ledger.find(flt).to_list(length=50000)
    now = datetime.utcnow()
    n = 0
    for row in rows:
        if up_to and row.get("decidedAt") and row["decidedAt"] > up_to:
            continue
        await ledger.update_one({"_id": row["_id"], "status": APPROVED}, {
            "$set": {"status": PAID, "paidAt": now, "paymentRef": reference[:120]},
            "$push": {"history": {"status": PAID, "at": now, "by": by, "ref": reference[:120]}}})
        n += 1
    return n


# ---------------------------------------------------------------------------
# Quality and stats
# ---------------------------------------------------------------------------

async def check_quality(db, vendors_col, vendor: Dict[str, Any]) -> bool:
    """Pause a publisher whose client reject rate is over the limit. True if paused now."""
    s = settings(vendor)
    if s.get("paused"):
        return False
    rows = await db[LEDGER].find({"vid": str(vendor.get("vid") or ""),
                                  "status": {"$in": [APPROVED, REJECTED, PAID]}}).to_list(length=50000)
    decided = len(rows)
    if decided < min_decided():
        return False
    rejected = sum(1 for r in rows if r.get("status") == REJECTED)
    rate = rejected / decided
    if rate <= max_reject_rate():
        return False
    reason = f"client reject rate {rate:.0%} on {decided} decided completes (limit {max_reject_rate():.0%})"
    await vendors_col.update_one({"_id": vendor["_id"]}, {"$set": {
        "river.paused": True, "river.pausedReason": reason, "river.pausedAt": datetime.utcnow()}})
    print(f"[warn] river publisher {vendor.get('vid')} paused: {reason}")
    return True


async def stats(db, vendor: Dict[str, Any], days: int = 30) -> Dict[str, Any]:
    """Counts and money for one publisher. Never returns respondent identifiers."""
    days = max(1, min(int(days or 30), 365))
    since = datetime.utcnow() - timedelta(days=days)
    vid = str(vendor.get("vid") or "")
    url_col = db["url_parameters"]
    visits = 0
    for value in vid_values(vid):
        # entry records only: re-route attempts copy vendorId but are the same visitor
        visits += await url_col.count_documents(
            {"vendorId": value, "createdAt": {"$gte": since}, "routingAttempt": {"$exists": False}})
    rows = await db[LEDGER].find({"vid": vid, "completedAt": {"$gte": since}}).to_list(length=50000)
    by_status = {s: {"count": 0, "cents": 0} for s in STATUSES}
    by_country: Dict[str, Dict[str, int]] = {}
    for r in rows:
        st = r.get("status") if r.get("status") in by_status else HELD
        by_status[st]["count"] += 1
        by_status[st]["cents"] += 0 if st == REJECTED else int(r.get("payoutCents") or 0)
        c = by_country.setdefault(r.get("country") or "??", {"completes": 0, "rejected": 0})
        c["completes"] += 1
        c["rejected"] += 1 if st == REJECTED else 0
    completes = len(rows)
    decided = by_status[APPROVED]["count"] + by_status[REJECTED]["count"] + by_status[PAID]["count"]
    s = settings(vendor)
    return {
        "publisher": vendor.get("vendorName") or "",
        "days": days,
        "currency": s.get("currency"),
        "visits": visits,
        "completes": completes,
        "conversionRate": round(completes / visits, 4) if visits else None,
        "byStatus": by_status,
        "rejectRate": round(by_status[REJECTED]["count"] / decided, 4) if decided else None,
        "payableCents": by_status[APPROVED]["cents"],
        "pendingCents": by_status[HELD]["cents"],
        "paidCents": by_status[PAID]["cents"],
        "byCountry": by_country,
        "paused": bool(s.get("paused")),
        "pausedReason": s.get("pausedReason") or "",
    }


# Reconciliation runs on demand and, lazily, at most once an hour from the admin list.
_LAST_RECONCILE = {"at": 0.0}


def reconcile_due(min_interval_s: int = 3600) -> bool:
    if time.time() - _LAST_RECONCILE["at"] < min_interval_s:
        return False
    _LAST_RECONCILE["at"] = time.time()
    return True
