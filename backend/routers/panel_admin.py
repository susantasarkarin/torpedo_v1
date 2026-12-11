"""
PANEL ADMIN ROUTER
Admin endpoints for managing the survey panel module.

Endpoints:
- GET /panel-admin/stats/ - Aggregate panel statistics
- GET /panel-admin/panelists/ - List all panelists with pagination/search
- POST /panel-admin/panelists/upload-csv - Bulk upload panelists from CSV
- GET /panel-admin/rewards/ - List all reward transactions
- GET /panel-admin/rewards/redemptions - Pending redemption requests
"""

import asyncio
import os
import logging
import csv
import json
import io
import re
import time
from datetime import datetime
from typing import Optional, List, Dict, Any
from fastapi.responses import Response
from fastapi import APIRouter, HTTPException, Request, Query, Body
from pymongo import MongoClient, UpdateOne
from pymongo.errors import BulkWriteError
from bson import ObjectId
from urllib.request import Request as UrlRequest, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlparse

# Shared MongoDB serialization (ObjectId/datetime -> JSON) — consolidated
# from per-router copies into backend/utils.py.
def _get_pooled_client():
    """The process-wide pooled MongoClient (backend/database.py)."""
    from database import get_client
    return get_client()


from utils import serialize_doc, serialize_docs

logger = logging.getLogger(__name__)

# ============== CONFIGURATION ==============

# Shared pooled client (TOR-12): this module built its own
# MongoClient at import time. 101 modules did, each with a pool of
# up to 100 connections on a 2 GB box shared with mongod.
client = _get_pooled_client()

# campaign_platform DB (panelists, rewards)
cp_db = client["campaign_platform"]
panelists_collection = cp_db["panelists"]
rewards_collection = cp_db["panel_rewards"]
invitation_log_collection = cp_db["panel_invitation_log"]
suppression_collection = cp_db["panel_email_suppression"]

# email is the dedupe key for bulk CSV upserts — without this index every
# upsert filter collection-scans and large uploads take minutes (HTTP 524)
try:
    panelists_collection.create_index("email", unique=True)
except Exception as _idx_err:  # pragma: no cover
    logger.warning(f"panelists email index creation failed: {_idx_err}")

# traffic_flow_db (traffic records from parsing page)
tf_db = client["traffic_flow_db"]
traffic_collection = tf_db["url_parameters"]

# ============== ROUTER ==============

router = APIRouter(prefix="/panel-admin", tags=["Panel Admin"])


# ============== HELPERS ==============

def verify_admin_session(request: Request):
    """Verify admin session from Authorization header (a real signed login
    session, not just any header value). Returns the verified username."""
    from session_state import verify_session_sync
    return verify_session_sync(request)


# Country values arrive as codes from some sources and names from others
# ("IN" / "India", "UK" / "GB" / "United Kingdom"). Everything shown in the
# panel admin uses one ISO code; filters accept the code and match every alias.
_COUNTRY_ALIASES = {
    "IN": ["IN", "India"], "US": ["US", "USA", "United States", "United States of America"],
    "GB": ["GB", "UK", "United Kingdom", "Great Britain", "England"], "AU": ["AU", "Australia"],
    "CA": ["CA", "Canada"], "FR": ["FR", "France"], "ES": ["ES", "Spain"], "DE": ["DE", "Germany"],
    "SG": ["SG", "Singapore"], "NG": ["NG", "Nigeria"], "AE": ["AE", "UAE", "United Arab Emirates"],
}
_COUNTRY_LOOKUP = {alias.lower(): code for code, aliases in _COUNTRY_ALIASES.items() for alias in aliases}


def _country_code(value) -> str:
    raw = str(value or "").strip()
    if not raw or raw.upper() in ("XX", "UNKNOWN", "OTHER", "??"):
        return "Unknown"
    return _COUNTRY_LOOKUP.get(raw.lower(), raw.upper() if len(raw) == 2 else raw)


def _country_filter(value):
    code = _country_code(value)
    aliases = _COUNTRY_ALIASES.get(code)
    return {"$in": aliases} if aliases else _exact_or_regex(value)


