"""
Ad Traffic module (2026-12-05), phase 1: sources registry, the single "Ad Traffic"
vendor and per-source entry links. Owner decisions: ONE vendor for all ad sources,
the source recorded per visit; CPA campaigns on Meta, Quora, Reddit, ChatGPT ads.

  GET  /api/ad-traffic                    vendor + every source with its effective settings and entry link
  POST /api/ad-traffic/vendor             create the Ad Traffic vendor (idempotent)
  PUT  /api/ad-traffic/sources/{key}      edit a source (stored as an override of the default)
  POST /api/ad-traffic/sources            add a new source {key, name, ...}

Registry logic: services/ad_sources.py; click attribution: services/ad_tracking.py.
"""
import os
import random
from datetime import datetime
from typing import Any, Dict, Optional
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse

from database import COL_PROJECTS, DB_EMAIL_AUTOMATION, get_async_collection, get_async_vendors_collection
from services import ad_sources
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
