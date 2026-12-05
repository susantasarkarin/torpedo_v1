"""
Ad Traffic module (2026-12-05), phase 1: sources registry, the single "Ad Traffic"
vendor and per-source entry links. Owner decisions: ONE vendor for all ad sources,
the source recorded per visit; CPA campaigns on Meta, Quora, Reddit, ChatGPT ads.

  GET  /api/ad-traffic                    vendor + every source with its effective settings and entry link
  POST /api/ad-traffic/vendor             create the Ad Traffic vendor (idempotent)
  PUT  /api/ad-traffic/sources/{key}      edit a source (stored as an override of the default)
  POST /api/ad-traffic/sources            add a new source {key, name, ...}
  GET  /api/ad-traffic/spend              spend entries in a date range       (stage 5)
  PUT  /api/ad-traffic/spend              add / replace one day's spend for a source + campaign
  DELETE /api/ad-traffic/spend/{id}       remove a spend entry
  PUT  /api/ad-traffic/currency           the module's reporting currency
  GET  /api/ad-traffic/report             funnel, spend and cost per complete by source or campaign

Registry logic: services/ad_sources.py; click attribution: services/ad_tracking.py.
"""
import os
import random
from datetime import datetime
from typing import Any, Dict, Optional

from bson import ObjectId
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from database import (COL_PROJECTS, DB_EMAIL_AUTOMATION, get_async_collection, get_async_url_parameters_collection,
                      get_async_vendors_collection)
from services import ad_report, ad_sources
from services import respondent_quality as sfw_quality
from services.ad_tracking import get_platform_config
from session_state import verify_session

router = APIRouter(prefix="/api/ad-traffic", tags=["Ad Traffic"], dependencies=[Depends(verify_session)])

SETTINGS = "ad_traffic_settings"
VENDOR_NAME = "Ad Traffic"
NO_STORE = {"Cache-Control": "no-store"}


def public_base_url() -> str:
    return os.getenv("FRONTEND_URL", "https://torpedo.cogentixresearch.com").rstrip("/")


def _db():
    return get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).database


async def _vendor() -> Optional[Dict[str, Any]]:
    settings = await _db()[SETTINGS].find_one({"_id": "settings"}) or {}
    vid = settings.get("vendorVid")
    if not vid:
        return None
    return await get_async_vendors_collection().find_one({"vid": vid})


def entry_link(vid: str, key: str, spec: Dict[str, Any]) -> str:
    """The URL to paste into the ad. The platform appends its own click id (fbclid, qclid, rdt_cid...)."""
    link = f"{public_base_url()}/takesurvey?api=false&route=1&vid={quote(str(vid))}&utm_source={quote(key)}"
    extra = (spec.get("linkParams") or "").strip().lstrip("?&")
    return f"{link}&{extra}" if extra else link


def _effective(key: str, spec: Dict[str, Any], vid: Optional[str]) -> Dict[str, Any]:
    config = get_platform_config(key)
    if spec.get("pixelId"):
        pixel_from = "admin"
    elif spec.get("pixelIdEnv") and os.getenv(spec["pixelIdEnv"]):
        pixel_from = "server setting"
    elif spec.get("pixelIdDefault"):
        pixel_from = "default"
    else:
        pixel_from = ""
    ptype = spec.get("pixelType") or "none"
    return {
        "key": key,
        "name": spec.get("name") or key,
        "custom": bool(spec.get("custom")),
        "enabled": spec.get("enabled") if spec.get("enabled") is not None else None,
        "pixelType": ptype,
        "pixelId": spec.get("pixelId") or "",
        "effectivePixelId": (config or {}).get("pixel_id") or "",
        "pixelFrom": pixel_from,
        "pixelActive": bool(config),
        "hasBrowserLoader": bool(ad_sources.PIXEL_TYPES.get(ptype, {}).get("loader")),
        "clickIdParams": spec.get("clickIdParams") or [],
        "utmAliases": spec.get("utmAliases") or [],
        "linkParams": spec.get("linkParams") or "",
        "notes": spec.get("notes") or "",
        "entryLink": entry_link(vid, key, spec) if vid else "",
    }