def _extract_first_list_payload(payload: Any) -> List[Dict[str, Any]]:
    """Extract first list of dicts from a JSON payload."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]

    if isinstance(payload, dict):
        for key in ["panelists", "users", "results", "data", "items"]:
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]

        for value in payload.values():
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]

    return []


def _split_name(full_name: str) -> Dict[str, str]:
    """Split a full name into first and last name."""
    name = (full_name or "").strip()
    if not name:
        return {"first_name": "", "last_name": ""}

    parts = name.split()
    if len(parts) == 1:
        return {"first_name": parts[0], "last_name": ""}

    return {"first_name": parts[0], "last_name": " ".join(parts[1:])}


def _normalize_panelist_row(row: Dict[str, Any], source: str) -> Optional[Dict[str, Any]]:
    """Normalize external row to panelist schema."""
    email = str(
        row.get("email")
        or row.get("Email")
        or row.get("mail")
        or row.get("Mail")
        or ""
    ).strip().lower()

    if not email:
        return None

    first_name = str(
        row.get("first_name")
        or row.get("First Name")
        or row.get("firstName")
        or row.get("firstname")
        or ""
    ).strip()
    last_name = str(
        row.get("last_name")
        or row.get("Last Name")
        or row.get("lastName")
        or row.get("lastname")
        or ""
    ).strip()

    if not first_name and not last_name:
        full_name = str(
            row.get("name")
            or row.get("full_name")
            or row.get("fullName")
            or ""
        )
        split = _split_name(full_name)
        first_name = split["first_name"]
        last_name = split["last_name"]

    country = str(
        row.get("country")
        or row.get("Country")
        or row.get("countryCode")
        or row.get("country_code")
        or ""
    ).strip()
    language = str(
        row.get("language")
        or row.get("Language")
        or row.get("locale")
        or "English"
    ).strip() or "English"

    return {
        "first_name": first_name,
        "last_name": last_name,
        "email": email,
        "country": country,
        "language": language,
        "status": "active",
        "rewards_balance": 0.0,
        "email_verified": False,
        "source": source,
        "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow(),
    }


def _upsert_panelists(rows: List[Dict[str, Any]], source: str) -> Dict[str, Any]:
    """
    Insert normalized panelists while skipping duplicates and invalid rows.

    Uses batched bulk upserts ($setOnInsert keyed on email) instead of a
    find_one+insert_one pair per row — large CSV uploads (~90K rows) were
    taking minutes and timing out at the proxy (HTTP 524); bulk writes
    complete in seconds.
    """
    skipped = 0
    errors: List[str] = []

    # Normalize and dedupe in-memory first (last duplicate in file wins skip)
    docs_by_email: Dict[str, Dict[str, Any]] = {}
    for i, row in enumerate(rows):
        try:
            doc = _normalize_panelist_row(row, source=source)
            if not doc:
                skipped += 1
                continue
            if doc["email"] in docs_by_email:
                skipped += 1
                continue
            docs_by_email[doc["email"]] = doc
        except Exception as e:
            errors.append(f"Row {i + 1}: {str(e)}")

    inserted = 0
    docs = list(docs_by_email.values())
    batch_size = 5000
    for start in range(0, len(docs), batch_size):
        batch = docs[start:start + batch_size]
        ops = [
            UpdateOne({"email": d["email"]}, {"$setOnInsert": d}, upsert=True)
            for d in batch
        ]
        try:
            res = panelists_collection.bulk_write(ops, ordered=False)
            inserted += res.upserted_count
            skipped += len(batch) - res.upserted_count
        except BulkWriteError as e:
            details = e.details or {}
            inserted += int(details.get("nUpserted", 0))
            skipped += len(batch) - int(details.get("nUpserted", 0))
            for err in (details.get("writeErrors") or [])[:3]:
                errors.append(f"Bulk write: {err.get('errmsg', 'unknown error')}")

    return {
        "inserted": inserted,
        "skipped": skipped,
        "errors": errors[:10],
    }


def _parse_csv_text(csv_text: str) -> List[Dict[str, Any]]:
    """Parse CSV text into a list of dict rows."""
    csv_io = io.StringIO(csv_text)
    reader = csv.DictReader(csv_io)
    return [dict(row) for row in reader if row]


def _fetch_link_data(url: str, request_headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Fetch remote CSV or JSON payload from URL."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise HTTPException(status_code=400, detail="Only http/https URLs are allowed")

    headers = {"User-Agent": "CampaignPanelImporter/1.0"}
    if request_headers:
        headers.update({str(k): str(v) for k, v in request_headers.items()})

    req = UrlRequest(url, headers=headers)
    try:
        with urlopen(req, timeout=20) as resp:
            content_type = (resp.headers.get("Content-Type") or "").lower()
            body = resp.read()
    except HTTPError as e:
        raise HTTPException(status_code=400, detail=f"Failed to fetch link: HTTP {e.code}")
    except URLError as e:
        raise HTTPException(status_code=400, detail=f"Failed to fetch link: {e.reason}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch link: {str(e)}")

    text = body.decode("utf-8-sig", errors="replace")
    return {"text": text, "content_type": content_type}


def _panel_lead_base_stages(search: Optional[str] = None, country: Optional[str] = None) -> List[Dict[str, Any]]:
    """Build aggregation stages for parsing-page leads with normalized emails."""
    match_query: Dict[str, Any] = {
        "email": {"$exists": True, "$type": "string", "$ne": ""},
    }

    if country:
        match_query["countryCode"] = {"$regex": f"^{country}$", "$options": "i"}

    if search:
        match_query["$or"] = [
            {"email": {"$regex": search, "$options": "i"}},
            {"respondentId": {"$regex": search, "$options": "i"}},
            {"vendorId": {"$regex": search, "$options": "i"}},
            {"countryCode": {"$regex": search, "$options": "i"}},
        ]

    return [
        {"$match": match_query},
        {
            "$addFields": {
                "normalizedEmail": {
                    "$toLower": {
                        "$trim": {"input": "$email"}
                    }
                },
                "normalizedCountryCode": {
                    "$toUpper": {
                        "$trim": {"input": {"$ifNull": ["$countryCode", ""]}}
                    }
                },
            }
        },
        {"$match": {"normalizedEmail": {"$ne": ""}}},
    ]


def _panel_lead_group_stages() -> List[Dict[str, Any]]:
    """Deduplicate parsing-page leads by normalized email, keeping the newest record."""
    return [
        {"$sort": {"createdAt": -1, "_id": -1}},
        {
            "$group": {
                "_id": "$normalizedEmail",
                "doc": {"$first": "$$ROOT"},
            }
        },
        {"$replaceRoot": {"newRoot": "$doc"}},
        {"$set": {"email": "$normalizedEmail", "countryCode": "$normalizedCountryCode"}},
        {
            "$project": {
                "normalizedEmail": 0,
                "normalizedCountryCode": 0,
            }
        },
    ]


# Cache expensive total-row counts so they aren't recomputed on every page.
# Paging through 190K panelists re-ran count_documents on each click, which
# dominated the request; the total only has to be fresh enough to size the
# pager.
_lead_total_cache: Dict[str, Any] = {}
_LEAD_TOTAL_TTL = 900  # seconds; kept warm by _start_cache_warmer below


def _cached_lead_total(cache_key: str, compute):
    now = time.time()
    hit = _lead_total_cache.get(cache_key)
    if hit and (now - hit[0]) < _LEAD_TOTAL_TTL:
        return hit[1]
    total = compute()
    _lead_total_cache[cache_key] = (now, total)
    return total


def _exact_or_regex(value: str) -> Any:
    """Match `value` exactly when it is a plain token, else fall back to regex.

    The country and status filters used an anchored case-insensitive regex,
    which no index can serve — every filtered page did a full collection scan.
    Both filter values come from the collection's own distinct list, so an
    exact match is equivalent for real data and index-eligible. Anything
    containing regex metacharacters keeps the old case-insensitive behaviour.
    """
    if value and re.fullmatch(r"[A-Za-z0-9 _\-\.]+", value):
        return value
    return {"$regex": f"^{re.escape(value)}$", "$options": "i"}


def _build_panelist_query(
    search: Optional[str] = None,
    country: Optional[str] = None,
    status: Optional[str] = None,
) -> Dict[str, Any]:
    """Shared filter builder for the two panelist listing endpoints."""
    conditions: List[Dict[str, Any]] = []

    if search:
        conditions.append({
            "$or": [
                {"first_name": {"$regex": search, "$options": "i"}},
                {"last_name": {"$regex": search, "$options": "i"}},
                {"email": {"$regex": search, "$options": "i"}},
                {"country": {"$regex": search, "$options": "i"}},
            ]
        })

    if country:
        conditions.append({"country": _country_filter(country)})

    if status:
        conditions.append({"status": _exact_or_regex(status)})

    if not conditions:
        return {}
    return {"$and": conditions} if len(conditions) > 1 else conditions[0]


# ============== STATS ==============

@router.get("/stats/")
def get_panel_stats(request: Request):
    """Get aggregate panel statistics"""
    verify_admin_session(request)

    try:
        total_panelists = panelists_collection.count_documents({})
        active_panelists = panelists_collection.count_documents({"status": "active"})
        pending_approvals = panelists_collection.count_documents({"status": "pending"})

        # Rewards stats
        rewards_pipeline = [
            {"$match": {"type": "earned", "status": "completed"}},
            {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
        ]
        rewards_result = list(rewards_collection.aggregate(rewards_pipeline))
        total_rewards = rewards_result[0]["total"] if rewards_result else 0

        redeemed_pipeline = [
            {"$match": {"type": "redeemed", "status": "completed"}},
            {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
        ]
        redeemed_result = list(rewards_collection.aggregate(redeemed_pipeline))
        total_redeemed = redeemed_result[0]["total"] if redeemed_result else 0

        pending_redemptions = rewards_collection.count_documents({"type": "redeemed", "status": "pending"})

        return {
            "totalPanelists": total_panelists,
            "activePanelists": active_panelists,
            "pendingApprovals": pending_approvals,
            "totalRewardsIssued": total_rewards,
            "totalRedeemed": total_redeemed,
            "pendingRedemptions": pending_redemptions,
        }
    except Exception as e:
        logger.error(f"Error fetching panel stats: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============== PANELISTS ==============

@router.get("/panelists/countries")
def list_panelist_countries(request: Request):
    """Get distinct country values from panelists collection"""
    verify_admin_session(request)

    try:
        countries = panelists_collection.distinct("country")
        # One ISO code per country (names and codes are mixed in the data)
        countries = sorted({_country_code(c) for c in countries if c} - {"Unknown"})
        return {"countries": countries}
    except Exception as e:
        logger.error(f"Error fetching countries: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/panelists/")
def list_panelists(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    search: Optional[str] = Query(None),
    country: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
):
    """List all panelists with pagination, search, and country filter"""
    verify_admin_session(request)

    try:
        query = _build_panelist_query(search, country, status)

        total = _cached_lead_total(
            f"panelists|{search or ''}|{country or ''}|{status or ''}",
            lambda: panelists_collection.count_documents(query),
        )
        skip = (page - 1) * page_size

        panelists = panelists_collection.find(
            query, {"password_hash": 0, "reset_token": 0, "reset_token_expires": 0}
        ).sort("created_at", -1).skip(skip).limit(page_size)

        results = [serialize_doc(p) for p in panelists]

        return {
            "results": results,
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    except Exception as e:
        logger.error(f"Error listing panelists: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/panelists/with-email-status")
def list_panelists_with_email_status(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    search: Optional[str] = Query(None),
    country: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
):
    """List all panelists with their latest email status and sent date from invitation logs"""
    verify_admin_session(request)

    try:
        query = _build_panelist_query(search, country, status)

        total = _cached_lead_total(
            f"panelists|{search or ''}|{country or ''}|{status or ''}",
            lambda: panelists_collection.count_documents(query),
        )
        skip = (page - 1) * page_size

        # Use optimized aggregation to get latest invitation
        # Sort and paginate BEFORE the lookup to reduce data processed
        pipeline = [
            {"$match": query},
            {"$sort": {"created_at": -1}},
            {"$skip": skip},
            {"$limit": page_size},
            {
                "$lookup": {
                    "from": "panel_invitation_log",
                    "let": {"email": "$email"},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$email", "$$email"]}}},
                        {"$sort": {"sent_at": -1}},
                        {"$limit": 1},
                        {"$project": {"_id": 0, "sent_at": 1, "status": 1, "type": 1}}
                    ],
                    "as": "latest_invitation_arr"
                }
            },
            {
                "$addFields": {
                    "latest_invitation": {"$arrayElemAt": ["$latest_invitation_arr", 0]}
                }
            },
            {
                "$project": {
                    "password_hash": 0,
                    "reset_token": 0,
                    "reset_token_expires": 0,
                    "latest_invitation_arr": 0
                }
            }
        ]

        results = []
        for doc in panelists_collection.aggregate(pipeline):
            doc_serialized = serialize_doc(doc)
            
            # Add email status from latest invitation
            if doc_serialized.get("latest_invitation"):
                inv = doc_serialized["latest_invitation"]
                doc_serialized["email_sent_date"] = inv.get("sent_at")
                doc_serialized["email_status"] = inv.get("status")  # sent, bounced, complained, confirmed, clicked, etc.
            else:
                doc_serialized["email_sent_date"] = None
                doc_serialized["email_status"] = None
            
            results.append(doc_serialized)

        return {
            "results": results,
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    except Exception as e:
        logger.error(f"Error listing panelists with email status: {e}")
        raise HTTPException(status_code=500, detail=str(e))


def _lead_total(search=None, country=None) -> int:
    pipeline = [
        *_panel_lead_base_stages(search=search, country=country),
        *_panel_lead_group_stages(),
        {"$count": "total"},
    ]
    result = list(traffic_collection.aggregate(pipeline, allowDiskUse=True))
    return result[0]["total"] if result else 0


def _lead_page(search, country, page: int, page_size: int):
    # allowDiskUse avoids the in-memory sort/group limit on large collections.
    pipeline = [
        *_panel_lead_base_stages(search=search, country=country),
        *_panel_lead_group_stages(),
        {"$sort": {"createdAt": -1}},
        {"$skip": (page - 1) * page_size},
        {"$limit": page_size},
    ]
    return [serialize_doc(doc) for doc in traffic_collection.aggregate(pipeline, allowDiskUse=True)]


# Keep the panel-admin's slowest default views warm, so the dashboard and lead
# list open instantly: refreshed every 12 minutes, inside the 15-minute TTL.
_WARM_EVERY_SECONDS = 720
_warmer_started = False


def _warm_caches_once():
    jobs = {
        "leads||": lambda: _lead_total(),
        "leadpage|||1|25": lambda: _lead_page(None, None, 1, 25),
        "daily-stats|30": lambda: _daily_email_stats(None, 30),
    }
    for key, compute in jobs.items():
        try:
            _lead_total_cache[key] = (time.time(), compute())
        except Exception as e:
            logger.warning(f"panel-admin cache warm {key}: {e}")


def _start_cache_warmer():
    global _warmer_started
    if _warmer_started:
        return
    _warmer_started = True
    import threading

    def loop():
        while True:
            _warm_caches_once()
            time.sleep(_WARM_EVERY_SECONDS)

    threading.Thread(target=loop, name="panel-admin-cache-warmer", daemon=True).start()


# Runs in the API process only (FastAPI merges a router's startup handlers into the app).
router.add_event_handler("startup", _start_cache_warmer)


@router.get("/panelist-leads/")
def list_panelist_leads(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    search: Optional[str] = Query(None),
    country: Optional[str] = Query(None),
):
    """List unique parsing-page leads that have an email address."""
    verify_admin_session(request)

    try:
        # The dedup count is expensive over the full traffic collection, so cache
        # it per (search, country) — only the first request per filter pays for it.
        total = _cached_lead_total(f"leads|{search or ''}|{country or ''}", lambda: _lead_total(search, country))
        # The dedup runs over the whole traffic collection (~15s), so pages are
        # cached like the total (the default first page is kept warm).
        leads = _cached_lead_total(
            f"leadpage|{search or ''}|{country or ''}|{page}|{page_size}",
            lambda: _lead_page(search, country, page, page_size),
        )

        return {
            "results": leads,
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    except Exception as e:
        logger.error(f"Error listing panelist leads: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/panelist-leads/countries")
def list_panelist_lead_countries(request: Request):
    """Get distinct country codes from parsing-page leads that have an email."""
    verify_admin_session(request)

    try:
        pipeline = [
            *_panel_lead_base_stages(),
            {
                "$group": {
                    "_id": "$normalizedCountryCode",
                }
            },
            {"$match": {"_id": {"$ne": ""}}},
            {"$sort": {"_id": 1}},
        ]
        countries = [doc["_id"] for doc in traffic_collection.aggregate(pipeline) if doc.get("_id")]
        return {"countries": countries}
    except Exception as e:
        logger.error(f"Error fetching panel lead countries: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/panelist-leads/promotion-status")
async def panelist_lead_promotion_status(request: Request):
    """How many parsing-page leads are still missing from `panelists`.

    A non-zero count means those addresses are visible in the Panelist Lead
    tab but are NOT receiving invitation emails, because the senders only read
    the `panelists` collection.
    """
    verify_admin_session(request)

    try:
        from services.panel_lead_promotion import count_unpromoted_leads
        result = await asyncio.to_thread(count_unpromoted_leads)
        return result
    except Exception as e:
        logger.error(f"Error counting unpromoted panelist leads: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/panelist-leads/promote")
async def promote_panelist_leads(
    request: Request,
    data: Dict[str, Any] = Body(default={}),
):
    """Merge parsing-page leads into `panelists` so the invite cron reaches them.

    Body (optional):
    - dry_run: bool — report what would be inserted without writing.
    - limit: int — cap distinct addresses this run (default
      PANEL_LEAD_PROMOTION_MAX_PER_RUN). 0 disables promotion entirely
      (kill switch); a negative value means no cap.
    - use_watermark: bool — resume from / advance the daily job's watermark.
      Default false, so a manual run never moves the cron's resume point.

    Existing panelists are never modified: the upsert is $setOnInsert on email,
    so a CSV-sourced record keeps its own name, country and invite history.
    """
    verify_admin_session(request)

    dry_run = bool(data.get("dry_run", False))
    raw_limit = data.get("limit")
    limit = int(raw_limit) if raw_limit is not None else None
    use_watermark = bool(data.get("use_watermark", False))

    try:
        from services.panel_lead_promotion import promote_traffic_leads_to_panelists

        result = await asyncio.to_thread(
            promote_traffic_leads_to_panelists, None, dry_run, limit, use_watermark
        )
        # The panelist totals are cached for 3 min; promotion just changed them.
        _lead_total_cache.clear()
        return {"status": "completed", **result}
    except Exception as e:
        logger.error(f"Error promoting panelist leads: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/panelists/upload-csv")
async def upload_panelists_csv(
    request: Request,
    data: Dict[str, Any] = Body(...),
):
    """Bulk upload panelists from parsed CSV data"""
    verify_admin_session(request)

    try:
        panelist_rows = data.get("panelists", [])
        if not panelist_rows:
            raise HTTPException(status_code=400, detail="No panelist data provided")
        result = await asyncio.to_thread(_upsert_panelists, panelist_rows, "csv_upload")

        return {
            "message": f"Uploaded {result['inserted']} panelists, skipped {result['skipped']} (duplicates/empty)",
            "inserted": result["inserted"],
            "skipped": result["skipped"],
            "errors": result["errors"],
            "source": "csv_upload",
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error uploading panelists CSV: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/panelists/import-link")
async def import_panelists_from_link(
    request: Request,
    data: Dict[str, Any] = Body(...),
):
    """Import panelist emails from a remote CSV/JSON URL (e.g., sfw_panel export/API)."""
    verify_admin_session(request)

    url = (data.get("url") or "").strip()
    format_hint = (data.get("format") or "auto").strip().lower()
    root_key = (data.get("root_key") or "").strip()
    request_headers = data.get("headers") or {}

    if not url:
        raise HTTPException(status_code=400, detail="url is required")
    if format_hint not in {"auto", "csv", "json"}:
        raise HTTPException(status_code=400, detail="format must be one of: auto, csv, json")

    fetched = await asyncio.to_thread(_fetch_link_data, url, request_headers)
    content_type = fetched["content_type"]
    text = fetched["text"]

    rows: List[Dict[str, Any]] = []
    detected_format = format_hint
    if detected_format == "auto":
        if "json" in content_type:
            detected_format = "json"
        elif "csv" in content_type:
            detected_format = "csv"
        else:
            detected_format = "json" if text.lstrip().startswith("[") or text.lstrip().startswith("{") else "csv"

    try:
        if detected_format == "csv":
            rows = _parse_csv_text(text)
        else:
            payload = json.loads(text)
            if root_key:
                selected = payload.get(root_key) if isinstance(payload, dict) else None
                rows = [item for item in selected if isinstance(item, dict)] if isinstance(selected, list) else []
            else:
                rows = _extract_first_list_payload(payload)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Unable to parse {detected_format} data: {str(e)}")

    if not rows:
        raise HTTPException(status_code=400, detail="No rows found in provided link")

    result = await asyncio.to_thread(_upsert_panelists, rows, "link_import")
    return {
        "message": f"Imported {result['inserted']} panelists from link, skipped {result['skipped']}",
        "inserted": result["inserted"],
        "skipped": result["skipped"],
        "errors": result["errors"],
        "source": "link_import",
        "format": detected_format,
        "fetched_rows": len(rows),
        "url": url,
    }


# ============== REWARDS ==============

@router.get("/rewards/")
def list_rewards(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
):
    """List all reward transactions"""
    verify_admin_session(request)

    try:
        total = rewards_collection.count_documents({})
        skip = (page - 1) * page_size

        transactions = rewards_collection.find().sort("created_at", -1).skip(skip).limit(page_size)
        results = [serialize_doc(tx) for tx in transactions]

        # Enrich with panelist info
        for tx in results:
            pid = tx.get("panelist_id")
            if pid:
                try:
                    panelist = panelists_collection.find_one(
                        {"_id": ObjectId(pid)}, {"first_name": 1, "last_name": 1, "email": 1}
                    )
                    if panelist:
                        tx["panelist_name"] = f"{panelist.get('first_name', '')} {panelist.get('last_name', '')}".strip()
                        tx["panelist_email"] = panelist.get("email", "")
                except Exception:
                    pass

        return {"results": results, "total": total, "page": page, "page_size": page_size}
    except Exception as e:
        logger.error(f"Error listing rewards: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/rewards/redemptions")
def list_redemptions(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
):
    """List pending redemption requests"""
    verify_admin_session(request)

    try:
        query = {"type": "redeemed"}
        total = rewards_collection.count_documents(query)
        skip = (page - 1) * page_size

        redemptions = rewards_collection.find(query).sort("created_at", -1).skip(skip).limit(page_size)
        results = [serialize_doc(r) for r in redemptions]

        # Enrich with panelist info
        for r in results:
            pid = r.get("panelist_id")
            if pid:
                try:
                    panelist = panelists_collection.find_one(
                        {"_id": ObjectId(pid)}, {"first_name": 1, "last_name": 1, "email": 1}
                    )
                    if panelist:
                        r["panelist_name"] = f"{panelist.get('first_name', '')} {panelist.get('last_name', '')}".strip()
                        r["panelist_email"] = panelist.get("email", "")
                except Exception:
                    pass

        return {"results": results, "total": total, "page": page, "page_size": page_size}
    except Exception as e:
        logger.error(f"Error listing redemptions: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============== DASHBOARD ==============

@router.get("/dashboard/daily-stats")
def get_daily_email_stats(
    request: Request,
    days: int = Query(30, ge=1, le=365),
):
    """Get daily email send statistics for the last N days (cached a few minutes)."""
    verify_admin_session(request)
    return _cached_lead_total(f"daily-stats|{days}", lambda: _daily_email_stats(request, days))


def _daily_email_stats(request: Request, days: int):

    try:
        from datetime import timedelta, timezone
        from zoneinfo import ZoneInfo
        
        # Get timezone-aware stats (use Asia/Kolkata or UTC)
        try:
            tz = ZoneInfo("Asia/Kolkata")
        except Exception:
            tz = ZoneInfo("UTC")
        
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        start_date = now_utc - timedelta(days=days)
        
        # `status` on an invitation-log row is mutated in place as the row's
        # fate resolves (sent -> soft_bounced/bounced/complained/confirmed), so
        # it is NOT a marker of "was this delivered". Matching status=="sent"
        # and then counting bounced/confirmed inside that same match — which is
        # what this pipeline used to do — can never yield anything but zero.
        # "Was sent" is `sent_at` being present; the outcome is the status.
        BOUNCE_STATUSES = ["bounced", "soft_bounced"]

        pipeline = [
            {
                "$match": {
                    "sent_at": {"$gte": start_date, "$lte": now_utc},
                }
            },
            {
                "$group": {
                    "_id": {
                        "$dateToString": {
                            "format": "%Y-%m-%d",
                            "date": "$sent_at"
                        }
                    },
                    "count": {"$sum": 1},
                    "bounced": {
                        "$sum": {
                            "$cond": [{"$in": ["$status", BOUNCE_STATUSES]}, 1, 0]
                        }
                    },
                    "complained": {
                        "$sum": {
                            "$cond": [{"$eq": ["$status", "complained"]}, 1, 0]
                        }
                    },
                    "confirmed": {
                        "$sum": {
                            "$cond": [{"$eq": ["$status", "confirmed"]}, 1, 0]
                        }
                    },
                }
            },
            {"$sort": {"_id": 1}}
        ]

        daily_stats = list(invitation_log_collection.aggregate(pipeline))

        sent_filter = {"sent_at": {"$exists": True, "$ne": None}}
        total_sent_count = invitation_log_collection.count_documents(sent_filter)
        total_bounced_count = invitation_log_collection.count_documents(
            {"status": {"$in": BOUNCE_STATUSES}}
        )

        # People, not log rows. A registered panelist has every one of their
        # invitation rows flipped to "confirmed" by the SFW sync, so counting
        # rows reported ~10x the real number of registrations. Both the invited
        # and confirmed people counts come off `panelists`, matching the funnel.
        people_invited = panelists_collection.count_documents(
            {"last_invited_at": {"$exists": True, "$ne": None}}
        )
        people_confirmed = panelists_collection.count_documents(
            {"double_opt_in_completed": True}
        )

        # Addresses SES already knows are dead. Until a BounceTopic is wired to
        # the SNS webhook this is the only honest bounce signal we have — the
        # log rows only carry a bounce status once the suppression sync
        # back-fills them.
        try:
            total_suppressed = suppression_collection.count_documents({})
        except Exception:
            total_suppressed = 0

        return {
            "daily_stats": daily_stats,
            "total_sent": total_sent_count,
            "total_bounced": total_bounced_count,
            "total_suppressed": total_suppressed,
            # Kept for compatibility: the raw row count, which is not a
            # people count. Clients should prefer people_confirmed.
            "total_confirmed": people_confirmed,
            "confirmed_log_rows": invitation_log_collection.count_documents(
                {"status": "confirmed"}
            ),
            "people_invited": people_invited,
            "people_confirmed": people_confirmed,
            "days_requested": days,
        }
    except Exception as e:
        logger.error(f"Error fetching daily email stats: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dashboard/health")
async def get_panel_health(request: Request):
    """Cron staleness, send failure rate/breakdown, suppression velocity, SES
    quota headroom. Same computation the hourly check_panel_health task runs;
    this just lets the dashboard show it without waiting for the next tick."""
    verify_admin_session(request)

    try:
        from services.panel_health import check_panel_health
        return await asyncio.to_thread(check_panel_health)
    except Exception as e:
        logger.error(f"Error computing panel health: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dashboard/funnel")
async def get_conversion_funnel(
    request: Request,
    refresh: bool = Query(False, description="Bypass the 10-minute cache"),
):
    """Conversion funnel plus the size of each stalled segment.

    Stages: in pool -> invited -> clicked -> double opt-in -> profile complete
    -> active. `pct_of_previous` on each stage is the conversion from the one
    above it, which is where the leak shows up.
    """
    verify_admin_session(request)

    try:
        from services.panel_funnel import compute_funnel
        return await asyncio.to_thread(compute_funnel, refresh)
    except Exception as e:
        logger.error(f"Error computing panel funnel: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dashboard/drip-status")
def get_drip_status(request: Request, days: int = Query(30, ge=1, le=365)):
    """Per-stage re-engagement send volume over the last N days."""
    verify_admin_session(request)

    try:
        from datetime import timedelta
        from services.panel_drip_service import STAGES

        since = datetime.utcnow() - timedelta(days=days)
        out = {}
        for stage_key, stage in STAGES.items():
            log_type = f"drip_{stage_key}"
            out[stage_key] = {
                "segment": stage["segment"],
                "max_sends": stage["max_sends"],
                "gap_days": stage["gap_days"],
                "sent_in_window": invitation_log_collection.count_documents(
                    {"type": log_type, "status": "sent", "sent_at": {"$gte": since}}
                ),
                "sent_all_time": invitation_log_collection.count_documents(
                    {"type": log_type, "status": "sent"}
                ),
            }
        return {"days": days, "stages": out}
    except Exception as e:
        logger.error(f"Error fetching drip status: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/drips/run")
async def run_drips(
    request: Request,
    data: Dict[str, Any] = Body(default={}),
):
    """Trigger the re-engagement drips on demand.

    Body (optional):
    - stage: "verify" | "profile" | "activate" — omit to run all three
    - dry_run: bool — report who would be mailed without sending
    - limit: int — cap this run (also bounded by PANEL_DRIP_RUN_CAP and the
      SES bulk budget)

    Normally runs daily via Celery; per-stage caps and cooldowns apply either
    way, so triggering this repeatedly cannot re-mail the same person.
    """
    verify_admin_session(request)

    stage = data.get("stage")
    dry_run = bool(data.get("dry_run", False))
    limit = data.get("limit")

    try:
        from services.panel_drip_service import run_drip_stage, run_all_drip_stages, STAGES

        if stage:
            if stage not in STAGES:
                raise HTTPException(status_code=422, detail=f"unknown stage: {stage}")
            result = await asyncio.to_thread(run_drip_stage, stage, limit, dry_run)
        else:
            result = await asyncio.to_thread(run_all_drip_stages, dry_run)

        return {"status": "completed", **result}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error running panel drips: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dashboard/registrations-by-country")
def get_registrations_by_country(
    request: Request,
):
    """Get panelists registered (double opt-in confirmed) by country"""
    verify_admin_session(request)

    try:
        # `country` is only populated for records that came in with a country
        # on the CSV import; SFW-sourced registrations carry theirs in the
        # mirrored `sfw_country` (see services/panel_sync_service.py). Grouping
        # on `country` alone put 100% of registrations in "Unknown" while the
        # SFW panel section on the same page showed the real split.
        pipeline = [
            {
                "$match": {
                    "double_opt_in_completed": True
                }
            },
            {
                "$group": {
                    "_id": {"$ifNull": ["$sfw_country", "$country"]},
                    "count": {"$sum": 1}
                }
            },
            {"$sort": {"count": -1}}
        ]
        
        registrations = list(panelists_collection.aggregate(pipeline))
        
        # Format response
        by_country = {}
        total_registered = 0
        for doc in registrations:
            country = _country_code(doc.get("_id"))
            count = doc.get("count", 0)
            by_country[country] = by_country.get(country, 0) + count
            total_registered += count
        
        return {
            "registrations_by_country": by_country,
            "total_registered": total_registered,
            "countries_represented": len(by_country),
        }
    except Exception as e:
        logger.error(f"Error fetching registrations by country: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ─── SFW Panel proxy endpoints ────────────────────────────────────────────────
# Proxies all SFW panel data via HTTPS to panel.surveyfieldwork.com/api/admin/*
# Requires SFW_INTERNAL_KEY env var on the Torpedo backend, and INTERNAL_API_KEY
# on sfw-api. auth.js on sfw-api checks the X-Internal-Key header.

import threading as _threading
import requests as _http
from requests.adapters import HTTPAdapter as _HTTPAdapter

# The Panel VM is ~200 ms away: a fresh HTTPS connection costs three round
# trips (~0.67 s) before the Panel starts working. Reuse connections
# (keep-alive), one session per thread since requests.Session isn't
# guaranteed thread-safe.
_sfw_local = _threading.local()


def _sfw_session() -> "_http.Session":
    sess = getattr(_sfw_local, "session", None)
    if sess is None:
        sess = _http.Session()
        sess.mount("https://", _HTTPAdapter(pool_connections=4, pool_maxsize=8))
        _sfw_local.session = sess
    return sess


# panel.surveyfieldwork.com now 301s to the apex, which turns proxied POST/PATCH
# (supplier create/edit) into GETs — so default to the canonical host.
_SFW_API = os.getenv("SFW_PANEL_API_BASE", "https://surveyfieldwork.com/api/admin")
_SFW_KEY = os.getenv("SFW_INTERNAL_KEY", "")


def _sfw_get(path, params=None):
    r = _sfw_session().get(f"{_SFW_API}{path}", headers={"X-Internal-Key": _SFW_KEY}, params=params, timeout=15)
    r.raise_for_status()
    return r.json()


def _sfw_write(method, path, payload=None, timeout=15):
    """POST/PATCH through to the SFW admin API.

    Errors are surfaced with the SFW status and body rather than collapsed into
    a 500, so the admin UI can show "slug already exists" instead of a generic
    failure on a duplicate.
    """
    r = _sfw_session().request(
        method,
        f"{_SFW_API}{path}",
        headers={"X-Internal-Key": _SFW_KEY, "Content-Type": "application/json"},
        json=payload or {},
        timeout=timeout,
    )
    if not r.ok:
        try:
            body = r.json()
            detail = body.get("error") or body.get("message") or r.text
        except ValueError:
            detail = r.text
        raise HTTPException(status_code=r.status_code, detail=detail)
    return r.json()


# ─── Traffic suppliers ────────────────────────────────────────────────────────
# Suppliers (Facebook, Google, Quora, panel vendors) are defined on the SFW
# panel, which owns signup and therefore attribution. Torpedo proxies the admin
# CRUD so suppliers are managed from the same place as the rest of the panel,
# rather than by curling the SFW API by hand.

@router.get("/suppliers")
def list_suppliers(request: Request):
    """Suppliers with their signup/conversion counts and tracked links."""
    verify_admin_session(request)
    try:
        data = _sfw_get("/suppliers")
        # SFW returns the dashboard as a path; it is only useful to an admin as
        # something they can copy and send, so resolve it against the panel
        # origin here rather than rebuilding the host in the browser.
        origin = _SFW_API.split("/api/admin")[0]
        for s in data.get("suppliers", []):
            if s.get("dashboardPath"):
                s["dashboardUrl"] = f"{origin}{s['dashboardPath']}"
        return data
    except Exception as e:
        logger.error(f"suppliers list error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/suppliers")
def create_supplier(request: Request, payload: Dict[str, Any] = Body(...)):
    verify_admin_session(request)
    return _sfw_write("POST", "/suppliers", payload)


@router.patch("/suppliers/{slug}")
def update_supplier(request: Request, slug: str, payload: Dict[str, Any] = Body(...)):
    verify_admin_session(request)
    return _sfw_write("PATCH", f"/suppliers/{slug}", payload)


@router.post("/suppliers/{slug}/rotate-token")
def rotate_supplier_token(request: Request, slug: str):
    """Invalidate a supplier's dashboard link and issue a new one."""
    verify_admin_session(request)
    return _sfw_write("POST", f"/suppliers/{slug}/rotate-token")


@router.get("/traffic")
def get_traffic(request: Request, days: int = 30):
    """Landing-visit funnel (visits → form → signup → verified → profile) by source,
    country, device and day, from the SFW panel's visit records."""
    verify_admin_session(request)
    try:
        return _sfw_get("/traffic", {"days": max(1, min(days, 180))})
    except Exception as e:
        logger.error(f"traffic report error: {e}")
        raise HTTPException(status_code=502, detail=f"Could not load traffic from the panel: {e}")


# ─── Profiling (questionnaire v1.1) ──────────────────────────────────────────
# Brand lists used by the panel's profiling questions (insurers, banks, vehicle
# makes, per country) and tier / module / quality-flag counts. Lists live on
# the SFW panel; codes are permanent there — removed brands are retired.

@router.get("/profiling/lists")
def get_profiling_lists(request: Request):
    verify_admin_session(request)
    try:
        return _sfw_get("/profiling-lists")
    except Exception as e:
        logger.error(f"profiling lists error: {e}")
        raise HTTPException(status_code=502, detail=f"Could not load profiling lists from the panel: {e}")


@router.put("/profiling/lists/{key}/{variant}")
def save_profiling_list(request: Request, key: str, variant: str, payload: Dict[str, Any] = Body(...)):
    verify_admin_session(request)
    return _sfw_write("PUT", f"/profiling-lists/{key}/{variant}", {"items": payload.get("items", []), "updatedBy": "torpedo-admin"})