@router.get("")
async def overview():
    await ad_sources.refresh(_db(), force=True)
    vendor = await _vendor()
    vid = str(vendor.get("vid")) if vendor else None
    sources = [_effective(k, s, vid) for k, s in ad_sources.all_sources().items()]
    return JSONResponse({
        "vendor": {"vid": vid, "vendorName": vendor.get("vendorName"), "status": vendor.get("status")} if vendor else None,
        "sources": sources,
        "pixelTypes": list(ad_sources.PIXEL_TYPES.keys()),
        # Stage 2: what turns an ad visitor away (services/respondent_quality.py)
        "fraudGate": {
            "scoring": sfw_quality.is_enabled(),
            "flags": sorted(sfw_quality.ad_enforce_flags()
                            | (sfw_quality.enforce_flags() if sfw_quality.is_enforced() else set())),
            "ipIntel": bool((os.getenv("IPQS_API_KEY") or "").strip()),
        },
    }, headers=NO_STORE)


async def _new_vid(vendors_col) -> str:
    for _ in range(50):
        vid = str(random.randint(1000, 9999))
        if not await vendors_col.find_one({"vid": vid}) and not await vendors_col.find_one({"vid": int(vid)}):
            return vid
    raise HTTPException(status_code=500, detail="Could not allocate a vendor id")


@router.post("/vendor")
async def ensure_vendor():
    """Create the single Ad Traffic vendor, or return it if it exists."""
    existing = await _vendor()
    if existing:
        return {"vid": str(existing["vid"]), "created": False}
    vendors_col = get_async_vendors_collection()
    vid = await _new_vid(vendors_col)
    now = datetime.utcnow()
    await vendors_col.insert_one({
        "vid": vid,
        "vendorName": VENDOR_NAME,
        "vendorEmail": "",
        # Ad clicks carry no vendor respondent id; the landing page mints one (rid).
        "vendorVariable": "rid",
        "vendorType": "Paid Ads",
        "adPlatform": "multi",
        "status": "Active",
        # Complete -> thank-you page, which fires the source's conversion pixel.
        "completeRD": [f"{public_base_url()}/adpixel?rid="],
        "terminateRD": [],
        "quotaFullRD": [],
        "adTrafficModule": True,
        "createdAt": now,
    })
    await _db()[SETTINGS].update_one({"_id": "settings"}, {"$set": {"vendorVid": vid, "updatedAt": now}}, upsert=True)
    return {"vid": vid, "created": True}


async def _save(key: str, fields: Dict[str, Any], username: str) -> Dict[str, Any]:
    err = ad_sources.conflicts(key, fields)
    if err:
        raise HTTPException(status_code=400, detail=err)
    await _db()[ad_sources.COLLECTION].update_one(
        {"key": key}, {"$set": {**fields, "key": key, "updatedAt": datetime.utcnow(), "updatedBy": username}},
        upsert=True)
    await ad_sources.refresh(_db(), force=True)
    vendor = await _vendor()
    return _effective(key, ad_sources.get(key), str(vendor["vid"]) if vendor else None)


@router.put("/sources/{key}")
async def update_source(key: str, body: Dict[str, Any] = Body(...), username: str = Depends(verify_session)):
    await ad_sources.refresh(_db(), force=True)
    existing = ad_sources.get(key)
    if not existing:
        raise HTTPException(status_code=404, detail="Unknown source")
    fields, err = ad_sources.clean_source(body, key, existing)
    if err:
        raise HTTPException(status_code=400, detail=err)
    return await _save(key, fields, str(username or ""))


@router.post("/sources")
async def add_source(body: Dict[str, Any] = Body(...), username: str = Depends(verify_session)):
    await ad_sources.refresh(_db(), force=True)
    key = str(body.get("key") or "").strip().lower()
    if ad_sources.get(key):
        raise HTTPException(status_code=400, detail="A source with this key exists")
    if not str(body.get("name") or "").strip():
        raise HTTPException(status_code=400, detail="name is required")
    fields, err = ad_sources.clean_source({"pixelType": "none", "enabled": True, **body}, key)
    if err:
        raise HTTPException(status_code=400, detail=err)
    return await _save(key, fields, str(username or ""))


# ---------------------------------------------------------------------------
# Stage 5: manual spend and the cost-per-complete report (services/ad_report.py)
# ---------------------------------------------------------------------------