@router.get("/overview-alerts")
def get_overview_alerts(request: Request, country: str = ""):
    """Security-check terminations today / last 7 days and flagged profiles (Overview alerts)."""
    verify_admin_session(request)
    return _overview_alerts(country)


@router.get("/panel-rewards")
def get_panel_rewards(request: Request):
    """Points earned / on hold / redeemed and gift cards to send (from the SFW panel)."""
    verify_admin_session(request)
    try:
        return _sfw_get("/rewards-overview")
    except Exception as e:
        logger.error(f"panel rewards error: {e}")
        raise HTTPException(status_code=502, detail=f"Could not load rewards from the panel: {e}")


@router.post("/panel-redemptions/{redemption_id}/hold")
def hold_panel_redemption(request: Request, redemption_id: str, data: Dict[str, Any] = Body(default={})):
    """Hold a redemption for manual review (it cannot be marked sent while held)."""
    username = verify_admin_session(request)
    return _sfw_write("POST", f"/redemptions/{redemption_id}/hold", {"by": username, "reason": str((data or {}).get("reason") or "")[:300]})


@router.post("/panel-redemptions/{redemption_id}/release")
def release_panel_redemption(request: Request, redemption_id: str):
    """Release a held redemption after review."""
    username = verify_admin_session(request)
    return _sfw_write("POST", f"/redemptions/{redemption_id}/release", {"by": username})


@router.post("/panel-redemptions/{redemption_id}/sent")
def mark_panel_redemption_sent(request: Request, redemption_id: str):
    """Record that a member's gift card was sent."""
    username = verify_admin_session(request)
    return _sfw_write("POST", f"/redemptions/{redemption_id}/sent", {"by": username})


def _panel_attempts() -> Dict[str, Any]:
    """Every panel member's survey attempts in Torpedo: {panelId: {attempts,
    statuses: {RAW_STATUS: n}, lastAt}}. The Panel classifies the raw statuses
    (complete / screened out / quota full / ...) — Torpedo routes panel members
    who terminate or hit quota-full on to the next survey, so these attempts are
    the only place every outcome is recorded."""
    from datetime import timedelta as _td
    match = {"panelId": {"$type": "string"}, "$and": [{"panelId": {"$ne": ""}}]}  # $type -> partial index
    since_30d = datetime.utcnow() - _td(days=30)
    attempts: Dict[str, Any] = {}
    try:
        for row in traffic_collection.aggregate([
            {"$match": match},
            {"$group": {
                "_id": {"p": "$panelId", "s": "$status"},
                "n": {"$sum": 1},
                # Attempts in the last 30 days (Overview: survey attempts / conversion).
                "n30": {"$sum": {"$cond": [{"$gte": ["$createdAt", since_30d]}, 1, 0]}},
                "last": {"$max": "$createdAt"},
            }},
        ]):
            pid, status = row["_id"]["p"], row["_id"].get("s") or "UNKNOWN"
            entry = attempts.setdefault(pid, {"attempts": 0, "statuses": {}, "lastAt": None, "last30": {"attempts": 0, "statuses": {}}})
            entry["attempts"] += row["n"]
            entry["statuses"][status] = entry["statuses"].get(status, 0) + row["n"]
            if row.get("n30"):
                entry["last30"]["attempts"] += row["n30"]
                entry["last30"]["statuses"][status] = entry["last30"]["statuses"].get(status, 0) + row["n30"]
            last = row.get("last")
            if last and (entry["lastAt"] is None or last.isoformat() + "Z" > entry["lastAt"]):
                entry["lastAt"] = last.isoformat() + "Z"
    except Exception as e:
        logger.warning(f"panel attempts unavailable: {e}")
    return attempts