async def _currency() -> str:
    settings = await _db()[SETTINGS].find_one({"_id": "settings"}) or {}
    return settings.get("currency") if settings.get("currency") in ad_report.CURRENCIES else "INR"


def _range(start: Optional[str], end: Optional[str]):
    d_from, d_to, err = ad_report.day_range(start, end)
    if err:
        raise HTTPException(status_code=400, detail=err)
    return d_from, d_to


async def _spend_in(d_from, d_to):
    docs = await _db()[ad_report.SPEND].find(
        {"date": {"$gte": d_from.isoformat(), "$lte": d_to.isoformat()}}).to_list(length=5000)
    return sorted(docs, key=lambda d: (d.get("date", ""), d.get("source", ""), d.get("campaign", "")), reverse=True)


def _spend_out(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": str(doc["_id"]), "date": doc.get("date"), "source": doc.get("source"),
            "campaign": doc.get("campaign") or "", "amount": doc.get("amount"), "notes": doc.get("notes") or ""}


@router.get("/spend")
async def list_spend(start: Optional[str] = Query(None, alias="from"), end: Optional[str] = Query(None, alias="to")):
    d_from, d_to = _range(start, end)
    docs = await _spend_in(d_from, d_to)
    return JSONResponse({"currency": await _currency(), "entries": [_spend_out(d) for d in docs]}, headers=NO_STORE)


@router.put("/spend")
async def put_spend(body: Dict[str, Any] = Body(...), username: str = Depends(verify_session)):
    await ad_sources.refresh(_db())
    fields, err = ad_report.clean_spend(body, ad_sources.keys())
    if err:
        raise HTTPException(status_code=400, detail=err)
    key = {"date": fields["date"], "source": fields["source"], "campaign": fields["campaign"]}
    await _db()[ad_report.SPEND].update_one(
        key, {"$set": {**fields, "currency": await _currency(), "updatedAt": datetime.utcnow(),
                       "updatedBy": str(username or "")}}, upsert=True)
    return _spend_out(await _db()[ad_report.SPEND].find_one(key))


@router.delete("/spend/{entry_id}")
async def delete_spend(entry_id: str):
    if not ObjectId.is_valid(entry_id):
        raise HTTPException(status_code=404, detail="Unknown entry")
    await _db()[ad_report.SPEND].delete_one({"_id": ObjectId(entry_id)})
    return {"ok": True}


@router.put("/currency")
async def put_currency(body: Dict[str, Any] = Body(...)):
    currency = str(body.get("currency") or "").upper()
    if currency not in ad_report.CURRENCIES:
        raise HTTPException(status_code=400, detail=f"currency must be one of {', '.join(ad_report.CURRENCIES)}")
    await _db()[SETTINGS].update_one({"_id": "settings"}, {"$set": {"currency": currency}}, upsert=True)
    return {"currency": currency}


_index_ready = False


async def _ensure_index(col) -> None:
    """Partial index so the report reads only ad records (url_parameters holds ~800k docs)."""
    global _index_ready
    if _index_ready:
        return
    try:
        await col.create_index([("createdAt", 1)], name="paid_ads_created",
                               partialFilterExpression={"paidAds": True})
    except Exception as e:
        print(f"[warn] paid_ads_created index not created: {e}")
    _index_ready = True


@router.get("/report")
async def report(start: Optional[str] = Query(None, alias="from"), end: Optional[str] = Query(None, alias="to"),
                 group: str = Query("source")):
    d_from, d_to = _range(start, end)
    lo, hi = ad_report.utc_bounds(d_from, d_to)
    col = get_async_url_parameters_collection()
    await _ensure_index(col)
    records = await col.find({"paidAds": True, "createdAt": {"$gte": lo, "$lt": hi}},
                             ad_report.RESULT_FIELDS).to_list(length=200000)
    rows = ad_report.summarise(records, await _spend_in(d_from, d_to), by_campaign=group == "campaign")
    return JSONResponse({"from": d_from.isoformat(), "to": d_to.isoformat(), "group": group,
                         "currency": await _currency(), "rows": rows, "totals": ad_report.totals(rows)},
                        headers=NO_STORE)