def _overview_alerts(country: str = "") -> Dict[str, Any]:
    """Alerts strip: security-check terminations across all survey traffic (today,
    last 7 days — same count the old Overview showed) and profiles waiting for
    quality review, narrowed to the chosen country when one is set."""
    from datetime import timedelta as _td
    now = datetime.utcnow()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    base: Dict[str, Any] = {"status": "SECURITY_TERM"}
    code = _country_code(country) if country else ""
    if code and code != "Unknown":
        aliases = _COUNTRY_ALIASES.get(code, [code])
        base["$or"] = [{"geoIpCountry": {"$in": aliases}}, {"countryCode": {"$in": aliases}}]
    out: Dict[str, Any] = {
        "securityTermsToday": traffic_collection.count_documents({**base, "createdAt": {"$gte": today}}),
        "securityTermsWeek": traffic_collection.count_documents({**base, "createdAt": {"$gte": now - _td(days=7)}}),
        "flaggedProfiles": None,
    }
    try:
        members = _sfw_get("/profiling-flags").get("members", [])
        if code:
            members = [m for m in members if _country_code(m.get("country")) == code]
        out["flaggedProfiles"] = len(members)
    except Exception as e:
        logger.warning(f"overview alerts: profiling flags unavailable: {e}")
    return out


_OVERVIEW_CACHE: Dict[Any, Any] = {}
_OVERVIEW_TTL_SECONDS = 60
_OVERVIEW_LOCK = _threading.Lock()


def _overview_cached(key, build):
    """Last result per filter for a minute: flipping filters back and forth or
    reloading the page doesn't recompute the whole panel each time."""
    import time as _time
    now = _time.monotonic()
    with _OVERVIEW_LOCK:
        hit = _OVERVIEW_CACHE.get(key)
        if hit and now - hit[0] < _OVERVIEW_TTL_SECONDS:
            return hit[1]
    value = build()
    with _OVERVIEW_LOCK:
        if len(_OVERVIEW_CACHE) > 64:
            _OVERVIEW_CACHE.clear()
        _OVERVIEW_CACHE[key] = (now, value)
    return value


# Whole-panel calculations (funnel, journey) can take the Panel well over the usual 15 s
# when it is busy; on 2026-12-11 that timeout blanked the Overview.
_SFW_REPORT_TIMEOUT = 45
_LAST_GOOD: Dict[Any, Any] = {}


def _or_last_good(key, build):
    """build(), or -- when the Panel cannot answer -- its last good result marked
    stale with the time it was loaded. Raises only when there is nothing to show."""
    try:
        value = build()
    except HTTPException as e:
        with _OVERVIEW_LOCK:
            hit = _LAST_GOOD.get(key)
        if e.status_code < 500 or not hit:
            raise
        logger.warning(f"panel {key[0]}: showing the last good result from {hit[0]} ({e.detail})")
        return {**hit[1], "stale": True, "asOf": hit[0]}
    with _OVERVIEW_LOCK:
        if len(_LAST_GOOD) > 64:
            _LAST_GOOD.clear()
        _LAST_GOOD[key] = (datetime.utcnow().isoformat() + "Z", value)
    return value


def _build_member_funnel(country: str, days: int) -> Dict[str, Any]:
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        # The alerts (flagged profiles) are another round trip to the Panel: fetch them alongside the funnel.
        alerts_f = pool.submit(_overview_alerts, country)
        attempts = _panel_attempts()
        try:
            data = _sfw_write("POST", "/member-funnel", {"attempts": attempts, "country": country, "days": days},
                              timeout=_SFW_REPORT_TIMEOUT)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"member funnel error: {e}")
            raise HTTPException(status_code=502, detail=f"Could not load the member funnel from the panel: {e}")
        try:
            data["alerts"] = alerts_f.result(timeout=20)
        except Exception as e:
            logger.warning(f"overview alerts error: {e}")
            data["alerts"] = None
    return data


@router.get("/member-funnel")
def get_member_funnel(request: Request, country: str = "", days: int = 0, fresh: int = 0):
    """The Panel overview: where members stand, signup -> redeemed, where they get
    stuck, KPIs, countries and data issues (computed by the Panel from Torpedo's
    survey attempts), plus the alerts strip. Cached for a minute per filter;
    fresh=1 skips the cache."""
    verify_admin_session(request)
    country, days = str(country or "")[:8], max(0, min(int(days or 0), 3650))
    if fresh:
        with _OVERVIEW_LOCK:
            _OVERVIEW_CACHE.pop((country, days), None)
    return _overview_cached((country, days), lambda: _or_last_good(
        ("funnel", country, days), lambda: _build_member_funnel(country, days)))


def _panel_ads(days: int) -> Optional[Dict[str, Any]]:
    """Ad platform impressions, clicks and spend per channel; None when unavailable."""
    from services import panel_ads
    try:
        from database import get_database
        from kpi.compute import _fx
        return panel_ads.load(get_database("email_automation"), days, _fx(get_database))
    except Exception as e:
        logger.warning(f"panel ads unavailable: {e}")
        return None


def _build_journey(country: str, days: int) -> Dict[str, Any]:
    attempts = _panel_attempts()
    try:
        return _sfw_write("POST", "/member-funnel/journey", {"attempts": attempts, "country": country, "days": days},
                          timeout=_SFW_REPORT_TIMEOUT)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"member journey error: {e}")
        raise HTTPException(status_code=502, detail=f"Could not load the member journey from the panel: {e}")


@router.get("/journey")
def get_member_journey(request: Request, country: str = "", days: int = 0):
    """Journey chart: people at each stage, in total and per signup channel (Quora,
    Reddit, ...). Same survey attempts as /member-funnel; the Panel buckets them.
    `ads` adds what the ad platforms report per channel (services/panel_ads.py);
    they are not split by country, so a country view has none."""
    verify_admin_session(request)
    country, days = str(country or "")[:8], max(0, min(int(days or 0), 3650))
    key = ("journey", country, days)
    data = _overview_cached(key, lambda: _or_last_good(key, lambda: _build_journey(country, days)))
    return {**data, "ads": None if country else _panel_ads(days)}


_LANDING_INDEXED = False


@router.get("/start-funnel")
def get_start_funnel(request: Request, days: int = 7):
    """Survey engagement of Panel members (services/start_funnel.py): click, question
    page, survey and outcome, joined on the respondent ID. days=0 is all time."""
    verify_admin_session(request)
    days = max(0, min(int(days or 0), 3650))
    return _overview_cached(("starts", days), lambda: _build_start_funnel(days))


def _build_start_funnel(days: int) -> Dict[str, Any]:
    from datetime import timedelta as _td
    from services import start_funnel
    since = datetime.utcnow() - _td(days=days) if days else None
    try:
        # The Panel keeps at most 90 days of clicks in this list; they start on 29 Nov 2026 anyway.
        panel = _sfw_get("/survey-starts", {"days": min(days or 90, 90)})
    except Exception as e:
        logger.error(f"start funnel: panel starts error: {e}")
        raise HTTPException(status_code=502, detail=f"Could not load start clicks from the panel: {e}")
    starts = [s for s in (panel.get("starts") or []) if s.get("rid")]
    rids = [s["rid"] for s in starts]
    global _LANDING_INDEXED
    if not _LANDING_INDEXED:
        try:
            lv = traffic_collection.database["landing_views"]
            lv.create_index("rid")
            lv.create_index("at", expireAfterSeconds=180 * 86400)
            _LANDING_INDEXED = True
        except Exception as e:
            logger.warning(f"landing_views index: {e}")
    landed = set()
    for i in range(0, len(rids), 2000):
        for row in traffic_collection.database["landing_views"].find({"rid": {"$in": rids[i:i + 2000]}}, {"rid": 1}):
            landed.add(row["rid"])
    query: Dict[str, Any] = {"panelId": {"$type": "string", "$ne": ""}}
    if since:
        query["createdAt"] = {"$gte": since}
    attempts = [r for r in traffic_collection.find(query, {"_id": 0, "respondentId": 1, "panelId": 1, "status": 1})
                if r.get("respondentId")]
    return {"days": days, **start_funnel.compute(attempts, starts, landed, since)}


@router.get("/profiling/quality")
def get_profiling_quality(request: Request):
    """Speeders, straight-liners and dropouts in profile answering (from the SFW panel)."""
    verify_admin_session(request)
    try:
        return _sfw_get("/profiling-quality")
    except Exception as e:
        logger.error(f"profiling quality error: {e}")
        raise HTTPException(status_code=502, detail=f"Could not load profile quality from the panel: {e}")


@router.get("/profiling/stats")
def get_profiling_stats(request: Request):
    verify_admin_session(request)
    try:
        return _sfw_get("/profiling-stats")
    except Exception as e:
        logger.error(f"profiling stats error: {e}")
        raise HTTPException(status_code=502, detail=f"Could not load profiling stats from the panel: {e}")


@router.get("/profiling/qual-review")
def get_qual_review(request: Request, all: int = 0):
    """Tier 1+ members waiting for field-team checks (articulation, identity, mystery-shopping practice)."""
    verify_admin_session(request)
    try:
        return _sfw_get("/profiling-qual-review", {"all": 1 if all else 0})
    except Exception as e:
        logger.error(f"qual review error: {e}")
        raise HTTPException(status_code=502, detail=f"Could not load the qual review list from the panel: {e}")


@router.patch("/profiling/qual-review/{user_id}")
def update_qual_review(request: Request, user_id: str, payload: Dict[str, Any] = Body(...)):
    verify_admin_session(request)
    allowed = {k: payload[k] for k in ("articulation", "idVerified", "idMethod", "mysPractice") if k in payload}
    allowed["by"] = "torpedo-admin"
    return _sfw_write("PATCH", f"/profiling-qual-review/{user_id}", allowed)


@router.get("/profiling/flags")
def get_profiling_flags(request: Request):
    verify_admin_session(request)
    try:
        return _sfw_get("/profiling-flags")
    except Exception as e:
        logger.error(f"profiling flags error: {e}")
        raise HTTPException(status_code=502, detail=f"Could not load profiling flags from the panel: {e}")


@router.post("/profiling/flags/{user_id}/{rule}/clear")
def clear_profiling_flag(request: Request, user_id: str, rule: str):
    verify_admin_session(request)
    return _sfw_write("POST", f"/profiling-flags/{user_id}/{rule}/clear", {"by": "torpedo-admin"})


@router.post("/profiling/flags/{user_id}/clear-all")
def clear_all_profiling_flags(request: Request, user_id: str):
    admin = verify_admin_session(request)
    return _sfw_write("POST", f"/profiling-flags/{user_id}/clear-all", {"by": admin})


@router.post("/members/{user_id}/suspend")
def suspend_member(request: Request, user_id: str, payload: Dict[str, Any] = Body(...)):
    admin = verify_admin_session(request)
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="A reason is required")
    if len(reason) > 300:
        raise HTTPException(status_code=400, detail="Reason must be 300 characters or fewer")
    return _sfw_write("POST", f"/members/{user_id}/suspend", {"reason": reason, "by": admin})


@router.post("/members/{user_id}/unsuspend")
def unsuspend_member(request: Request, user_id: str):
    admin = verify_admin_session(request)
    return _sfw_write("POST", f"/members/{user_id}/unsuspend", {"by": admin})


@router.get("/dashboard/sfwpanel-overview")
def get_sfwpanel_overview(request: Request):
    """SFW panel overview — proxied from panel.surveyfieldwork.com"""
    verify_admin_session(request)
    try:
        data = _sfw_get("/overview")
        users = data.get("users", {})
        surveys = data.get("surveys", {})
        rewards = data.get("rewards", {})
        return {
            "users": {
                "total": users.get("total", 0),
                "today": users.get("today", 0),
                "this_week": users.get("thisWeek", 0),
                "active_week": users.get("activeThisWeek", 0),
            },
            "surveys": {
                "total": surveys.get("completed", 0),
                "complete": surveys.get("complete", 0),
                "terminate": surveys.get("terminate", 0),
                "quotafull": surveys.get("quotafull", 0),
                "completion_rate": surveys.get("completionRate", 0),
            },
            "levels": data.get("levels", {}),
            # Was hardcoded to {}, which rendered the Signup Source card as a
            # permanently blank box. Accept either spelling from the Node API.
            "sources": data.get("sources") or data.get("signupSources") or {},
            "rewards": {"total_paise": rewards.get("totalPaidPaise", 0)},
        }
    except Exception as e:
        logger.error(f"sfwpanel overview error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dashboard/sfwpanel-countries")
def get_sfwpanel_countries(request: Request):
    """SFW panel country breakdown — proxied from panel.surveyfieldwork.com"""
    verify_admin_session(request)
    try:
        data = _sfw_get("/country-stats")
        raw = data.get("countries", [])
        countries = [
            {
                "country": _country_code(c.get("_id")),
                "total": c.get("total", 0),
                "today": c.get("today", 0),
                "this_week": c.get("thisWeek", 0),
            }
            for c in raw
        ]
        return {"countries": countries}
    except Exception as e:
        logger.error(f"sfwpanel countries error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


def _with_attempts(data, attempts=None):
    """Add `attempts` (Torpedo's survey attempts) to each panelist of a Panel page."""
    rows = data.get("panelists") if isinstance(data, dict) else None
    if not rows:
        return data
    if attempts is None:
        attempts = _panel_attempts()
    for row in rows:
        row["attempts"] = int((attempts.get(row.get("panelistId")) or {}).get("attempts") or 0)
    return data


@router.get("/sfwpanel-panelists")
def get_sfwpanel_panelists(
    request: Request,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=500),
    search: str = Query(""),
    country: str = Query(""),
    sort_by: str = Query("createdAt"),
    order: str = Query("desc"),
    stage: str = Query(""),
    days: int = Query(0, ge=0, le=3650),
):
    """Paginated SFW panelists with survey stats — proxied from panel.surveyfieldwork.com"""
    verify_admin_session(request)
    try:
        params = {"page": page, "limit": limit, "sortBy": sort_by, "order": order}
        if search:
            params["search"] = search
        if country:
            params["country"] = country
        if stage:
            # Members stopped at one journey stage (Overview action buttons): the
            # Panel needs Torpedo's survey attempts to place each member.
            attempts = _panel_attempts()
            return _with_attempts(_sfw_write("POST", "/member-funnel/members", {
                "attempts": attempts, "stage": stage[:20], "country": country, "days": days,
                "page": page, "limit": limit, "sortBy": sort_by, "order": order, "search": search,
            }), attempts)
        return _with_attempts(_sfw_get("/panelists", params=params))
    except Exception as e:
        logger.error(f"sfwpanel panelists error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Survey log per panel member ─────────────────────────────────────────────
# Every survey attempt a SurveyFieldwork Panel member makes goes through
# /takesurvey and is a traffic record carrying their panelist ID (panelId).
# The log lists them all — outcome, survey, source, security terms — and can be
# downloaded as a CSV file.

_SURVEY_LOG_FIELDS = [
    ("date", "createdAt"), ("sfwid", "_id"), ("status", "status"), ("reason", "securityTermReason"),
    ("source", "surveySource"), ("survey_id", "assignedSurveyId"), ("country", "countryCode"),
    ("completed_at", "completedAt"), ("ip", "clientIp"), ("vendor_id", "vendorId"),
    ("rid", "respondentId"),
]
_survey_log_index_ready = False


def _survey_log_rows(panel_id: str, limit: int):
    global _survey_log_index_ready
    if not _survey_log_index_ready:
        try:  # tiny partial index: only panel members' records carry panelId
            traffic_collection.create_index(
                [("panelId", 1), ("createdAt", -1)], name="panel_member_log",
                partialFilterExpression={"panelId": {"$type": "string"}}, background=True)
        except Exception as e:
            logger.warning(f"survey log index: {e}")
        _survey_log_index_ready = True
    # The $type condition lets MongoDB use the partial index (otherwise it walks
    # the whole createdAt index: seconds instead of milliseconds).
    query = {"panelId": panel_id, "$and": [{"panelId": {"$type": "string"}}]}
    cursor = traffic_collection.find(query, {f: 1 for _, f in _SURVEY_LOG_FIELDS}).sort("createdAt", -1).limit(limit)
    rows = []
    for doc in cursor:
        row = {}
        for key, field in _SURVEY_LOG_FIELDS:
            value = doc.get(field)
            if hasattr(value, "isoformat"):
                value = value.isoformat()
            row[key] = "" if value is None else str(value)
        rows.append(row)
    return rows


@router.get("/panelists/{panel_id}/attempts")
def get_panelist_attempts_internal(request: Request, panel_id: str, limit: int = 300):
    """The Panel's member survey log (server to server, X-Internal-Key): every
    attempt with its rid, so the Panel can show the ones that never came back."""
    import hmac as _hmac
    key = os.getenv("SFW_INTERNAL_KEY", "")
    sent = request.headers.get("x-internal-key", "")
    if not key or not _hmac.compare_digest(sent, key):
        raise HTTPException(status_code=401, detail="unauthorized")
    panel_id = str(panel_id or "").strip()[:50]
    if not panel_id:
        raise HTTPException(status_code=400, detail="panel id required")
    rows = _survey_log_rows(panel_id, max(1, min(int(limit or 300), 1000)))
    return {"attempts": [{k: r[k] for k in ("date", "status", "rid", "survey_id", "completed_at")} for r in rows]}


@router.get("/respondents/{rid}/survey")
def get_respondent_survey_internal(request: Request, rid: str):
    """The Panel's completion callback (server to server, X-Internal-Key): which
    survey a respondent ID was sent to and its length, so the Panel can pay
    the member by LOI."""
    import hmac as _hmac
    key = os.getenv("SFW_INTERNAL_KEY", "")
    if not key or not _hmac.compare_digest(request.headers.get("x-internal-key", ""), key):
        raise HTTPException(status_code=401, detail="unauthorized")
    rid = str(rid or "").strip()[:64]
    doc = traffic_collection.find_one(
        {"respondentId": rid},
        {"surveyLoi": 1, "surveySource": 1, "assignedSurveyId": 1, "status": 1, "panelId": 1},
        sort=[("createdAt", -1)],
    )
    if not doc:
        raise HTTPException(status_code=404, detail="respondent not found")
    return {
        "rid": rid,
        "loi": doc.get("surveyLoi"),
        "source": doc.get("surveySource") or "",
        "surveyId": str(doc.get("assignedSurveyId") or ""),
        "status": doc.get("status") or "",
        "panelId": doc.get("panelId") or "",
    }


@router.get("/panelists/{panel_id}/survey-log")
def get_panelist_survey_log(request: Request, panel_id: str, format: str = "json", limit: int = 2000):
    """Every survey attempt of one panel member (newest first); format=csv downloads it."""
    verify_admin_session(request)
    panel_id = str(panel_id or "").strip()[:50]
    if not panel_id:
        raise HTTPException(status_code=400, detail="panel id required")
    rows = _survey_log_rows(panel_id, max(1, min(int(limit or 2000), 10000)))
    if format == "csv":
        import csv
        import io
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=[k for k, _ in _SURVEY_LOG_FIELDS])
        writer.writeheader()
        writer.writerows(rows)
        return Response(content=buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="survey-log-{panel_id}.csv"'})
    summary = {}
    for r in rows:
        summary[r["status"] or "UNKNOWN"] = summary.get(r["status"] or "UNKNOWN", 0) + 1
    return {"panelId": panel_id, "total": len(rows), "byStatus": summary, "attempts": rows}


@router.delete("/sfwpanel-panelists/{user_id}")
async def delete_sfwpanel_panelist(request: Request, user_id: str):
    """Permanently delete one SFW panel member and all their records (the Panel
    decides what goes; the member's email must be repeated as confirmation)."""
    from starlette.concurrency import run_in_threadpool
    username = verify_admin_session(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    payload = {
        "confirmEmail": str((body or {}).get("confirmEmail") or "")[:320],
        "by": f"torpedo:{username}"[:120],
    }
    logger.info(f"panel member delete requested: {user_id} by {payload['by']}")
    return await run_in_threadpool(_sfw_write, "DELETE", f"/panelists/{user_id}", payload)


@router.get("/sfwpanel-panelists/{user_id}")
def get_sfwpanel_panelist_detail(request: Request, user_id: str):
    """Detail for a single SFW panelist — proxied from panel.surveyfieldwork.com"""
    verify_admin_session(request)
    try:
        return _sfw_get(f"/panelists/{user_id}")
    except _http.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            raise HTTPException(status_code=404, detail="User not found")
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        logger.error(f"sfwpanel panelist detail error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
