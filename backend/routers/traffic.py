"""
Traffic Flow API Router
Handles survey tracking and URL parameter storage
Uses traffic_flow_db database
"""
from fastapi import APIRouter, HTTPException, Request, Query, Body, Depends
from fastapi.responses import RedirectResponse, JSONResponse, Response
from pymongo.collection import Collection
from bson import ObjectId
from datetime import datetime, timedelta
from typing import Dict, Any, Optional, List
from urllib.parse import urlencode, urlparse, parse_qsl, urlunparse
import os
import random
import base64
import time
import hashlib
import hmac
import asyncio
from functools import partial
import uuid
import httpx
import re
from database import (
    get_async_url_parameters_collection,
    get_async_vendors_collection,
    get_async_cpx_callback_logs_collection,
    get_async_collection,
    DB_EMAIL_AUTOMATION,
    COL_PROJECTS,
    DB_FINANCE,
    COL_CUSTOMERS,
)
from services.ad_tracking import (
    AD_PLATFORMS,
    RID_PATTERN,
    claim_pixel_fire,
    derive_traffic_source,
    extract_ad_tracking,
    get_platform_config,
    is_ad_click,
    is_ad_platform,
)
from services import respondent_quality as sfw_quality
from services import survey_routing
from services import member_answers
from services import bot_check
from services import inapp_browser
from services import panel_profile
from services import respondent_profile
from services import panel_questions
from services import india_cities
from services import ad_sources
from services.respondent_quality import entry_quality_fields
from session_state import verify_session

# URL validation utility for redirect safety
try:
    from ..utils import validate_redirect_url
except ImportError:
    try:
        from utils import validate_redirect_url
    except ImportError:
        # Fallback if utils not available
        def validate_redirect_url(url: str, require_https: bool = True) -> tuple:
            return True, ""

router = APIRouter(tags=["traffic-flow"])  # No prefix - routes are at root level


def _as_loi(value) -> Optional[float]:
    """Survey length in minutes, or None when unknown."""
    try:
        loi = float(value)
        return loi if 0 < loi < 300 else None
    except (TypeError, ValueError):
        return None

# ============== TRAFFIC LIST CACHING ==============
_traffic_list_cache: Dict[str, Dict[str, Any]] = {}
TRAFFIC_CACHE_TTL_SECONDS = 5  # 5 seconds TTL for fast refresh under high traffic

def _get_traffic_cache_key(prefix: str, **kwargs) -> str:
    """Generate a cache key from parameters"""
    params = sorted((k, v) for k, v in kwargs.items() if v is not None)
    param_str = "&".join(f"{k}={v}" for k, v in params)
    return f"traffic:{prefix}:{hashlib.md5(param_str.encode()).hexdigest()}"

def _get_traffic_cached(key: str) -> Optional[Any]:
    """Get value from cache if not expired"""
    if key in _traffic_list_cache:
        entry = _traffic_list_cache[key]
        if time.time() < entry['expires_at']:
            return entry['value']
        del _traffic_list_cache[key]
    return None

def _set_traffic_cached(key: str, value: Any, ttl: int = TRAFFIC_CACHE_TTL_SECONDS):
    """Set value in cache with TTL"""
    _traffic_list_cache[key] = {'value': value, 'expires_at': time.time() + ttl}
    # Cleanup expired entries if cache grows too large
    if len(_traffic_list_cache) > 100:
        now = time.time()
        expired = [k for k, v in _traffic_list_cache.items() if now >= v['expires_at']]
        for k in expired:
            del _traffic_list_cache[k]

def invalidate_traffic_cache():
    """Clear traffic list cache after mutations (inserts, updates, deletes)"""
    _traffic_list_cache.clear()

# â”€â”€ CINT per-survey metrics cache (for completion-weighted allocation) â”€â”€â”€â”€â”€â”€â”€â”€
_cint_metrics_cache: Dict[str, dict] = {}  # survey_id â†’ {allocations, completions, terminations, ...}
_cint_metrics_cache_ts: float = 0.0
_CINT_METRICS_CACHE_TTL = 120  # refresh every 2 minutes

# -- CINT per-buyer stats cache -------------------------------------------
_cint_buyer_stats_cache: Dict[str, dict] = {}  # buyer_name -> stats
_cint_buyer_stats_cache_ts: float = 0.0
_CINT_BUYER_STATS_CACHE_TTL = 300  # refresh every 5 minutes


def _refresh_cint_metrics_cache():
    """Bulk-read cint_metrics (+ join cint_surveys for enrichment) into memory."""
    global _cint_metrics_cache, _cint_metrics_cache_ts
    from db import cint as _cint_db
    try:
        cint_db = _cint_db()
        col = cint_db["cint_metrics"]
        docs = col.find({}, {
            "survey_id": 1, "allocations": 1, "completions": 1,
            "terminations": 1, "entrants_n": 1, "quality_term_n": 1,
            "overquota_n": 1, "current_active_entrants": 1,
            "internal_conversion": 1, "functional_conversion": 1,
            "survey_status": 1, "deactivated_at": 1, "global_conv_at_deactivation": 1,
            "buyer_name": 1, "tloi": 1,
            "last_allocation": 1, "last_completion": 1,
        })
        new_cache = {}
        for doc in docs:
            sid = str(doc.get("survey_id", ""))
            if sid:
                new_cache[sid] = doc
        if new_cache:
            survey_ids_int = [int(k) for k in new_cache if k.isdigit()]
            surveys_col = cint_db["cint_surveys"]
            for sdoc in surveys_col.find(
                {"survey_id": {"$in": survey_ids_int}},
                {"survey_id": 1, "total_remaining": 1, "conversion": 1,
                 "account_name": 1, "termination_length_of_interview": 1, "is_active_in_pool": 1},
            ):
                sid = str(sdoc.get("survey_id", ""))
                if sid in new_cache:
                    new_cache[sid].setdefault("total_remaining", sdoc.get("total_remaining") or 0)
                    new_cache[sid].setdefault("global_conv", sdoc.get("conversion") or 0)
                    new_cache[sid].setdefault("buyer_name", sdoc.get("account_name") or "")
                    if new_cache[sid].get("tloi") is None:
                        new_cache[sid]["tloi"] = sdoc.get("termination_length_of_interview")
                    new_cache[sid]["is_active_in_pool"] = sdoc.get("is_active_in_pool", True)
        _cint_metrics_cache = new_cache
        _cint_metrics_cache_ts = time.time()
    except Exception as exc:
        print(f"cint_metrics cache refresh failed: {exc}")


def _refresh_buyer_stats_cache():
    """Bulk-read cint_buyer_stats into memory."""
    global _cint_buyer_stats_cache, _cint_buyer_stats_cache_ts
    from db import cint as _cint_db
    try:
        col = _cint_db()["cint_buyer_stats"]
        new_cache = {}
        for doc in col.find({}, {"buyer_name": 1, "total_sessions": 1, "total_completes": 1, "conversion_rate": 1}):
            name = doc.get("buyer_name", "")
            if name:
                new_cache[name] = doc
        _cint_buyer_stats_cache = new_cache
        _cint_buyer_stats_cache_ts = time.time()
    except Exception as exc:
        print(f"cint_buyer_stats cache refresh failed: {exc}")


def _get_buyer_stats(buyer_name: str) -> Optional[dict]:
    """Get cached buyer stats. Refreshes cache if stale."""
    if time.time() - _cint_buyer_stats_cache_ts > _CINT_BUYER_STATS_CACHE_TTL:
        _refresh_buyer_stats_cache()
    return _cint_buyer_stats_cache.get(buyer_name)


def _get_cint_metrics(survey_id: str) -> Optional[dict]:
    """Get cached cint_metrics for a survey. Refreshes cache if stale."""
    if time.time() - _cint_metrics_cache_ts > _CINT_METRICS_CACHE_TTL:
        _refresh_cint_metrics_cache()
    return _cint_metrics_cache.get(str(survey_id))

# Configuration for traffic flow redirects - always from environment file
FRONTEND_URL = os.getenv("FRONTEND_URL", "https://torpedo.cogentixresearch.com")

ZOHO_COMPLETE_URL = f"{FRONTEND_URL}/thankyou"
ZOHO_TERMINATE_URL = f"{FRONTEND_URL}/nosurvey"
ZOHO_QUOTA_URL = f"{FRONTEND_URL}/nosurvey"

# This will be injected from main.py
url_parameters_collection: Optional[Collection] = None
traffic_service: Optional[Any] = None
survey_allocation_service: Optional[Any] = None
cpx_service: Optional[Any] = None
cint_service: Optional[Any] = None  # CINT service for direct survey allocation
vendors_collection: Optional[Collection] = None
cpx_callback_logs_collection: Optional[Collection] = None
cpx_postback_logs_collection: Optional[Collection] = None  # S2S postback logs for verification
projects_collection: Optional[Collection] = None
finance_customers_collection: Optional[Collection] = None


def set_url_parameters_collection(collection: Collection):
    """Set the MongoDB collection from main.py"""
    global url_parameters_collection
    url_parameters_collection = collection


def set_traffic_service(service: Any):
    """Set the traffic service instance from main.py"""
    global traffic_service
    traffic_service = service


def set_survey_allocation_service(service: Any):
    """Set the survey allocation service instance"""
    global survey_allocation_service
    survey_allocation_service = service


def set_cpx_service(service: Any):
    """Set the CPX service instance for survey allocation"""
    global cpx_service
    cpx_service = service
    if cpx_service and hasattr(cpx_service, '_async_client'):
        cpx_service._async_client = _get_cpx_async_client()


def set_cint_service(service: Any):
    """Set the CINT service instance for survey allocation"""
    global cint_service
    cint_service = service


def set_vendors_collection(collection: Collection):
    """Set the vendors MongoDB collection from main.py"""
    global vendors_collection
    vendors_collection = collection


def set_projects_collection(collection: Collection):
    """Set the projects MongoDB collection from main.py"""
    global projects_collection
    projects_collection = collection


def set_finance_customers_collection(collection: Collection):
    """Set finance customers collection from main.py."""
    global finance_customers_collection
    finance_customers_collection = collection


def set_cpx_callback_logs_collection(collection: Collection):
    """Set the CPX callback logs MongoDB collection from main.py"""
    global cpx_callback_logs_collection
    cpx_callback_logs_collection = collection


def set_cpx_postback_logs_collection(collection: Collection):
    """Set the CPX S2S postback logs collection for verification"""
    global cpx_postback_logs_collection
    cpx_postback_logs_collection = collection


def _normalize_project_status(value: Any) -> str:
    """Normalize stored project status values."""
    return str(value or "").strip().lower()


def _normalize_client_variable(raw_value: Any) -> str:
    """
    Extract and normalize a client variable key name.

    Accepts strict key values like `rid`, and compact key:value forms like `rid: respondent id`.
    """
    raw = str(raw_value or "").strip()
    if not raw:
        return ""

    # Direct variable key.
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", raw):
        return raw

    # Key with annotation.
    for sep in ("=", ":"):
        if sep in raw:
            key = raw.split(sep, 1)[0].strip()
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key):
                return key

    return ""


def _extract_client_variable_from_customer(customer_doc: Optional[Dict[str, Any]]) -> str:
    """Resolve client variable from customer record fields."""
    if not customer_doc:
        return ""

    for field in ("clientVariable", "client_variable", "notes"):
        normalized = _normalize_client_variable(customer_doc.get(field))
        if normalized:
            return normalized
    return ""


_CLOSED_PROJECT_STATUSES = {"close", "closed"}


async def _resolve_live_project_async(project_number: str) -> Optional[Dict[str, Any]]:
    """
    Resolve a live project from the study pool by project number (surveyNo).

    Accepts exact surveyNo; if numeric, also tries zero-padded variants.
    """
    project_doc = await _find_project_async(project_number)
    if not project_doc or _normalize_project_status(project_doc.get("projectStatus")) != "live":
        return None
    return project_doc


async def _resolve_closed_project_async(project_number: str) -> Optional[Dict[str, Any]]:
    """A closed project by number: its pid-link traffic is diverted to a live project
    in the same country (2026-12-03)."""
    project_doc = await _find_project_async(project_number)
    if not project_doc or _normalize_project_status(project_doc.get("projectStatus")) not in _CLOSED_PROJECT_STATUSES:
        return None
    return project_doc


async def _find_project_async(project_number: str) -> Optional[Dict[str, Any]]:
    """A non-deleted project by surveyNo, whatever its status."""
    normalized_number = str(project_number or "").strip()
    if not normalized_number:
        return None

    candidates = {normalized_number}
    if normalized_number.isdigit():
        candidates.add(str(int(normalized_number)))
        candidates.add(normalized_number.zfill(5))

    async_projects_col = get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS)
    project_doc = await async_projects_col.find_one(
        {
            "is_deleted": {"$ne": True},
            "surveyNo": {"$in": list(candidates)},
        }
    )
    return project_doc


async def _resolve_project_client_variable_async(project_doc: Optional[Dict[str, Any]]) -> str:
    """Resolve client variable for a project by matching finance customer record."""
    if not project_doc:
        return ""

    client_name = str(project_doc.get("client") or "").strip()
    if not client_name:
        return ""

    escaped_client = re.escape(client_name)
    async_customers_col = get_async_collection(DB_FINANCE, COL_CUSTOMERS)
    customer_doc = await async_customers_col.find_one(
        {
            "$or": [
                {"company_name": {"$regex": f"^{escaped_client}$", "$options": "i"}},
                {"name": {"$regex": f"^{escaped_client}$", "$options": "i"}},
            ]
        },
        max_time_ms=3000,
    )
    return _extract_client_variable_from_customer(customer_doc)


def _replace_live_link_respondent(live_link: str, sfwid: str, client_variable: str = "") -> str:
    """
    Replace the respondent placeholder in project live link with SFWID.

    Priority:
    1) Replace value of the configured client variable query param.
    2) Replace known placeholder tokens in URL text.
    3) If no client variable and common RID/PID param exists, replace that value.
    """
    link = str(live_link or "").strip()
    if not link or not sfwid:
        return link

    parsed = urlparse(link)
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    replaced = False
    normalized_var = _normalize_client_variable(client_variable)

    if normalized_var:
        updated_pairs = []
        for key, value in query_pairs:
            if key.lower() == normalized_var.lower():
                updated_pairs.append((key, sfwid))
                replaced = True
            else:
                updated_pairs.append((key, value))

        if not replaced:
            updated_pairs.append((normalized_var, sfwid))
            replaced = True

        query_pairs = updated_pairs
    else:
        fallback_keys = {"rid", "respondent_id", "respondentid", "pid"}
        updated_pairs = []
        for key, value in query_pairs:
            if key.lower() in fallback_keys and not replaced:
                updated_pairs.append((key, sfwid))
                replaced = True
            else:
                updated_pairs.append((key, value))
        query_pairs = updated_pairs

    rebuilt = urlunparse(parsed._replace(query=urlencode(query_pairs, doseq=True)))

    placeholder_tokens = (
        "{RID}",
        "{rid}",
        "{{RID}}",
        "{{rid}}",
        "[RID]",
        "[rid]",
        "{PID}",
        "{pid}",
        "[%PID%]",
        "{RESPONDENT_ID}",
        "{respondent_id}",
        "{respondentId}",
        "{SFWID}",
        "{sfwid}",
    )

    for token in placeholder_tokens:
        if token in rebuilt:
            rebuilt = rebuilt.replace(token, sfwid)
            replaced = True

    return rebuilt if replaced else link


_PANEL_PLACEHOLDERS = {"{PANEL}", "[PANEL]", "[%PANEL%]", "%PANEL%", "[PANEL%]", "{PANELIST}", "[PANELIST]"}


def _panel_signed_redirect(redirect_url: str, traffic_record: Dict[str, Any]) -> str:
    """For SurveyFieldwork Panel members: encrypt rid (AES-256-GCM, REDIRECT_TOKEN_SECRET) and
    add panel=, as the Panel's /api/surveys/redirect/* expects. A plain rid there is rejected
    with "Invalid redirect token". Anyone else's URL is returned unchanged."""
    raw_panel = traffic_record.get("panelId") or (traffic_record.get("params") or {}).get("panel") or ""
    panel_id = str(raw_panel).strip()[:50]
    if not panel_id or panel_id.upper() in _PANEL_PLACEHOLDERS:
        return redirect_url
    import base64
    from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    parsed = urlparse(redirect_url)
    params = parse_qs(parsed.query, keep_blank_values=True)
    secret_hex = os.environ.get("REDIRECT_TOKEN_SECRET", "")
    rid_val = (params.get("rid") or [""])[0]
    if rid_val and secret_hex and len(secret_hex) == 64:
        try:
            nonce = os.urandom(12)
            ct = AESGCM(bytes.fromhex(secret_hex)).encrypt(nonce, rid_val.encode(), None)
            params["rid"] = [base64.urlsafe_b64encode(nonce + ct).decode().rstrip("=")]
        except Exception as enc_err:
            print(f"WARNING: rid encryption failed: {enc_err}")
    params["panel"] = [panel_id]
    return urlunparse(parsed._replace(query=urlencode({k: v[0] for k, v in params.items()})))


async def _build_project_entry_link(project_doc: Dict[str, Any], rid: str) -> tuple:
    """(client live link with this RID injected, client variable used)."""
    try:
        client_variable = await asyncio.wait_for(
            _resolve_project_client_variable_async(project_doc), timeout=4.0
        )
    except asyncio.TimeoutError:
        print("[warn] Client variable lookup timed out — proceeding without it")
        client_variable = ""
    base_live_link = project_doc.get("liveLink") or project_doc.get("clientLink") or ""
    return _replace_live_link_respondent(base_live_link, rid, client_variable), client_variable


async def _routing_entry_link(project_doc: Dict[str, Any], rid: str) -> str:
    return (await _build_project_entry_link(project_doc, rid))[0]


async def _refresh_ad_sources() -> None:
    """Ad Traffic sources registry (services/ad_sources.py): reload admin edits, at most once a minute."""
    try:
        await ad_sources.refresh(get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).database)
    except Exception as e:
        print(f"[warn] ad sources refresh skipped: {e}")


async def _resolve_vendor_async(vendor_id: Any) -> Optional[Dict[str, Any]]:
    """Resolve vendor by ID with int/string fallback."""
    if vendor_id is None:
        return None

    async_vendors_col = get_async_vendors_collection()
    vendor = await async_vendors_col.find_one({"vid": vendor_id})
    if vendor:
        return vendor

    if isinstance(vendor_id, str) and vendor_id.isdigit():
        return await async_vendors_col.find_one({"vid": int(vendor_id)})
    if isinstance(vendor_id, int):
        return await async_vendors_col.find_one({"vid": str(vendor_id)})
    return None


def _build_vendor_redirect_url(
    vendor_doc: Optional[Dict[str, Any]],
    redirect_fields: List[str],
    fallback_url: str,
    respondent_id: str,
) -> str:
    """Build vendor redirect URL and append respondent ID using vendor variable."""
    base_url = ""
    vendor_variable = "id"

    if vendor_doc:
        vendor_variable = str(vendor_doc.get("vendorVariable") or "id").strip() or "id"
        for field in redirect_fields:
            urls = vendor_doc.get(field, [])
            if isinstance(urls, list):
                candidate = next((u.strip() for u in urls if u and str(u).strip()), "")
            elif isinstance(urls, str):
                candidate = urls.strip()
            else:
                candidate = ""
            if candidate:
                base_url = candidate
                break

    if not base_url:
        base_url = fallback_url

    if not respondent_id:
        return base_url

    if base_url.endswith(f"&{vendor_variable}=") or base_url.endswith(f"?{vendor_variable}="):
        return f"{base_url}{respondent_id}"
    if f"&{vendor_variable}=" in base_url or f"?{vendor_variable}=" in base_url:
        separator = "&" if "?" in base_url else "?"
        return f"{base_url}{separator}{vendor_variable}={respondent_id}"
    separator = "&" if "?" in base_url else "?"
    return f"{base_url}{separator}{vendor_variable}={respondent_id}"


# ============================================
# CINT FALLBACK HELPERS (module-level)
# ============================================
# Map 2-letter country code to CINT CountryLanguageID
CINT_COUNTRY_LANGUAGE_MAP = {
    "us": 9, "gb": 8, "uk": 8, "in": 7, "au": 5, "ca": 6,
    "de": 4, "fr": 5, "es": 6, "mx": 115, "br": 108, "it": 11,
    "nl": 10, "za": 49, "sg": 50, "nz": 57, "ph": 58, "ie": 43,
}

CINT_API_BASE = "https://api.samplicio.us"
CINT_CALLBACK_BASE = "https://torpedo.cogentixresearch.com"

# ============== SHARED HTTP CLIENT (Connection Pooling) ==============
# Reuse connections across requests instead of creating new client per call
_cint_http_client: Optional[httpx.Client] = None

_cint_async_client: Optional[httpx.AsyncClient] = None
_cpx_async_client: Optional[httpx.AsyncClient] = None

def _get_cint_async_client() -> httpx.AsyncClient:
    """Get or create a shared httpx.AsyncClient for CINT with connection pooling."""
    global _cint_async_client
    if _cint_async_client is None or _cint_async_client.is_closed:
        _cint_async_client = httpx.AsyncClient(
            timeout=15.0,
            limits=httpx.Limits(
                max_connections=1000,       # High connection limit for 10k users
                max_keepalive_connections=200,
                keepalive_expiry=60
            ),
            follow_redirects=False
        )
    return _cint_async_client


def _get_cpx_async_client() -> httpx.AsyncClient:
    """Get or create a shared httpx.AsyncClient for CPX with connection pooling."""
    global _cpx_async_client
    if _cpx_async_client is None or _cpx_async_client.is_closed:
        _cpx_async_client = httpx.AsyncClient(
            timeout=10.0,
            limits=httpx.Limits(
                max_connections=1000,
                max_keepalive_connections=200,
                keepalive_expiry=60
            ),
            follow_redirects=False
        )
    return _cpx_async_client


def _get_cint_client() -> httpx.Client:
    """Get or create a shared httpx.Client with connection pooling."""
    global _cint_http_client
    if _cint_http_client is None or _cint_http_client.is_closed:
        _cint_http_client = httpx.Client(
            timeout=5.0,
            limits=httpx.Limits(
                max_connections=20,
                max_keepalive_connections=10,
                keepalive_expiry=30
            ),
            follow_redirects=False
        )
    return _cint_http_client


def _cint_price(survey: dict) -> float:
    """Price per complete (USD) of an offerwall survey. Cint sends it as
    RPI = {"value": "0.85", "currency_code": "USD"}; older payloads had CPI / payout.
    Read only CPI / payout before 2026-10-22, every survey priced at $0 and failed
    the CPI floor (0/297 India surveys passed), so the Cint fallback never sent anyone."""
    for key in ("CPI", "payout", "RPI"):
        value = survey.get(key)
        if isinstance(value, dict):
            value = value.get("value")
        try:
            price = float(value)
        except (TypeError, ValueError):
            continue
        if price > 0:
            return price
    return 0.0


# What the SurveyFieldwork Panel pays a member for a complete, in USD, by survey
# length (copy of sfw_panel backend/src/config/currency.js, owner 2026-10-14:
# 100 points = Rs 10 / GBP 1 / USD 1; GBP and INR at its fixed rates). A panel
# member is only offered a Cint survey that pays us more than we pay them.
_PANEL_PAY_USD_BY_LOI = {
    "IN": [(5, 5 / 96.73), (10, 8 / 96.73), (15, 12 / 96.73), (20, 15 / 96.73), (30, 20 / 96.73), (10**6, 25 / 96.73)],
    "UK": [(5, 0.25 * 127.89 / 96.73), (10, 0.40 * 127.89 / 96.73), (15, 0.60 * 127.89 / 96.73),
           (20, 0.80 * 127.89 / 96.73), (30, 1.00 * 127.89 / 96.73), (10**6, 1.25 * 127.89 / 96.73)],
    "US": [(5, 0.25), (10, 0.40), (15, 0.60), (20, 0.80), (30, 1.00), (10**6, 1.25)],
}
PANEL_VENDOR_IDS = {v.strip() for v in os.getenv("SFW_PANEL_VENDOR_IDS", "2656").split(",") if v.strip()}


def _panel_member_price_floor(country: str):
    """Minimum Cint price for a panel member's survey: their reward x margin (default 1.2)."""
    table = _PANEL_PAY_USD_BY_LOI.get("UK" if (country or "").upper() == "GB" else (country or "").upper(),
                                      _PANEL_PAY_USD_BY_LOI["US"])
    margin = float(os.getenv("PANEL_CINT_MARGIN", "1.2"))

    def floor(survey: dict) -> float:
        try:
            loi = float(survey.get("LengthOfInterview") or survey.get("BidLengthOfInterview") or 0)
        except (TypeError, ValueError):
            loi = 0
        loi = loi if loi > 0 else 30  # unknown length: price it as a long survey
        return next(pay for max_loi, pay in table if loi <= max_loi) * margin
    return floor


def _apply_cint_quality_filter(surveys: list, respondent_age: Optional[int] = None, relaxed: bool = False) -> list:
    """
    Filter an offerwall survey list by IR/conversion quality floors and optional age qualification.

    Falls back gracefully: strict(quality+age) -> age+CPI -> quality-only.
    Pass 4 (fully unfiltered) is intentionally omitted -- sending traffic to surveys below all
    quality floors damages panel quality and conversion metrics.

    relaxed=True: uses lower floors intended for the CPX-terminated fallback path where any
    survey is better than terminating the respondent (e.g. India CPI is naturally low).
    """
    if relaxed:
        min_ir = int(os.getenv("MIN_CINT_FALLBACK_IR", "0"))
        min_conv = float(os.getenv("MIN_CINT_FALLBACK_CONV", "0"))
        min_cpi = float(os.getenv("MIN_CINT_FALLBACK_CPI", "0.05"))
    else:
        min_ir = int(os.getenv("MIN_CINT_IR", "15"))
        min_conv = float(os.getenv("MIN_CINT_CONVERSION", "0.10"))
        min_cpi = float(os.getenv("MIN_CINT_CPI", "0.75"))

    def _passes_quality(s: dict) -> bool:
        ir = float(s.get("IR") or s.get("BidIncidence") or 0)
        conv = float(s.get("Conversion") or 1.0)  # default 1.0 when absent -- no conversion penalty
        cpi = _cint_price(s)
        return ir >= min_ir and conv >= min_conv and cpi >= min_cpi

    def _passes_cpi(s: dict) -> bool:
        """Minimal CPI floor -- always enforced even in relaxed passes."""
        return _cint_price(s) >= min_cpi

    def _passes_age(s: dict) -> bool:
        """Filter by survey_qualifications age precode (question_id 42). Skip if no qual data."""
        if respondent_age is None:
            return True
        for q in (s.get("survey_qualifications") or []):
            qid = q.get("question_id") or q.get("QuestionID")
            if qid == 42:
                precodes = q.get("precodes") or q.get("PreCodes") or []
                if precodes and str(respondent_age) not in [str(p) for p in precodes]:
                    return False
        return True

    total = len(surveys)
    print(f"   CINT quality filter: {total} input surveys, thresholds IR>={min_ir}% conv>={min_conv} CPI>=${min_cpi}, age={respondent_age}")

    # Pass 1 -- strict: quality + age
    strict = [s for s in surveys if _passes_quality(s) and _passes_age(s)]
    if strict:
        print(f"   CINT filter pass 1 (strict): {len(strict)}/{total} candidates")
        return strict

    # Pass 2 -- relax IR/conv floors, keep CPI floor + age constraint
    if respondent_age is not None:
        age_cpi = [s for s in surveys if _passes_cpi(s) and _passes_age(s)]
        if age_cpi:
            print(f"   CINT filter pass 2 (age+CPI): {len(age_cpi)}/{total} candidates (IR/conv floors relaxed)")
            return age_cpi

    # Pass 3 -- keep quality floor, drop age constraint
    quality_only = [s for s in surveys if _passes_quality(s)]
    if quality_only:
        print(f"   CINT filter pass 3 (quality-only): {len(quality_only)}/{total} candidates (age constraint dropped)")
        return quality_only

    # No surveys pass any floor -- return empty (do NOT fall back to unfiltered pool)
    print(f"   CINT filter: 0/{total} surveys pass quality floors -- no candidates (refusing unfiltered fallback)")
    return []

def _score_cint_survey(survey: dict, respondent_age: Optional[int] = None) -> float:
    """Score a CINT survey for smart ordering (higher = better completion chance).

    Weights (configurable via env vars):
      - Functional conversion (45): global until 20 internal sessions, then internal
      - RPCM = RPC / LOI (25): revenue per respondent-minute
      - CPI (15): absolute payout value
      - LOI penalty (-10): penalize long surveys
      - TLOI penalty (-5): penalize surveys with late terminations (TLOI > 50% of LOI)
      - Buyer score (+5): bonus for historically high-converting buyers
      - Age-match bonus (+5): additional boost when age precodes match respondent
    """
    loi = float(survey.get("LengthOfInterview") or survey.get("LOI") or survey.get("BidLengthOfInterview") or 10)
    rpc = float(survey.get("RevenuePerClick") or survey.get("RPC") or 0)
    cpi = _cint_price(survey)
    global_conv = float(survey.get("Conversion") or 0)

    survey_num = str(survey.get("SurveyNumber") or "")
    metrics = _get_cint_metrics(survey_num) if survey_num else None

    # Fast-path: surveys marked inactive are guaranteed excluded from routing
    if metrics and metrics.get("survey_status") == "inactive":
        return -999.0
    # Fast-path: surveys excluded from the pool (eligibility layer) are never served
    if metrics and metrics.get("is_active_in_pool") is False:
        return -999.0

    # -- Functional conversion ------------------------------------------------
    # Use internal_conversion once >=20 qualifying sessions; else use global API data
    functional_conv = global_conv
    if metrics:
        internal_conv = metrics.get("internal_conversion")
        if internal_conv is not None:
            functional_conv = internal_conv

    # -- RPCM = Revenue Per Click / LOI ---------------------------------------
    rpcm = rpc / max(loi, 1.0)

    # -- Scoring weights (configurable via env vars) --------------------------
    w_conv  = float(os.getenv("CINT_SCORE_W_CONV",  "45"))
    w_rpcm  = float(os.getenv("CINT_SCORE_W_RPCM",  "25"))
    w_cpi   = float(os.getenv("CINT_SCORE_W_CPI",   "15"))
    w_loi   = float(os.getenv("CINT_SCORE_W_LOI",   "10"))
    w_tloi  = float(os.getenv("CINT_SCORE_W_TLOI",   "5"))
    w_buyer = float(os.getenv("CINT_SCORE_W_BUYER",  "5"))

    conv_score  = min(functional_conv, 1.0)
    rpcm_score  = min(rpcm / 0.20, 1.0)   # normalize: $0.20/min = full score
    cpi_score   = min(cpi / 5.0,  1.0)    # normalize: $5 CPI = full score
    loi_penalty = min(loi / 30.0, 1.0)    # normalize: 30+ min = full penalty

    # TLOI penalty: median term time > 50% of LOI signals late terminations
    tloi_penalty = 0.0
    if metrics:
        tloi = metrics.get("tloi")
        if tloi and tloi > 0 and loi > 0 and (tloi / loi) > 0.5:
            tloi_penalty = min(tloi / loi, 1.0)

    # Buyer score: rolling conversion from cint_buyer_stats cache
    buyer_bonus = 0.0
    buyer_name = (metrics.get("buyer_name") or "") if metrics else ""
    if buyer_name:
        buyer_stats = _get_buyer_stats(buyer_name)
        if buyer_stats:
            buyer_bonus = min(buyer_stats.get("conversion_rate", 0), 1.0)

    score = (
        w_conv  * conv_score
        + w_rpcm  * rpcm_score
        + w_cpi   * cpi_score
        - w_loi   * loi_penalty
        - w_tloi  * tloi_penalty
        + w_buyer * buyer_bonus
    )

    # Age-match bonus
    if respondent_age is not None:
        for q in (survey.get("survey_qualifications") or []):
            qid = q.get("question_id") or q.get("QuestionID")
            if qid == 42:
                precodes = q.get("precodes") or q.get("PreCodes") or []
                if precodes and str(respondent_age) in [str(p) for p in precodes]:
                    score += 5.0
                break

    return score

async def fetch_cint_offerwall_candidates(country_code: str, limit: int = 50, respondent_age: Optional[int] = None, relaxed: bool = False,
                                          price_floor=None) -> list:
    """
    Fetch live survey candidates for a country (Asynchronous).
    
    Uses the in-memory offerwall cache. Returns list of survey number strings.
    Applies IR/conversion quality floors and optional age pre-screening via
    _apply_cint_quality_filter before returning candidates.
    """
    import httpx
    
    cc = (country_code or "").lower()
    country_lang_id = CINT_COUNTRY_LANGUAGE_MAP.get(cc)
    
    # --- Try cache first (zero latency) ---
    try:
        try:
            from tasks.cint_survey_cleanup import get_cached_surveys_for_country, get_cached_offerwall
        except ImportError:
            from .tasks.cint_survey_cleanup import get_cached_surveys_for_country, get_cached_offerwall
        
        cache_info = get_cached_offerwall()
        
        if cache_info.get("last_updated") and country_lang_id:
            cached = get_cached_surveys_for_country(country_lang_id)
            if cached:
                cached = _apply_cint_quality_filter(cached, respondent_age, relaxed=relaxed)
                if price_floor:
                    cached = [x for x in cached if _cint_price(x) >= price_floor(x)]
                cached.sort(key=lambda s: _score_cint_survey(s, respondent_age), reverse=True)
                candidates = [str(s.get("SurveyNumber")) for s in cached[:limit] if s.get("SurveyNumber")]
                print(f"   ðŸ“¡ CINT offerwall (CACHED): {len(candidates)} candidates for country={cc} (cache age: {(datetime.utcnow() - cache_info['last_updated']).seconds}s)")
                return candidates
            else:
                print(f"   [warn] CINT cache: No surveys for CountryLanguageID={country_lang_id}, falling back to API")
        elif cache_info.get("last_updated") and not country_lang_id:
            # No country mapping — use all cached surveys
            all_surveys = cache_info.get("surveys", [])
            if all_surveys:
                all_surveys = _apply_cint_quality_filter(all_surveys, respondent_age, relaxed=relaxed)
                if price_floor:
                    all_surveys = [x for x in all_surveys if _cint_price(x) >= price_floor(x)]
                all_surveys.sort(key=lambda s: _score_cint_survey(s, respondent_age), reverse=True)
                candidates = [str(s.get("SurveyNumber")) for s in all_surveys[:limit] if s.get("SurveyNumber")]
                print(f"   ðŸ“¡ CINT offerwall (CACHED, all countries): {len(candidates)} candidates")
                return candidates
        else:
            print(f"   [warn] CINT cache empty/stale, falling back to direct API call")
    except Exception as cache_err:
        print(f"   [warn] Cache read error: {cache_err}, falling back to API")
    
    # --- Fallback: Direct API call ---
    api_key = os.getenv("CINT_API_KEY")
    supplier_code = os.getenv("CINT_SUPPLIER_CODE", "6777")
    
    if not api_key or not supplier_code:
        print("   âŒ CINT offerwall: Missing API_KEY or SUPPLIER_CODE")
        return []
    
    if not country_lang_id:
        print(f"   [warn] CINT offerwall: No CountryLanguageID mapping for '{cc}'")
    
    try:
        headers = {
            "Authorization": api_key,
            "Accept": "application/json",
        }
        url = f"{CINT_API_BASE}/Supply/v1/Surveys/AllOfferwall/{supplier_code}"
        
        client = _get_cint_async_client()
        resp = await client.get(url, headers=headers, timeout=10.0)
        
        if resp.status_code != 200:
            print(f"   âŒ CINT offerwall API: status={resp.status_code}")
            return []
        
        surveys = resp.json().get("Surveys", [])
        print(f"   ðŸ“¡ CINT offerwall (API): {len(surveys)} total surveys")
        
        # Filter by country
        if country_lang_id:
            filtered = [s for s in surveys if s.get("CountryLanguageID") == country_lang_id]
            print(f"   ðŸ“¡ CINT offerwall: {len(filtered)} surveys for CountryLanguageID={country_lang_id} (country={cc})")
        else:
            filtered = surveys
        
        if not filtered and country_lang_id:
            print(f"   WARNING: CINT offerwall has no surveys for country={cc} — aborting (no cross-country fallback)")
            return []

        if not filtered:
            print("   WARNING: CINT offerwall has no surveys available in response")
            return []
        
        filtered = _apply_cint_quality_filter(filtered, respondent_age, relaxed=relaxed)
        if price_floor:
            filtered = [x for x in filtered if _cint_price(x) >= price_floor(x)]
        filtered.sort(key=lambda s: _score_cint_survey(s, respondent_age), reverse=True)
        candidates = [str(s.get("SurveyNumber")) for s in filtered[:limit] if s.get("SurveyNumber")]
        print(f"   ðŸ“¡ CINT offerwall: Selected {len(candidates)} candidates")
        return candidates
        
    except Exception as e:
        print(f"   âŒ CINT offerwall error: {e}")
        return []


# US state 2-letter abbreviation â†’ Lucid/Cint profile variable 45 FIPS code
_US_STATE_FIPS: Dict[str, str] = {
    "AL": "1",  "AK": "2",  "AZ": "4",  "AR": "5",  "CA": "6",  "CO": "8",
    "CT": "9",  "DE": "10", "DC": "11", "FL": "12", "GA": "13", "HI": "15",
    "ID": "16", "IL": "17", "IN": "18", "IA": "19", "KS": "20", "KY": "21",
    "LA": "22", "ME": "23", "MD": "24", "MA": "25", "MI": "26", "MN": "27",
    "MS": "28", "MO": "29", "MT": "30", "NE": "31", "NV": "32", "NH": "33",
    "NJ": "34", "NM": "35", "NY": "36", "NC": "37", "ND": "38", "OH": "39",
    "OK": "40", "OR": "41", "PA": "42", "RI": "44", "SC": "45", "SD": "46",
    "TN": "47", "TX": "48", "UT": "49", "VT": "50", "VA": "51", "WA": "53",
    "WV": "54", "WI": "55", "WY": "56",
}

# ---------------------------------------------------------------------------
# India geo profiling: Cint question library, CountryLanguageID 7 (English - India),
# fetched from /Lookup/v1/QuestionLibrary on 2026-11-29.
#   79400 STANDARD_State_IN   "What state or union territory do you live in?"
#   79332 STANDARD_City_IN    "What city do you live in?" (109 cities + "Rest of India")
#   79365 STANDARD_Postal_Code_IN  PIN code (numeric open end)
# Keys are upper case with "&" written as "AND"; aliases cover ipinfo / old names.
# ---------------------------------------------------------------------------
_IN_STATE_QID = "79400"
_IN_CITY_QID = "79332"
_IN_PIN_QID = "79365"
_IN_CITY_REST = "64"   # "Rest of India": a known city that is not on the list

_IN_STATE_PRECODES: Dict[str, str] = {
    "ANDAMAN AND NICOBAR ISLANDS": "1",
    "ANDHRA PRADESH": "2",
    "ARUNACHAL PRADESH": "3",
    "ASSAM": "4",
    "BIHAR": "5",
    "CHANDIGARH": "6",
    "CHHATTISGARH": "7",
    "DADRA AND NAGAR HAVELI": "8",
    "DADRA AND NAGAR HAVELI AND DAMAN AND DIU": "8",
    "DAMAN AND DIU": "9",
    "DELHI": "10",
    "GOA": "11",
    "GUJARAT": "12",
    "HARYANA": "13",
    "HIMACHAL PRADESH": "14",
    "JAMMU AND KASHMIR": "15",
    "JHARKHAND": "16",
    "KARNATAKA": "17",
    "KERALA": "18",
    "LADAKH": "15",
    "LAKSHADWEEP": "19",
    "MADHYA PRADESH": "20",
    "MAHARASHTRA": "21",
    "MANIPUR": "22",
    "MEGHALAYA": "23",
    "MIZORAM": "24",
    "NAGALAND": "25",
    "NATIONAL CAPITAL TERRITORY OF DELHI": "10",
    "NCT OF DELHI": "10",
    "NEW DELHI": "10",
    "ODISHA": "26",
    "ORISSA": "26",
    "PONDICHERRY": "27",
    "PUDUCHERRY": "27",
    "PUNJAB": "28",
    "RAJASTHAN": "29",
    "SIKKIM": "30",
    "TAMIL NADU": "31",
    "TELANGANA": "36",
    "TRIPURA": "32",
    "UTTAR PRADESH": "33",
    "UTTARAKHAND": "34",
    "UTTARANCHAL": "34",
    "WEST BENGAL": "35",
}

_IN_CITY_PRECODES: Dict[str, str] = {
    "AGRA": "1",
    "AHMEDABAD": "2",
    "AJMER": "3",
    "ALIGARH": "4",
    "ALLAHABAD": "5",
    "AMRAVATI": "6",
    "AMRITSAR": "7",
    "ASANSOL": "79",
    "AURANGABAD": "8",
    "BANGALORE": "9",
    "BAREILLY": "10",
    "BELAGAVI": "11",
    "BELGAUM": "11",
    "BENGALURU": "9",
    "BHAVNAGAR": "12",
    "BHILAI": "80",
    "BHIWANDI": "81",
    "BHOPAL": "13",
    "BHUBANESHWAR": "82",
    "BHUBANESWAR": "82",
    "BIJAPUR": "83",
    "BIKANER": "14",
    "BILASPUR": "84",
    "BOKARO": "85",
    "BOMBAY": "53",
    "CALCUTTA": "41",
    "CALICUT": "45",
    "CHANDIGARH": "15",
    "CHENNAI": "16",
    "COCHIN": "95",
    "COIMBATORE": "17",
    "CUTTACK": "18",
    "DEHRADUN": "19",
    "DELHI": "78",
    "DHANBAD": "20",
    "DHARWAD": "86",
    "DURGAPUR": "87",
    "ERNAKULAM": "95",
    "ERODE": "21",
    "FARIDABAD": "22",
    "FIROZABAD": "23",
    "GHAZIABAD": "24",
    "GOA": "88",
    "GORAKHPUR": "25",
    "GULBARGA": "26",
    "GUNTUR": "27",
    "GURGAON": "28",
    "GURUGRAM": "28",
    "GUWAHATI": "89",
    "GWALIOR": "29",
    "HAMIRPUR": "90",
    "HUBBALLI": "91",
    "HUBLI": "91",
    "HYDERABAD": "30",
    "INDORE": "31",
    "JABALPUR": "32",
    "JAIPUR": "33",
    "JALANDHAR": "34",
    "JAMMU": "35",
    "JAMNAGAR": "36",
    "JAMSHEDPUR": "92",
    "JHANSI": "37",
    "JODHPUR": "38",
    "KAKINADA": "93",
    "KALABURAGI": "26",
    "KANNUR": "39",
    "KANPUR": "94",
    "KOCHI": "95",
    "KOLHAPUR": "40",
    "KOLKATA": "41",
    "KOLLAM": "42",
    "KOTA": "43",
    "KOTTAYAM": "44",
    "KOZHIKODE": "45",
    "KURNOOL": "46",
    "LUCKNOW": "47",
    "LUDHIANA": "48",
    "MADRAS": "16",
    "MADURAI": "49",
    "MALAPPURAM": "50",
    "MANGALORE": "96",
    "MANGALURU": "96",
    "MATHURA": "97",
    "MEERUT": "51",
    "MORADABAD": "52",
    "MUMBAI": "53",
    "MYSORE": "54",
    "MYSURU": "54",
    "NAGPUR": "55",
    "NANDED": "98",
    "NASHIK": "56",
    "NELLORE": "57",
    "NEW DELHI": "78",
    "NOIDA": "99",
    "PALAKKAD": "58",
    "PATNA": "59",
    "PONDICHERRY": "100",
    "PRAYAGRAJ": "5",
    "PUDUCHERRY": "100",
    "PUNE": "60",
    "PURULIA": "101",
    "RAIPUR": "61",
    "RAJAHMUNDRY": "102",
    "RAJKOT": "62",
    "RANCHI": "63",
    "ROURKELA": "103",
    "SALEM": "65",
    "SANGLI": "66",
    "SHIMLA": "104",
    "SILIGURI": "105",
    "SOLAPUR": "67",
    "SRINAGAR": "68",
    "SURAT": "69",
    "THIRUVANANTHAPURAM": "70",
    "THRISSUR": "71",
    "TIRUCHIRAPPALLI": "72",
    "TIRUPPUR": "106",
    "TRICHY": "72",
    "TRIVANDRUM": "70",
    "UJJAIN": "73",
    "VADODARA": "74",
    "VARANASI": "75",
    "VASAI": "107",
    "VASAI-VIRAR": "107",
    "VELLORE": "108",
    "VIJAYAPURA": "83",
    "VIJAYAWADA": "109",
    "VIRAR": "107",
    "VISAKHAPATNAM": "76",
    "VIZAG": "76",
    "WARANGAL": "77",
}


def _in_geo_key(name: str) -> str:
    return re.sub(r"\s+", " ", str(name or "").upper().replace("&", " AND ")).strip()


def _build_geo_profiling_params(
    country_code: str,
    ip_region: str,
    ip_postal: str,
    ip_city: str = "",
) -> Dict[str, str]:
    """
    Build Cint entry-link profile variable parameters from IP-resolved geo data.

    Lucid/Cint standard profile variable IDs used here:
      45  = US State  (FIPS integer code, e.g. CA â†’ 6)
      47  = US Zip Code (5-digit string)
      _IN_STATE_QID = India State  (fill precode map to activate)
      _IN_CITY_QID  = India City   (fill precode map to activate)

    Other countries: country is already handled via CountryLanguageID survey selection;
    state/city variables vary per country and are added here as confirmed.
    """
    params: Dict[str, str] = {}
    cc = (country_code or "").strip().upper()
    region = (ip_region or "").strip().upper()
    postal = (ip_postal or "").strip()

    if cc == "US":
        fips = _US_STATE_FIPS.get(region)
        if fips:
            params["45"] = fips
            print(f"   ðŸ“ Geo profiling: US state {region} â†’ variable 45 = {fips}")
        if postal and postal[:5].isdigit():
            params["47"] = postal[:5]
            print(f"   ðŸ“ Geo profiling: US zip â†’ variable 47 = {postal[:5]}")

    elif cc == "IN":
        state_precode = _IN_STATE_PRECODES.get(_in_geo_key(ip_region))
        if state_precode:
            params[_IN_STATE_QID] = state_precode
        elif ip_region:
            print(f"   [warn]  Geo profiling: IN state {ip_region!r} has no Cint code")
        if ip_city:
            params[_IN_CITY_QID] = _IN_CITY_PRECODES.get(_in_geo_key(ip_city), _IN_CITY_REST)
        pin = re.sub(r"\D", "", postal)
        if len(pin) == 6:
            params[_IN_PIN_QID] = pin
        if params:
            print(f"   Geo profiling: IN {ip_region}/{ip_city}/{pin or '-'} -> {params}")

    return params


def _derive_cint_profiling_params(
    birthday_day: Optional[int] = None,
    birthday_month: Optional[int] = None,
    birthday_year: Optional[int] = None,
    gender: str = "",
    extra_profile_params: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """
    Build CINT profile variable parameters from respondent profile data.

    Known CINT/Lucid profile IDs:
    - 42: Age (computed from DOB)
    - 43: Gender (1=Male, 2=Female, 3=Other/NA)
    - 45: US State (FIPS code, set via _build_geo_profiling_params)
    - 47: US Zip Code (set via _build_geo_profiling_params)
    """
    params: Dict[str, str] = {}

    if isinstance(extra_profile_params, dict):
        for raw_key, raw_value in extra_profile_params.items():
            key = str(raw_key).strip() if raw_key is not None else ""
            value = str(raw_value).strip() if raw_value is not None else ""
            if key and value:
                params[key] = value

    if "42" not in params and birthday_day and birthday_month and birthday_year:
        try:
            today = datetime.utcnow().date()
            age = today.year - birthday_year - (
                (today.month, today.day) < (birthday_month, birthday_day)
            )
            if 13 <= age <= 100:
                params["42"] = str(age)
        except Exception:
            pass

    if "43" not in params and gender:
        gender_norm = str(gender).strip().lower()
        gender_map = {
            "m": "1",
            "male": "1",
            "1": "1",
            "f": "2",
            "female": "2",
            "2": "2",
            "o": "3",
            "other": "3",
            "non-binary": "3",
            "nonbinary": "3",
            "3": "3",
        }
        mapped = gender_map.get(gender_norm)
        if mapped:
            params["43"] = mapped

    return params


def _build_cint_entry_link(
    live_link: str,
    hashed_pid: str,
    mid: str,
    user_email: str = "",
    profiling_params: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Build a complete, correctly signed CINT entry link.

    Per Cint documentation the entry link must include:
      - SID   : returned in live_link from the Create-Link API
      - PID   : unique respondent identifier (we use SHA-256 of traffic_id)
      - MID   : unique session identifier (new UUID per session)
      - profile variables (optional): e.g. 42=AGE, 43=GENDER
      - cint_email : respondent email, hex-encoded SHA-256 hash (required)
      - hash  : HMAC-SHA1 of the full URL (minus &hash=…) signed with the
                Encryption Secret Key, then base64-url-safe encoded.

    The hash MUST be the last query parameter.
    """
    secret_key = os.getenv("CINT_WEBHOOK_SECRET", "")
    if not secret_key:
        print("   [warn] CINT_WEBHOOK_SECRET not set — entry link will be missing hash")

    # live_link already ends with "&PID=" or "?SID=…&PID="
    # We strip any trailing "&PID=" suffix that the API may have appended so
    # we can build the complete param string ourselves.
    base = live_link
    for suffix in ("&PID=", "?PID="):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break

    # Determine right separator after existing base
    sep = "&" if "?" in base else "?"

    # --- Required parameters ---
    # PID may only contain alphanumeric, underscore, dash (max 128 chars)
    # We truncate the 64-char hex SHA-256 to 64 chars (always safe)
    pid_value = hashed_pid[:64]

    # MID: unique per session, alphanumeric/underscore/dash, max 128 chars
    mid_value = mid[:128]

    # cint_email: SHA-256 of the lowercase email, 64-char hex string
    if user_email:
        email_hash = hashlib.sha256(user_email.lower().strip().encode("utf-8")).hexdigest()
    else:
        # Cint requires a real email — if missing, omit the parameter
        # rather than sending a dummy/invalid hash.
        email_hash = ""

    query_items: List[tuple[str, str]] = [
        ("PID", pid_value),
        ("MID", mid_value),
    ]

    if email_hash:
        query_items.append(("cint_email", email_hash))

    if profiling_params:
        reserved = {"pid", "mid", "cint_email", "hash"}
        for raw_key, raw_value in sorted(profiling_params.items(), key=lambda kv: str(kv[0])):
            key = str(raw_key).strip() if raw_key is not None else ""
            value = str(raw_value).strip() if raw_value is not None else ""
            if not key or not value:
                continue
            if key.lower() in reserved:
                continue
            query_items.append((key, value))

    url_no_hash = f"{base}{sep}{urlencode(query_items)}"

    # Add trailing & before hashing as per Cint requirements
    url_to_hash = url_no_hash + "&"

    # --- Hash signature (REQUIRED, must be last) ---
    if secret_key:
        sig = hmac.new(
            secret_key.encode("utf-8"),
            url_to_hash.encode("utf-8"),
            hashlib.sha1
        ).digest()
        # Use URL-safe Base64 without padding as per Cint documentation
        hash_value = base64.urlsafe_b64encode(sig).decode("utf-8").rstrip("=")
        entry_url = f"{url_to_hash}hash={hash_value}"
    else:
        entry_url = url_no_hash

    # Safety guard: redirect URL limit per CINT docs is 2999 chars
    if len(entry_url) > 2999:
        print(f"   [warn] CINT entry link exceeds 2999 chars ({len(entry_url)}) — truncation risk!")

    return entry_url


async def create_cint_entry_link(
    survey_id: str,
    traffic_id: str,
    user_email: str = "",
    profiling_params: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Create a respondent-specific CINT entry link (Asynchronous).

    Builds a fully-compliant Cint Exchange entry link that includes:
      PID, MID, optional profile vars (42/43/etc), cint_email,
      and the mandatory HMAC-SHA1 hash signature.

    Returns the full respondent-specific URL, or empty string on failure.
    """
    
    # Quick cache check — skip surveys that dropped from the offerwall
    try:
        try:
            from tasks.cint_survey_cleanup import is_survey_live
        except ImportError:
            from .tasks.cint_survey_cleanup import is_survey_live
        
        if not is_survey_live(str(survey_id)):
            print(f"   WARNING: CINT survey {survey_id} not in offerwall cache - proceeding with API create attempt")
    except Exception:
        pass  # Cache unavailable — proceed anyway
    
    api_key = os.getenv("CINT_API_KEY")
    supplier_code = os.getenv("CINT_SUPPLIER_CODE", "6777")
    
    if not api_key or not supplier_code:
        print(f"   âŒ CINT entry link: Missing credentials (API_KEY={'set' if api_key else 'MISSING'}, SUPPLIER_CODE={supplier_code})")
        return ""
    
    headers = {
        "Authorization": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    
    # Callback URLs with [%PID%] placeholder — CINT replaces with our hashed PID
    # DefaultLink: where CINT sends respondent on survey error/closed — terminates back to us
    callback_base = CINT_CALLBACK_BASE
    create_payload = {
        "SupplierLinkTypeCode": "OWS",
        "TrackingTypeCode": "NONE",
        "DefaultLink": f"{callback_base}/cint-response?status=terminate&pid=[%PID%]&mid=[%MID%]&reason=default_link",
        "SuccessLink": f"{callback_base}/cint-response?status=complete&pid=[%PID%]&mid=[%MID%]&revenue=[%REVENUE%]",
        "FailureLink": f"{callback_base}/cint-response?status=terminate&pid=[%PID%]&mid=[%MID%]",
        "OverQuotaLink": f"{callback_base}/cint-response?status=quota_full&pid=[%PID%]&mid=[%MID%]",
        "QualityTerminationLink": f"{callback_base}/cint-response?status=quality_terminate&pid=[%PID%]&mid=[%MID%]",
    }
    
    live_link = ""
    
    try:
        client = _get_cint_async_client()
        # Step 1: Try to create SupplierLink (10s timeout for speed)
        create_url = f"{CINT_API_BASE}/Supply/v1/SupplierLinks/Create/{survey_id}/{supplier_code}"
        
        # Log full request payload
        print(f"   ðŸ“¤ CINT SupplierLinks/Create REQUEST (ASYNC):")
        print(f"      URL: {create_url}")
        
        resp = await client.post(create_url, json=create_payload, headers=headers, timeout=10.0)
        
        # Log full response
        print(f"   ðŸ“¥ CINT SupplierLinks/Create RESPONSE:")
        print(f"      Status: {resp.status_code}")
        try:
            resp_body = resp.json()
            print(f"      Body: {resp_body}")
        except Exception:
            print(f"      Body (raw): {resp.text[:500]}")
            resp_body = {}
        
        if resp.status_code in (200, 201):
            sl = resp_body.get("SupplierLink", {})
            live_link = sl.get("LiveLink", "")
            print(f"   [ok] CINT SupplierLink CREATED for survey {survey_id}")
            print(f"      LiveLink: {live_link}")
            print(f"      CPI: {sl.get('CPI')}")
        
        elif resp.status_code == 409:
            # Already exists — GET existing link
            get_url = f"{CINT_API_BASE}/Supply/v1/SupplierLinks/BySurveyNumber/{survey_id}/{supplier_code}"
            print(f"   ðŸ“¤ CINT SupplierLink already exists (409), fetching: GET {get_url}")
            get_resp = await client.get(get_url, headers=headers, timeout=10.0)
            
            print(f"   ðŸ“¥ CINT GET SupplierLink RESPONSE: Status={get_resp.status_code}")
            try:
                get_body = get_resp.json()
                print(f"      Body: {get_body}")
            except Exception:
                get_body = {}
                print(f"      Body (raw): {get_resp.text[:500]}")
            
            if get_resp.status_code == 200:
                sl = get_body.get("SupplierLink", {})
                live_link = sl.get("LiveLink", "")
                
                # Check if existing link has wrong DefaultLink — update if needed
                existing_default = sl.get("DefaultLink", "")
                if existing_default and "cint-response" not in existing_default:
                    print(f"   [warn] Existing SupplierLink has wrong DefaultLink: {existing_default}")
                    print(f"   ðŸ”„ Updating SupplierLink with correct redirect URLs...")
                    update_url = f"{CINT_API_BASE}/Supply/v1/SupplierLinks/Update/{survey_id}/{supplier_code}"
                    update_resp = await client.put(update_url, json=create_payload, headers=headers, timeout=10.0)
                    print(f"   ðŸ“¥ CINT SupplierLink UPDATE: Status={update_resp.status_code}")
                
                print(f"   [ok] CINT SupplierLink EXISTS for survey {survey_id}")
                print(f"      LiveLink: {live_link}")
            else:
                print(f"   âŒ CINT GET SupplierLink failed: status={get_resp.status_code}")
        
        elif resp.status_code == 404:
            print(f"   âŒ CINT survey {survey_id} not found (404) — survey closed")
        else:
            print(f"   âŒ CINT SupplierLink Create failed: status={resp.status_code}")
        
        if live_link:
            # PID: SHA-256 of traffic_id (unique, persistent respondent identifier)
            hashed_pid = hashlib.sha256(traffic_id.encode()).hexdigest()

            # MID: unique per-session identifier (new UUID each time)
            mid = uuid.uuid4().hex

            # Build the complete, signed entry link
            entry_url = _build_cint_entry_link(
                live_link,
                hashed_pid,
                mid,
                user_email,
                profiling_params=profiling_params,
            )
            if profiling_params:
                print(f"   CINT profiling params passed: {profiling_params}")
            print(f"   CINT entry link (signed): {entry_url}")

            # Pacing: increment active entrants counter
            try:
                _pacing_col = get_async_collection("cint_research", "cint_metrics")
                await _pacing_col.update_one(
                    {"survey_id": str(survey_id)},
                    {"$inc": {"current_active_entrants": 1}},
                    upsert=True,
                )
            except Exception:
                pass  # non-critical

            # CRITICAL: Store the hashed PID in the traffic record so /cint-response
            # can look up the record when CINT sends [%PID%] back in the callback URL.
            # Without this, all respondents stay INCOMPLETE forever.
            try:
                async_url_collection = get_async_url_parameters_collection()
                await async_url_collection.update_one(
                    {"_id": ObjectId(traffic_id)},
                    {"$set": {
                        "cint_hashed_pid": hashed_pid,
                        "cint_mid": mid,
                        "cint_profiling_params": profiling_params or {},
                        "updatedAt": datetime.utcnow().isoformat()
                    }}
                )
                print(f"   ðŸ’¾ Stored cint_hashed_pid={hashed_pid[:16]}... mid={mid[:8]}... for traffic_id={traffic_id}")
            except Exception as store_err:
                print(f"   [warn] Failed to store cint_hashed_pid (non-fatal): {store_err}")
            
            return entry_url
        
        return ""
        
    except Exception as e:
        print(f"   âŒ CINT entry link error for survey {survey_id}: {e}")
        return ""


def _get_respondent_geo_country(traffic_record: dict) -> str:
    """Return GeoIP-verified country code, falling back to declared countryCode."""
    return traffic_record.get("geoIpCountry") or traffic_record.get("countryCode", "")


async def get_random_cint_fallback_link(traffic_record: dict, traffic_id: str) -> dict:
    """
    Pick ONE random CINT survey that fits the respondent's country and create an entry link.
    
    This replaces the old waterfall logic (which tried up to 5 surveys sequentially).
    Now we simply pick a random survey from the offerwall, create an entry link,
    and if it fails we give up and redirect to the vendor terminate URL.
    
    Returns: {"survey_id": str, "entry_link": str} or None
    """
    # Use GeoIP-verified country to avoid CINT GeoIP mismatch terminations
    country_code = _get_respondent_geo_country(traffic_record)
    declared_country = traffic_record.get("countryCode", "")
    if country_code != declared_country and declared_country:
        print(f"   ðŸŒ CINT fallback: using geoIpCountry={country_code!r} (declared countryCode={declared_country!r})")

    user_email = traffic_record.get("email", "")
    profiling_data = traffic_record.get("profilingData", {}) or {}

    cint_profiling_params = (
        traffic_record.get("cint_profiling_params")
        or profiling_data.get("cint_profile_params")
        or {}
    )
    if not cint_profiling_params:
        cint_profiling_params = _derive_cint_profiling_params(
            birthday_day=profiling_data.get("birthday_day"),
            birthday_month=profiling_data.get("birthday_month"),
            birthday_year=profiling_data.get("birthday_year"),
            gender=profiling_data.get("gender", ""),
        )

    # Extract respondent age for demographic pre-screening
    respondent_age = None
    age_str = cint_profiling_params.get("42", "")
    if age_str:
        try:
            respondent_age = int(age_str)
        except (ValueError, TypeError):
            pass

    try:
        # Fetch live candidates from the CINT offerwall (uses cache when available)
        # relaxed=True: use lower quality floors (CPI>=0.05, IR>=0) so low-CPI
        # markets like India are not blocked -- any survey beats terminating the user.
        member_floor = (_panel_member_price_floor(country_code)
                        if str(traffic_record.get("vendorId") or "") in PANEL_VENDOR_IDS else None)
        candidates = await fetch_cint_offerwall_candidates(country_code, limit=50, respondent_age=respondent_age, relaxed=True,
                                                           price_floor=member_floor)
        
        if not candidates:
            print(f"   [warn] CINT fallback: No candidates available for country={country_code}")
            return None
        
        # Try top-3 scored surveys (candidates are sorted by _score_cint_survey)
        top_candidates = candidates[:3]
        survey_id = None
        entry_link = None
        for sid in top_candidates:
            # Pacing check: skip if survey is at quota cap
            _m = _get_cint_metrics(sid)
            if _m:
                _active = max(_m.get("current_active_entrants", 0), 0)
                _remaining = max(_m.get("total_remaining", 9999) or 9999, 1)
                _sys_conv = max(_m.get("functional_conversion") or _m.get("internal_conversion") or 0.10, 0.05)
                _pacing_cap = _remaining / _sys_conv
                if _active >= _pacing_cap:
                    print(f"   CINT pacing: survey {sid} at cap ({_active:.0f}>={_pacing_cap:.0f}) -- skipping")
                    continue
            print(f"   CINT fallback: Trying survey {sid} (top {top_candidates.index(sid)+1} of {len(top_candidates)})")
            link = await create_cint_entry_link(
                sid,
                traffic_id,
                user_email=user_email,
                profiling_params=cint_profiling_params,
            )
            if link:
                survey_id = sid
                entry_link = link
                break
            print(f"   CINT fallback: Entry link failed for survey {sid}, trying next")
        
        if not entry_link:
            print(f"   âŒ CINT fallback: Failed to create entry link for top-{len(top_candidates)} surveys")
            return None
        
        # Update traffic record with CINT fallback info
        async_url_collection = get_async_url_parameters_collection()
        hashed_pid = hashlib.sha256(traffic_id.encode()).hexdigest()
        await async_url_collection.update_one(
            {"_id": ObjectId(traffic_id)},
            {
                "$set": {
                    "currentCintSurveyId": survey_id,
                    "currentCintLink": entry_link,
                    "cint_hashed_pid": hashed_pid,
                    "cint_profiling_params": cint_profiling_params,
                    "status": "CPX_TERMINATED_CINT_FALLBACK",
                    "surveySource": "CINT_FALLBACK",
                    "updatedAt": datetime.utcnow().isoformat(),
                },
            }
        )
        
        print(f"   [ok] CINT fallback SUCCESS: survey {survey_id}")
        return {
            "survey_id": survey_id,
            "entry_link": entry_link,
        }
        
    except Exception as e:
        print(f"   âŒ CINT fallback error: {e}")
        import traceback
        traceback.print_exc()
        return None


# ============================================
# TASK 3: CPX Entry Guards - Single-Use ext_user_id
# ============================================
# This prevents the same ext_user_id from being used multiple times
# CPX rejects traffic with: already_clicked, already_do_internal, api_standart_screen_out
cpx_entry_guards_collection: Optional[Collection] = None

# Entry guard status values
CPX_GUARD_STATUS_CREATED = "CREATED"      # ext_user_id registered, not yet redirected
CPX_GUARD_STATUS_REDIRECTED = "REDIRECTED"  # User redirected to CPX survey
CPX_GUARD_STATUS_LOCKED = "LOCKED"        # Entry locked, no more redirects allowed


def set_cpx_entry_guards_collection(collection: Collection):
    """Set the CPX entry guards collection for single-use ext_user_id enforcement"""
    global cpx_entry_guards_collection
    cpx_entry_guards_collection = collection
    print("[ok] CPX entry guards collection set for single-use ext_user_id enforcement")


def check_cpx_entry_guard(ext_user_id: str, client_ip: str = None, user_agent: str = None) -> dict:
    """
    TASK 3: Check if ext_user_id can be used for CPX entry.
    
    Returns:
        dict: {"allowed": bool, "reason": str, "existing_status": str or None}
    """
    if cpx_entry_guards_collection is None:
        # If collection not available, allow (fail-open for backwards compatibility)
        print("[warn] CPX entry guards collection not available - allowing entry (fail-open)")
        return {"allowed": True, "reason": "guard_collection_not_configured", "existing_status": None}
    
    try:
        existing = cpx_entry_guards_collection.find_one({"ext_user_id": ext_user_id})
        
        if existing:
            status = existing.get("status", "UNKNOWN")
            print(f"ðŸš« CPX ENTRY GUARD: ext_user_id '{ext_user_id}' already exists with status '{status}'")
            
            # Log the duplicate attempt
            cpx_entry_guards_collection.update_one(
                {"ext_user_id": ext_user_id},
                {
                    "$inc": {"duplicate_attempt_count": 1},
                    "$set": {"last_duplicate_attempt": datetime.utcnow()},
                    "$push": {
                        "duplicate_attempts": {
                            "timestamp": datetime.utcnow(),
                            "client_ip": client_ip,
                            "user_agent": user_agent[:200] if user_agent else None
                        }
                    }
                }
            )
            
            return {
                "allowed": False,
                "reason": f"ext_user_id_already_used_{status.lower()}",
                "existing_status": status
            }
        
        # ext_user_id is new, register it
        guard_doc = {
            "ext_user_id": ext_user_id,
            "status": CPX_GUARD_STATUS_CREATED,
            "created_at": datetime.utcnow(),
            "client_ip": client_ip,
            "user_agent": user_agent[:500] if user_agent else None,
            "duplicate_attempt_count": 0,
            "duplicate_attempts": []
        }
        
        try:
            cpx_entry_guards_collection.insert_one(guard_doc)
            print(f"[ok] CPX ENTRY GUARD: Registered new ext_user_id '{ext_user_id}' with status CREATED")
            return {"allowed": True, "reason": "new_ext_user_id", "existing_status": None}
        except Exception as dup_err:
            # Race condition - another request registered it first
            if "duplicate" in str(dup_err).lower() or "E11000" in str(dup_err):
                print(f"ðŸš« CPX ENTRY GUARD: Race condition - ext_user_id '{ext_user_id}' registered by another request")
                return {"allowed": False, "reason": "race_condition_duplicate", "existing_status": "CREATED"}
            raise
            
    except Exception as e:
        print(f"[warn] CPX ENTRY GUARD ERROR: {e} - allowing entry (fail-open)")
        import traceback
        traceback.print_exc()
        return {"allowed": True, "reason": f"guard_error_{str(e)[:50]}", "existing_status": None}


def update_cpx_entry_guard_status(ext_user_id: str, new_status: str, survey_id: str = None, entry_link: str = None):
    """
    TASK 4: Update ext_user_id status after redirect.
    
    Call this AFTER generating the entry link but BEFORE returning to frontend.
    """
    if cpx_entry_guards_collection is None:
        print("[warn] CPX entry guards collection not available - cannot update status")
        return False
    
    try:
        update_data = {
            "status": new_status,
            f"{new_status.lower()}_at": datetime.utcnow()
        }
        
        if survey_id:
            update_data["survey_id"] = survey_id
        if entry_link:
            update_data["entry_link"] = entry_link[:500]  # Truncate for storage
        
        result = cpx_entry_guards_collection.update_one(
            {"ext_user_id": ext_user_id},
            {"$set": update_data}
        )
        
        if result.modified_count > 0:
            print(f"[ok] CPX ENTRY GUARD: Updated ext_user_id '{ext_user_id}' status to '{new_status}'")
            return True
        else:
            print(f"[warn] CPX ENTRY GUARD: No document found to update for ext_user_id '{ext_user_id}'")
            return False
            
    except Exception as e:
        print(f"[warn] CPX ENTRY GUARD UPDATE ERROR: {e}")
        import traceback
        traceback.print_exc()
        return False


# ============================================
# TASK 5: WebView Detection
# ============================================
WEBVIEW_SIGNATURES = [
    "wv",           # Android WebView generic marker
    "webview",      # Generic WebView
    "fbav",         # Facebook App WebView
    "fban",         # Facebook App Native
    "instagram",    # Instagram WebView
    "twitter",      # Twitter WebView
    "line/",        # LINE app
    "kakaotalk",    # KakaoTalk app
    "timebucks",    # TimeBucks app (specific to CPX)
    ";wv)",         # Android WebView pattern
    "micromessenger",  # WeChat
    "snapchat",     # Snapchat
    "tiktok",       # TikTok
]


def is_webview_user_agent(user_agent: str) -> tuple:
    """
    TASK 5: Detect if user agent indicates WebView traffic.
    
    CPX explicitly blocks WebView traffic. We should reject before calling API.
    
    Returns:
        tuple: (is_webview: bool, detected_signature: str or None)
    """
    if not user_agent:
        return False, None
    
    ua_lower = user_agent.lower()
    
    for signature in WEBVIEW_SIGNATURES:
        if signature.lower() in ua_lower:
            print(f"ðŸš« WEBVIEW DETECTED: User agent contains '{signature}' - CPX will reject this traffic")
            return True, signature
    
    return False, None


async def _log_callback_error(request: Request, source: str, error: str) -> None:
    """Record a survey callback we couldn't attribute (bad/missing IDs) so the
    raw query string is inspectable later — these were previously print-only."""
    try:
        db = get_async_url_parameters_collection().database
        await db["survey_callback_errors"].insert_one({
            "source": source,
            "error": error,
            "url": str(request.url),
            "query": dict(request.query_params),
            "user_agent": request.headers.get("user-agent", ""),
            "at": datetime.utcnow(),
        })
    except Exception as log_err:
        print(f"⚠️ Could not log callback error: {log_err}")


@router.get("/cint-response")
async def cint_callback(
    request: Request,
    status: str = Query(..., description="Response status: complete, terminate, quota_full, quality_terminate"),
    pid: str = Query(None, description="Participant ID (traffic record ID) - PRIMARY identifier"),
    mid: str = Query(None, description="Cint session ID (MID) - for logging only"),
    revenue: str = Query(None, description="Revenue/payout amount"),
    rpi: str = Query(None, description="Revenue per interview (appended by Cint)"),
    survey_id: str = Query(None, description="Cint survey number [%RSFN%]"),
    marketplace_status: str = Query(None, description="Cint marketplace status [%InitialStatus%]"),
    client_status: str = Query(None, description="Cint client status [%ClientStatus%]"),
    termed_qualification_id: str = Query(None, description="Qualification ID that caused termination"),
    termed_quota_id: str = Query(None, description="Quota ID that caused termination"),
    reason: str = Query(None, description="Termination reason (e.g. default_link)"),
):
    """
    Cint Survey Callback Handler
    
    URL format: /cint-response?status={status}&pid={pid}&mid={mid}&revenue={revenue}
    
    Cint appends additional tracking parameters via Supplier Redirect template:
    - survey_id: [%RSFN%] — Cint survey number
    - marketplace_status: [%InitialStatus%] — Cint's initial marketplace status
    - client_status: [%ClientStatus%] — Client-side status
    - termed_qualification_id: [%TermedQualificationID%] — Qual that caused term
    - termed_quota_id: [%TermedQuotaID%] — Quota that caused term
    - rpi: [%REVENUE%] — Revenue per interview (duplicate of revenue)
    - Demographic data (42=AGE, 43=GENDER, etc.) — captured in full query string
    """
    try:
        print(f"ðŸ“¥ Cint Callback received: status={status}, pid={pid}, mid={mid}, revenue={revenue}")
        print(f"   ðŸ“Š Cint extras: survey_id={survey_id}, marketplace_status={marketplace_status}, client_status={client_status}")
        if termed_qualification_id or termed_quota_id:
            print(f"   ðŸš« Termination reason: qual_id={termed_qualification_id}, quota_id={termed_quota_id}")
        
        # Map Cint status to internal status
        status_mapping = {
            "complete": "COMPLETE",
            "terminate": "TERMINATED",
            "quota_full": "OVERQUOTA",
            "quality_terminate": "QUALITY_TERM"
        }
        new_status = status_mapping.get(status.lower(), "TERMINATED")
        redirect_type = "completeRD" if new_status == "COMPLETE" else "terminateRD"
        
        # Primary lookup key is PID (traffic record ID)
        lookup_id = pid or mid
        if not lookup_id:
            await _log_callback_error(request, "cint-response", "missing_id")
            return RedirectResponse(url=f"{FRONTEND_URL}/survey-error?error=missing_id")
        
        # Find traffic record asynchronously
        async_url_collection = get_async_url_parameters_collection()
        traffic_record = None
        
        # CINT always sends back the SHA256 hashed PID in [%PID%] placeholder.
        # So lookup by cint_hashed_pid is the PRIMARY path - try it first.
        if lookup_id:
            traffic_record = await async_url_collection.find_one({"cint_hashed_pid": lookup_id})
            if traffic_record:
                print(f"[ok] Found traffic record by cint_hashed_pid: {lookup_id[:16]}...")
        
        # Fallback: try as raw ObjectId (legacy, before hashed PID was used)
        if not traffic_record:
            try:
                traffic_record = await async_url_collection.find_one({"_id": ObjectId(lookup_id)})
                if traffic_record:
                    print(f"[ok] Found traffic record by ObjectId: {lookup_id}")
            except Exception:
                pass
        
        # Fallback: try by respondentId
        if not traffic_record:
            traffic_record = await async_url_collection.find_one({"respondentId": lookup_id})
        
        # Fallback: try by MID
        if not traffic_record and mid:
            traffic_record = await async_url_collection.find_one({"cint_mid": mid})
        
        if not traffic_record:
            print(f"[warn] Traffic record not found for pid={pid}, mid={mid}")
            return RedirectResponse(url=f"{FRONTEND_URL}/survey-error?error=not_found")
        
        # Get vendor info
        vendor_id = traffic_record.get("vendorId")
        respondent_id = traffic_record.get("respondentId", "")
        
        # Build update with core fields + Cint-appended tracking data
        update_fields = {
            "status": new_status,
            "cint_mid": mid,
            "cint_revenue": revenue or rpi,  # Use rpi as fallback
            "cintCallbackUrl": str(request.url),
            "updatedAt": datetime.utcnow(),
            "completedAt": datetime.utcnow() if new_status == "COMPLETE" else None,
        }
        
        # Store Cint-appended tracking data (from Supplier Redirect template)
        if survey_id:
            update_fields["cint_survey_id"] = survey_id
        if marketplace_status:
            update_fields["cint_marketplace_status"] = marketplace_status
        if client_status:
            update_fields["cint_client_status"] = client_status
        if termed_qualification_id:
            update_fields["cint_termed_qualification_id"] = termed_qualification_id
        if termed_quota_id:
            update_fields["cint_termed_quota_id"] = termed_quota_id
        if reason:
            update_fields["cint_termination_reason"] = reason
        
        # Update traffic status asynchronously
        await async_url_collection.update_one(
            {"_id": traffic_record["_id"]},
            {"$set": update_fields}
        )

        # Enhanced metrics tracking (yield management best practices)
        _cint_sid = survey_id or traffic_record.get("currentCintSurveyId")
        if _cint_sid:
            try:
                _sid_str = str(_cint_sid)
                _sid_int = int(_cint_sid) if str(_cint_sid).isdigit() else None
                _metrics_col = get_async_collection("cint_research", "cint_metrics")
                _surveys_col = get_async_collection("cint_research", "cint_surveys")
                _buyer_stats_col = get_async_collection("cint_research", "cint_buyer_stats")
                now = datetime.utcnow()

                # Bucket outcomes separately so quality_terminate is excluded from conversion calc
                if new_status == "COMPLETE":
                    inc_fields = {"completions": 1, "entrants_n": 1}
                    set_fields = {"last_completion": now}
                elif new_status == "QUALITY_TERM":
                    # Cint Survey Protection Services -- exclude from conversion calculation
                    inc_fields = {"quality_term_n": 1}
                    set_fields = {}
                elif new_status == "OVERQUOTA":
                    inc_fields = {"overquota_n": 1, "entrants_n": 1}
                    set_fields = {}
                else:  # TERMINATED
                    inc_fields = {"terminations": 1, "entrants_n": 1}
                    set_fields = {}

                # Always decrement active entrants for pacing (min 0 enforced at read time)
                inc_fields["current_active_entrants"] = -1

                # Look up survey for buyer name, global conversion, and TLOI
                survey_filter = {"survey_id": _sid_int} if _sid_int else {"survey_id": _cint_sid}
                survey_doc = await _surveys_col.find_one(
                    survey_filter,
                    {"account_name": 1, "conversion": 1, "termination_length_of_interview": 1}
                )
                account_name = (survey_doc or {}).get("account_name", "")
                global_conv_val = float((survey_doc or {}).get("conversion") or 0)
                tloi_val = (survey_doc or {}).get("termination_length_of_interview")

                if account_name:
                    set_fields["buyer_name"] = account_name
                if tloi_val is not None:
                    set_fields["tloi"] = tloi_val

                update_op: dict = {"$inc": inc_fields}
                if set_fields:
                    update_op["$set"] = set_fields
                await _metrics_col.update_one({"survey_id": _sid_str}, update_op, upsert=True)

                # Recompute functional_conversion and survey_status after update
                updated = await _metrics_col.find_one({"survey_id": _sid_str})
                if updated:
                    entrants = max(updated.get("entrants_n", 0), 0)
                    completes = max(updated.get("completions", 0), 0)
                    current_survey_status = updated.get("survey_status", "testing")
                    if entrants >= 20:
                        internal_conv_val = (completes / entrants) if entrants > 0 else 0.0
                        status_update: dict = {
                            "internal_conversion": round(internal_conv_val, 4),
                            "functional_conversion": round(internal_conv_val, 4),
                        }
                        if internal_conv_val < 0.05 and current_survey_status != "inactive":
                            status_update["survey_status"] = "inactive"
                            status_update["deactivated_at"] = now
                            status_update["global_conv_at_deactivation"] = global_conv_val
                            print(f"   CINT YIELD: Survey {_sid_str} auto-marked INACTIVE (conv={internal_conv_val:.1%} after {entrants} sessions)")
                            # Sync pool eligibility flag (yield auto-deactivation -> survey pool)
                            try:
                                _surveys_col = _metrics_col.database["cint_surveys"]
                                await _surveys_col.update_one(
                                    {"survey_id": int(_sid_str)},
                                    {"$set": {"is_active_in_pool": False}}
                                )
                            except Exception:
                                pass
                        elif internal_conv_val >= 0.05 and current_survey_status == "testing":
                            status_update["survey_status"] = "active"
                        await _metrics_col.update_one(
                            {"survey_id": _sid_str},
                            {"$set": status_update}
                        )
                    elif entrants > 0 and current_survey_status not in ("active", "inactive"):
                        # Testing phase -- use global API conversion as functional placeholder
                        await _metrics_col.update_one(
                            {"survey_id": _sid_str},
                            {"$set": {
                                "survey_status": "testing",
                                "functional_conversion": round(global_conv_val, 4),
                            }}
                        )

                # Buyer stats tracking (exclude quality_terminate from buyer stats)
                if account_name and new_status in ("COMPLETE", "TERMINATED", "OVERQUOTA"):
                    buyer_inc_fields = {"total_sessions": 1}
                    if new_status == "COMPLETE":
                        buyer_inc_fields["total_completes"] = 1
                    await _buyer_stats_col.update_one(
                        {"buyer_name": account_name},
                        {"$inc": buyer_inc_fields, "$set": {"last_updated": now}},
                        upsert=True
                    )
                    # Recompute rolling conversion rate for buyer
                    buyer_doc = await _buyer_stats_col.find_one({"buyer_name": account_name})
                    if buyer_doc:
                        b_sessions = max(buyer_doc.get("total_sessions", 1), 1)
                        b_completes = buyer_doc.get("total_completes", 0)
                        await _buyer_stats_col.update_one(
                            {"buyer_name": account_name},
                            {"$set": {"conversion_rate": round(b_completes / b_sessions, 4)}}
                        )
            except Exception as _yield_err:
                print(f"   cint_metrics yield update error (non-critical): {_yield_err}")
        
        # Helper: resolve vendor from vendor_id (try int and string variants)
        async def _get_vendor(vid):
            async_vendors_col = get_async_vendors_collection()
            v = await async_vendors_col.find_one({"vid": vid})
            if not v and isinstance(vid, str) and vid.isdigit():
                v = await async_vendors_col.find_one({"vid": int(vid)})
            if not v and isinstance(vid, int):
                v = await async_vendors_col.find_one({"vid": str(vid)})
            return v

        def _extract_redirect_url(vendor_doc, field: str, fallback: str, respondent_id_val: str) -> str:
            """Extract redirect URL from a vendor's list field and append respondent ID."""
            urls = vendor_doc.get(field, [])
            vendor_variable = vendor_doc.get("vendorVariable", "id")
            # completeRD / terminateRD are stored as lists; take first non-empty entry
            if isinstance(urls, list):
                base_url = next((u.strip() for u in urls if u and u.strip()), None)
            elif isinstance(urls, str) and urls.strip():
                base_url = urls.strip()
            else:
                base_url = None

            if not base_url:
                base_url = fallback

            if respondent_id_val:
                if base_url.endswith(f"&{vendor_variable}=") or base_url.endswith(f"?{vendor_variable}="):
                    return f"{base_url}{respondent_id_val}"
                elif f"&{vendor_variable}=" in base_url or f"?{vendor_variable}=" in base_url:
                    separator = "&" if "?" in base_url else "?"
                    return f"{base_url}{separator}{vendor_variable}={respondent_id_val}"
                else:
                    separator = "&" if "?" in base_url else "?"
                    return f"{base_url}{separator}{vendor_variable}={respondent_id_val}"
            return base_url

        # If COMPLETE, redirect to vendor complete URL
        if new_status == "COMPLETE":
            redirect_url = f"{FRONTEND_URL}/thankyou"
            if vendor_id:
                vendor = await _get_vendor(vendor_id)
                if vendor:
                    redirect_url = _extract_redirect_url(vendor, "completeRD", redirect_url, respondent_id)
                else:
                    # No vendor found — still append respondent ID to fallback
                    if respondent_id:
                        separator = "&" if "?" in redirect_url else "?"
                        redirect_url = f"{redirect_url}{separator}id={respondent_id}"
            elif respondent_id:
                separator = "&" if "?" in redirect_url else "?"
                redirect_url = f"{redirect_url}{separator}id={respondent_id}"

            redirect_url = _panel_signed_redirect(redirect_url, traffic_record)
            print(f"[ok] Cint COMPLETE (ASYNC): Redirecting to {redirect_url}")
            return RedirectResponse(url=redirect_url)

        # TERMINATED / OVERQUOTA / QUALITY_TERM from Cint: redirect to vendor terminate URL
        redirect_url = f"{FRONTEND_URL}/survey-error"
        if vendor_id:
            vendor = await _get_vendor(vendor_id)
            if vendor:
                redirect_url = _extract_redirect_url(vendor, "terminateRD", redirect_url, respondent_id)
            else:
                if respondent_id:
                    separator = "&" if "?" in redirect_url else "?"
                    redirect_url = f"{redirect_url}{separator}id={respondent_id}"
        elif respondent_id:
            separator = "&" if "?" in redirect_url else "?"
            redirect_url = f"{redirect_url}{separator}id={respondent_id}"

        redirect_url = _panel_signed_redirect(redirect_url, traffic_record)
        print(f"[ok] Cint {new_status}, redirecting to {redirect_url}")
        return RedirectResponse(url=redirect_url)

    except Exception as e:
        print(f"âŒ Cint callback error: {e}")
        import traceback
        traceback.print_exc()
        return RedirectResponse(url=f"{FRONTEND_URL}/survey-error")


# =============================================================================
# PROJECT-BASED (ADHOC) SURVEY CALLBACKS — api=false flow
# These endpoints are called by external survey tools (e.g. Zoho) when a
# respondent completes, terminates, or hits quota-full on an adhoc project.
# They mirror the /cint-response pattern: look up traffic record â†’ vendor â†’
# build vendor redirect URL â†’ 302 redirect back to vendor.
# =============================================================================

def _thank_you_response() -> RedirectResponse:
    # The React thank-you page (/adpixel) without a rid: same message, never a pixel.
    return RedirectResponse(url="/adpixel", status_code=302)


async def _handle_project_survey_callback(
    request: Request,
    rid: str,
    outcome: str,
) -> Response:
    """
    Shared handler for /surveycomplete, /surveyterminate, /surveyquotafull.

    Parameters
    ----------
    rid : str  – Traffic record ObjectId (SFWID) passed as query param by the survey tool.
    outcome : str – One of "complete", "terminate", "quotafull".

    Ad traffic follows its vendor's completeRD (set facebook_ads' complete URL to
    https://torpedo.cogentixresearch.com/adpixel?rid=); with none configured it
    falls back to /adpixel?rid=<SFWID>. Completes with
    a missing/malformed/unknown rid go to /adpixel with no rid (never a pixel).
    Vendor traffic keeps its vendor completeRD redirect.
    """
    is_complete = outcome == "complete"
    status_map = {
        "complete":  ("COMPLETE",    "completeRD"),
        "terminate": ("TERMINATED",  "terminateRD"),
        "quotafull": ("OVERQUOTA",   "quotaFullRD"),
        # client says fraud / quality: final, never re-routed
        "security":  ("SECURITY_TERMINATED", "terminateRD"),
    }
    new_status, rd_field = status_map[outcome]
    fallback_url = f"{FRONTEND_URL}/thankyou" if outcome == "complete" else f"{FRONTEND_URL}/survey-error"

    try:
        print(f"ðŸ“¥ Project callback [{outcome.upper()}]: rid={rid}")

        if not rid:
            print("[warn] Project callback: missing rid")
            await _log_callback_error(request, f"project-{outcome}", "missing_id")
            if is_complete:
                return _thank_you_response()
            return RedirectResponse(url=f"{FRONTEND_URL}/survey-error?error=missing_id")

        if is_complete and not RID_PATTERN.match(rid):
            print("[warn] Project callback: malformed rid")
            await _log_callback_error(request, f"project-{outcome}", "malformed_id")
            return _thank_you_response()

        # 1. Find traffic record
        async_url_collection = get_async_url_parameters_collection()
        traffic_record = None
        try:
            traffic_record = await async_url_collection.find_one({"_id": ObjectId(rid)})
        except Exception:
            pass

        if not traffic_record:
            print(f"[warn] Project callback: traffic record not found for rid={rid}")
            await _log_callback_error(request, f"project-{outcome}", "not_found")
            if is_complete:
                return _thank_you_response()
            return RedirectResponse(url=f"{FRONTEND_URL}/survey-error?error=not_found")

        # 2. Update traffic record status
        update_fields = {
            "status": new_status,
            "updatedAt": datetime.utcnow(),
            "projectCallbackUrl": str(request.url),
        }
        if new_status == "COMPLETE":
            update_fields["completedAt"] = datetime.utcnow()

        await async_url_collection.update_one(
            {"_id": traffic_record["_id"]},
            {"$set": update_fields},
        )

        # SFW speeder check on completion (flag only; fail-open)
        if is_complete and sfw_quality.is_enabled() and traffic_record.get("surveySource") == "PROJECT":
            try:
                project_doc = None
                if traffic_record.get("projectId"):
                    project_doc = await get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).find_one(
                        {"_id": ObjectId(traffic_record["projectId"])}, {"loi": 1})
                await asyncio.wait_for(
                    sfw_quality.score_completion(async_url_collection, traffic_record, project_doc), timeout=2.0)
            except Exception as q_err:
                print(f"[warn] SFW completion scoring skipped for {rid}: {q_err}")

        # Routing: a complete stops; terminate / quota-full may go on to the next
        # eligible survey (security terminates and SFW blocks never do).
        if traffic_record.get("routingSessionId"):
            try:
                step_by_step = survey_routing.panel_step_by_step(traffic_record)
                fallback = None if step_by_step else survey_routing.panel_fallback_url(traffic_record, new_status)
                if new_status == "COMPLETE":
                    await survey_routing.close_attempt(async_url_collection.database,
                                                       traffic_record["routingSessionId"], rid, new_status, final=True)
                elif step_by_step:
                    # Panel member: back to the survey wall; the next click offers the next study that fits.
                    await survey_routing.close_attempt(async_url_collection.database,
                                                       traffic_record["routingSessionId"], rid, new_status, final=True)
                    print(f"[ok] Panel member {rid} {new_status} in our project -> back to the survey wall")
                elif fallback:
                    # Panel member terminated / full in our project: straight on to CPX / Cint
                    # (the landing page again, which then skips our projects).
                    await survey_routing.close_attempt(async_url_collection.database,
                                                       traffic_record["routingSessionId"], rid, new_status, final=True)
                    print(f"[ok] Panel member {rid} {new_status} in our project -> CPX / Cint")
                    return RedirectResponse(url=fallback)
                else:
                    next_link = await asyncio.wait_for(survey_routing.next_attempt(
                        async_url_collection, get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS),
                        {**traffic_record, "status": new_status}, new_status, _routing_entry_link), timeout=6.0)
                    if next_link:
                        print(f"[ok] Routing {rid} after {new_status} -> next survey")
                        return RedirectResponse(url=next_link)
            except Exception as r_err:
                print(f"[warn] Routing after {new_status} failed for {rid}: {r_err}")

        # Ad Traffic dead end (stage 3): screened out of every try -> Panel signup,
        # credited to the ad source. Never after a security terminate or an SFW block.
        if (traffic_record.get("paidAds") and new_status in ("TERMINATED", "OVERQUOTA")
                and traffic_record.get("sfwBand") != "block"):
            await async_url_collection.update_one(
                {"_id": traffic_record["_id"]},
                {"$set": {"deadEnd": "panel_signup", "deadEndAt": datetime.utcnow()}})
            return RedirectResponse(url=ad_sources.panel_signup_url(traffic_record))

        # 3. Resolve vendor redirect URL
        vendor_id = traffic_record.get("vendorId")
        respondent_id = traffic_record.get("respondentId", "")

        redirect_url = fallback_url

        if vendor_id:
            async_vendors_col = get_async_vendors_collection()
            vendor = await async_vendors_col.find_one({"vid": vendor_id})
            if not vendor and isinstance(vendor_id, str) and vendor_id.isdigit():
                vendor = await async_vendors_col.find_one({"vid": int(vendor_id)})
            if not vendor and isinstance(vendor_id, int):
                vendor = await async_vendors_col.find_one({"vid": str(vendor_id)})

            if vendor:
                vendor_variable = vendor.get("vendorVariable", "id")
                urls = vendor.get(rd_field, [])
                if isinstance(urls, list):
                    base_url = next((u.strip() for u in urls if u and u.strip()), None)
                elif isinstance(urls, str) and urls.strip():
                    base_url = urls.strip()
                else:
                    base_url = None

                if base_url:
                    if respondent_id:
                        if base_url.endswith(f"&{vendor_variable}=") or base_url.endswith(f"?{vendor_variable}="):
                            redirect_url = f"{base_url}{respondent_id}"
                        else:
                            separator = "&" if "?" in base_url else "?"
                            redirect_url = f"{base_url}{separator}{vendor_variable}={respondent_id}"
                    else:
                        redirect_url = base_url
                else:
                    print(f"[warn] Vendor {vendor.get('vendorName')} has no {rd_field} configured")
            else:
                print(f"[warn] Vendor not found for vid={vendor_id}")

        # Ad traffic whose vendor (e.g. facebook_ads) has no completeRD set still
        # lands on the /adpixel thank-you page. A configured completeRD wins.
        # Ad Traffic (owner, 2026-12-06): every complete goes to the pixel page,
        # which fires the platform's conversion and then opens Panel recruitment.
        if is_complete and (traffic_record.get("paidAds") or (
            redirect_url == fallback_url and is_ad_platform(traffic_record.get("traffic_source")))):
            return RedirectResponse(url=f"/adpixel?rid={rid}", status_code=302)

        # Encrypt rid and append panel= to the redirect URL.
        # AES-256-GCM encryption prevents URL spoofing / fabricated completions.
        _panel_placeholders = {
            "{PANEL}", "[PANEL]", "[%PANEL%]", "%PANEL%", "[PANEL%]", "{PANELIST}", "[PANELIST]"
        }
        raw_panel = (
            traffic_record.get("panelId")
            or (traffic_record.get("params") or {}).get("panel")
            or ""
        )
        _panel_id = str(raw_panel).strip()[:50]
        if _panel_id and _panel_id.upper() not in _panel_placeholders:
            import os as _os, base64 as _b64
            from urllib.parse import (
                urlparse as _urlparse, parse_qs as _parse_qs,
                urlencode as _urlencode, urlunparse as _urlunparse,
            )
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM as _AESGCM

            _parsed = _urlparse(redirect_url)
            _params = _parse_qs(_parsed.query, keep_blank_values=True)

            # Encrypt the rid value if the secret is configured
            _secret_hex = _os.environ.get("REDIRECT_TOKEN_SECRET", "")
            _rid_val = (_params.get("rid") or [""])[0]
            if _rid_val and _secret_hex and len(_secret_hex) == 64:
                try:
                    _key = bytes.fromhex(_secret_hex)
                    _nonce = _os.urandom(12)
                    _ct = _AESGCM(_key).encrypt(_nonce, _rid_val.encode(), None)
                    _params["rid"] = [_b64.urlsafe_b64encode(_nonce + _ct).decode().rstrip("=")]
                except Exception as _enc_err:
                    print(f"WARNING: rid encryption failed: {_enc_err}")

            _params["panel"] = [_panel_id]
            redirect_url = _urlunparse(
                _parsed._replace(query=_urlencode({k: v[0] for k, v in _params.items()}))
            )

        print(f"[ok] Project [{outcome.upper()}]: Redirecting to {redirect_url}")
        return RedirectResponse(url=redirect_url)

    except Exception as e:
        print(f"âŒ Project callback [{outcome}] error: {e}")
        import traceback
        traceback.print_exc()
        return RedirectResponse(url=fallback_url)


def _extract_rid(request: Request, rid: Optional[str]) -> Optional[str]:
    """
    Tolerant rid extraction. Survey tools are configured by hand and send the
    record ID under varying parameter names/casings (seen in the wild:
    rId from Cheetah/Hansa). Falls back to a case-insensitive scan for
    rid/id/sfwid before giving up.
    """
    if rid:
        return rid
    for key, value in request.query_params.items():
        if key.lower() in ("rid", "id", "sfwid") and value:
            return value
    return None


@router.get("/surveycomplete")
async def survey_complete_callback(
    request: Request,
    rid: str = Query(None, description="Traffic record ID (SFWID)"),
):
    """Callback when respondent completes an adhoc project survey."""
    return await _handle_project_survey_callback(request, _extract_rid(request, rid), "complete")


@router.get("/api/sfw/projects/{survey_no}/quality", dependencies=[Depends(verify_session)])
async def sfw_project_quality(survey_no: str, flagged_limit: int = Query(50, ge=0, le=500)):
    """SFW quality for one project: entries/completes per band, flag counts, latest flagged."""
    col = get_async_url_parameters_collection()
    match = {"params.pid": str(survey_no), "params.api": "false"}  # params_pid_api index
    bands = await col.aggregate([
        {"$match": match},
        {"$group": {"_id": {"$ifNull": ["$sfwBand", "unscored"]}, "entries": {"$sum": 1},
                    "completes": {"$sum": {"$cond": [{"$eq": ["$status", "COMPLETE"]}, 1, 0]}}}},
    ]).to_list(length=10)
    flags = await col.aggregate([
        {"$match": {**match, "sfwFlags.0": {"$exists": True}}},
        {"$unwind": "$sfwFlags"},
        {"$group": {"_id": "$sfwFlags", "n": {"$sum": 1}}},
        {"$sort": {"n": -1}},
    ]).to_list(length=50)
    flagged = await col.find(
        {**match, "sfwBand": {"$in": ["block", "review"]}},
        {"respondentId": 1, "vendorId": 1, "status": 1, "sfwScore": 1, "sfwBand": 1, "sfwFlags": 1,
         "createdAt": 1, "clientIp": 1, "clientRejected": 1, "clientRejectReason": 1},
    ).sort("createdAt", -1).limit(flagged_limit).to_list(length=flagged_limit)
    for doc in flagged:
        doc["_id"] = str(doc["_id"])
        if isinstance(doc.get("createdAt"), datetime):
            doc["createdAt"] = doc["createdAt"].isoformat() + "Z"
    return {
        "surveyNo": str(survey_no),
        "settings": {"enabled": sfw_quality.is_enabled(), "enforced": sfw_quality.is_enforced(),
                     "enforcedFlags": sorted(sfw_quality.enforce_flags()),
                     "blockBelow": sfw_quality._threshold("SFW_BLOCK_BELOW", 40),
                     "reviewBelow": sfw_quality._threshold("SFW_REVIEW_BELOW", 70)},
        "prescreen": await _prescreen_stats(col, str(survey_no)),
        # SFW-B is live; SFW-Q (answer quality) and SFW-H (history/outcome) are not built yet
        "scores": {"B": {"label": "Behaviour", "field": "sfwScore", "status": "live"},
                   "Q": {"label": "Answer quality", "field": "sfwQ", "status": "not_built"},
                   "H": {"label": "History / outcome", "field": "sfwH", "status": "not_built"}},
        "bands": {b["_id"]: {"entries": b["entries"], "completes": b["completes"]} for b in bands},
        "flags": {f["_id"]: f["n"] for f in flags},
        "flagged": flagged,
    }


async def _prescreen_stats(col, survey_no: str) -> Dict[str, Any]:
    """Pre-screen qualification rate for one project, plus respondents routed in / out."""
    rows = await col.aggregate([
        {"$match": {"prescreen.surveyNo": survey_no}},
        {"$group": {"_id": "$prescreen.passed", "n": {"$sum": 1}}},
    ]).to_list(length=5)
    reasons = await col.aggregate([
        {"$match": {"prescreen.surveyNo": survey_no, "prescreen.passed": False}},
        {"$unwind": "$prescreen.reasons"},
        {"$group": {"_id": "$prescreen.reasons", "n": {"$sum": 1}}},
        {"$sort": {"n": -1}}, {"$limit": 15},
    ]).to_list(length=15)
    passed = next((r["n"] for r in rows if r["_id"] is True), 0)
    failed = next((r["n"] for r in rows if r["_id"] is False), 0)
    return {
        "checked": passed + failed, "passed": passed, "failed": failed,
        "rate": round(passed / (passed + failed), 4) if passed + failed else None,
        "failReasons": {r["_id"]: r["n"] for r in reasons},
        "routedIn": await col.count_documents({"routedFrom": {"$exists": True}, "assignedSurveyId": survey_no}),
        "routedOut": await col.count_documents({"routedFrom": survey_no}),
    }


async def _vendor_names(vendor_ids) -> Dict[str, str]:
    ids = [v for v in vendor_ids if v not in (None, "")]
    if not ids:
        return {}
    candidates = set(ids) | {int(v) for v in ids if isinstance(v, str) and v.isdigit()} | {str(v) for v in ids}
    docs = await get_async_vendors_collection().find(
        {"vid": {"$in": list(candidates)}}, {"vid": 1, "vendorName": 1}).to_list(length=500)
    return {str(d["vid"]): d.get("vendorName") or str(d["vid"]) for d in docs}


@router.get("/api/sfw/traffic-quality", dependencies=[Depends(verify_session)])
async def sfw_traffic_quality(
    pid: Optional[str] = Query(None, description="Survey number; omit for all projects"),
    days: int = Query(30, ge=1, le=180, description="Window when pid is omitted"),
):
    """
    Traffic quality by vendor, traffic source and Meta campaign / ad set / ad:
    entries, completes, terminates, SFW-B flag / review / block rates, avg SFW-B,
    client rejects and reject rate (rejects / completes).
    """
    report = await sfw_quality.traffic_quality(get_async_url_parameters_collection(), pid, days)
    names = await _vendor_names([r["key"] for r in report.get("vendor", [])])
    for row in report.get("vendor", []):
        row["label"] = names.get(str(row["key"]), str(row["key"]))
    return {"pid": pid, "days": None if pid else days, **report}


@router.post("/api/sfw/projects/{survey_no}/client-rejects")
async def sfw_client_rejects(survey_no: str, body: Dict[str, Any] = Body(...),
                             username: str = Depends(verify_session)):
    """
    Client reconciliation upload. Body: {"text": "<one per line: ID[,|tab|; reason]>"}
    or {"entries": [{"id", "reason"}]}, optional "reason" (default for lines without one).
    IDs are our RID/SFWID or the vendor respondent id; reasons are stored verbatim.
    """
    entries = body.get("entries")
    if not isinstance(entries, list):
        text = body.get("text")
        if text is None and isinstance(body.get("ids"), list):  # older clients
            text = "\n".join(str(i) for i in body["ids"])
        entries = sfw_quality.parse_reject_lines(text or body.get("ids") or "")
    if not entries:
        raise HTTPException(status_code=400, detail="Paste at least one RID or respondent ID")

    client_name = ""
    try:
        project = await get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).find_one(
            {"surveyNo": str(survey_no), "is_deleted": {"$ne": True}}, {"client": 1})
        client_name = (project or {}).get("client") or ""
    except Exception as e:
        print(f"[warn] client lookup for reject upload failed: {e}")

    return await sfw_quality.apply_client_rejects(
        get_async_url_parameters_collection(), str(survey_no), entries,
        default_reason=str(body.get("reason") or ""), uploaded_by=str(username or ""), client=client_name)


@router.get("/api/routing/landing")
async def routing_landing_config(request: Request):
    """
    What the landing page (/takesurvey) must ask: qualification questions for the
    entry project (and, with routing on, for other live surveys in the visitor's
    country) and, for Paid Ads traffic only, the PII + panel-consent form.
    """
    await _refresh_ad_sources()
    qp = dict(request.query_params)
    country = survey_routing.norm_country(request.headers.get("CF-IPCountry") or qp.get("cc") or "")
    projects: list = []
    pid = str(qp.get("pid") or "").strip()
    if pid:
        project = await _resolve_live_project_async(pid)
        if project:
            projects.append(project)
        else:
            # Closed study: ask what the same-country live projects it diverts to screen on
            closed = await _resolve_closed_project_async(pid)
            closed_country = survey_routing.norm_country((closed or {}).get("countryCode")) or country
            if closed and closed_country:
                try:
                    projects += await survey_routing.routable_projects(
                        get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS), closed_country,
                        same_country_any_live=True)
                except Exception as e:
                    print(f"[warn] closed-project landing lookup failed: {e}")
    if survey_routing.routing_enabled() and (pid or str(qp.get("route", "")).lower() in {"1", "true", "yes"}):
        try:
            projects += await survey_routing.routable_projects(
                get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS), country)
        except Exception as e:
            print(f"[warn] routing landing lookup failed: {e}")

    vendor = None
    if qp.get("vid"):
        try:
            vendor = await asyncio.wait_for(_resolve_vendor_async(qp["vid"]), timeout=3.0)
        except Exception:
            vendor = None
    try:
        bank = await survey_routing.load_bank(get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).database)
    except Exception:
        bank = {}
    await panel_questions.load()  # wording + answer codes of panel questions picked on projects
    paid = survey_routing.is_paid_ads(vendor, derive_traffic_source(qp))
    # SurveyFieldwork Panel members: DOB and gender come from their panel profile.
    known_profile = False
    known_targeting: dict = {}
    known_answers: dict = {}
    panel_param = str(qp.get("panel") or "").strip()
    if panel_param and not panel_param.startswith(("[", "{", "%")):
        member = await panel_profile.fetch(panel_param)
        known_profile = bool(member)
        known_targeting = (member or {}).get("targeting") or {}
        known_answers = (member or {}).get("panelAnswers") or {}
    remembered: dict = {}
    if known_profile and qp.get("rid"):
        # Drop-off report (services/start_funnel.py): this Panel start reached the question page.
        try:
            await get_async_url_parameters_collection().database["landing_views"].update_one(
                {"_id": f"{str(qp.get('vid') or '')[:20]}:{str(qp.get('rid'))[:40]}"},
                {"$setOnInsert": {"rid": str(qp.get("rid"))[:40], "vid": str(qp.get("vid") or "")[:20],
                                  "panelId": panel_param[:50], "at": datetime.utcnow()}},
                upsert=True)
        except Exception as lv_err:
            print(f"[warn] landing view not recorded: {lv_err}")
    if known_profile:
        try:
            remembered = await member_answers.recall(get_async_url_parameters_collection().database, panel_param)
        except Exception as m_err:
            print(f"[warn] remembered answers lookup failed: {m_err}")
    return JSONResponse(content={
        "country": country,
        # Panel members are verified, profiled people: no security question
        # (24 real members failed it in the week to 2026-10-17).
        "botCheck": None if known_profile else bot_check.issue(),
        "knownProfile": known_profile,
        # Ask DOB + gender only where a project screens on them, and never a
        # panel member (their profile already has both).
        # Ad traffic (2026-12-05, Ad Traffic stage 2): always -- the base profile every
        # ad visitor gives, so routing and reporting have age and gender for all of them.
        "askProfile": (not known_profile) and (paid or survey_routing.needs_profile(projects, bank)),
        # Vendor-app in-app browser: offer to continue in Chrome (split test).
        "inAppArm": inapp_browser.arm_for(qp.get("vid", ""), qp.get("rid", ""), request.headers.get("user-agent", "")),
        # Targeting questions (state, city, PIN, children, NCCS) only for what the
        # surveys screen on and a panel member's profile does not already hold.
        "questions": survey_routing.questions_for(projects, bank, known=known_targeting, country=country,
                                                  known_answers=known_answers, answered=remembered),
        "paidAds": paid,
        # Linked from the landing page's data-consent question (asked of everyone).
        "privacyUrl": survey_routing.privacy_policy_url(),
        # India: the city question is a dropdown of this list (metro / tier 1 / tier 2 + Other).
        "indiaCities": india_cities.public_list() if country == "IN" and not known_profile else None,
        "pii": {"required": True, "verifyText": survey_routing.VERIFY_CONSENT_TEXT,
                "panelText": survey_routing.PANEL_CONSENT_TEXT,
                "policyUrl": survey_routing.privacy_policy_url()} if paid else {"required": False},
    }, headers={"Cache-Control": "no-store"})


@router.get("/api/routing/india-cities")
async def routing_india_cities():
    """The India city list (metro / tier 1 / tier 2) used by the landing page, the
    Panel and project city targeting (services/india_cities.py)."""
    return JSONResponse(content=india_cities.public_list(), headers={"Cache-Control": "public, max-age=3600"})


@router.post("/api/routing/inapp-event")
async def routing_inapp_event(body: dict = Body(...)):
    """One step of the "Open in Chrome" split test (landing / open_clicked / continued)."""
    event = inapp_browser.clean_event(body)
    if not event:
        raise HTTPException(status_code=400, detail="bad event")
    try:
        await get_async_url_parameters_collection().database["inapp_events"].insert_one(event)
    except Exception as e:
        print(f"[warn] inapp event not recorded: {e}")
    return {"ok": True}


@router.get("/api/routing/question-library", dependencies=[Depends(verify_session)])
async def routing_question_library():
    """Built-in questions + the shared question bank, for the project form."""
    bank = await survey_routing.load_bank(get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).database, force=True)
    return {"questions": survey_routing.QUESTION_LIBRARY,
            "bank": sorted(bank.values(), key=lambda q: q["text"].lower()),
            "routingEnabled": survey_routing.routing_enabled(),
            "countryRoutingEnabled": survey_routing.country_routing_enabled(),
            "maxAttempts": survey_routing.max_attempts()}


@router.get("/api/routing/panel-questions", dependencies=[Depends(verify_session)])
async def routing_panel_questions():
    """The SurveyFieldwork Panel's profiling questions (answer codes per country), for project qualifications."""
    catalog = await panel_questions.load(force=True)
    return {"questions": sorted(catalog.values(), key=lambda q: (q.get("section") or "", q["id"])),
            "available": bool(catalog)}


@router.get("/api/routing/qualification-from-rfq", dependencies=[Depends(verify_session)])
async def routing_qualification_from_rfq(projectName: str = "", rfqId: str = "", surveyNo: str = ""):
    """Screening criteria read from the project's RFQ email -- a suggestion for the form, never applied here."""
    from services import rfq_targeting
    project: Dict[str, Any] = {"projectName": projectName, "rfqId": rfqId}
    if surveyNo and not projectName:
        found = await get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).find_one(
            {"surveyNo": surveyNo, "is_deleted": {"$ne": True}}, {"projectName": 1, "rfqId": 1})
        project = found or project
    mail_col = get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).database.client["torpedo_gmail"]["email_metadata"]
    brief = await rfq_targeting.find_brief(mail_col, project)
    if not brief:
        return {"found": False, "message": "No RFQ email with a target group was found for this project name."}
    result = rfq_targeting.extract(brief["text"])
    return {"found": True, "subject": brief.get("subject"), "from": brief.get("from"),
            "receivedAt": brief["at"].isoformat() if hasattr(brief.get("at"), "isoformat") else brief.get("at"),
            "qualification": result["qualification"], "evidence": result["found"], "notes": result["notes"],
            "loi": result["loi"], "ir": result["ir"]}


@router.post("/api/routing/questions")
async def routing_create_question(body: Dict[str, Any] = Body(...), username: str = Depends(verify_session)):
    """Add a reusable study question (text + answer options) to the question bank."""
    question, error = survey_routing.clean_bank_question(body)
    if error:
        raise HTTPException(status_code=400, detail=error)
    doc = {"_id": survey_routing.new_question_id(), **question, "active": True,
           "createdAt": datetime.utcnow(), "createdBy": str(username or "")}
    await get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).database["qualification_questions"].insert_one(doc)
    survey_routing.invalidate_bank()
    return {"id": doc["_id"], "text": doc["text"], "options": doc["options"], "active": True}


@router.put("/api/routing/questions/{question_id}")
async def routing_update_question(question_id: str, body: Dict[str, Any] = Body(...),
                                  username: str = Depends(verify_session)):
    """Edit a bank question's text / options, or archive it (active=false)."""
    col = get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).database["qualification_questions"]
    current = await col.find_one({"_id": question_id})
    if not current:
        raise HTTPException(status_code=404, detail="Question not found")
    update: Dict[str, Any] = {"updatedAt": datetime.utcnow(), "updatedBy": str(username or "")}
    if "text" in body or "options" in body:
        question, error = survey_routing.clean_bank_question(
            {"text": body.get("text", current.get("text")), "options": body.get("options", current.get("options"))})
        if error:
            raise HTTPException(status_code=400, detail=error)
        update.update(question)
    if "active" in body:
        update["active"] = bool(body["active"])
    await col.update_one({"_id": question_id}, {"$set": update})
    survey_routing.invalidate_bank()
    return {"id": question_id, **{k: v for k, v in update.items() if k in ("text", "options", "active")}}


@router.get("/api/adpixel/landing")
async def ad_pixel_landing(request: Request):
    """
    Landing page (/takesurvey): which ad pixels to load for a page visit.
      pixel   the visit's own ad platform (utm_source / fbclid / qclid / rdt_cid / ...), or null
      pixels  every pixel to load: the ad platform's, plus -- owner, 2026-11-30 -- every
              enabled platform's for all other takesurvey traffic (supplier traffic too),
              so it can be retargeted. TAKESURVEY_PIXELS_ALL_TRAFFIC=false turns that off;
              TAKESURVEY_PIXELS_SKIP_COUNTRIES (e.g. "UK,GB") skips countries. Panel
              members are never added (they are ours already).
      adClick an ad visit without a supplier rid is allowed: the page mints one.
    Fires nothing itself and writes nothing.
    """
    await _refresh_ad_sources()
    qp = dict(request.query_params)
    source = derive_traffic_source(qp)
    config = get_platform_config(source) if is_ad_platform(source) else None
    pixels = [config] if config else []
    country = str(qp.get("cc") or "").strip().upper()
    skip = {c.strip().upper() for c in os.getenv("TAKESURVEY_PIXELS_SKIP_COUNTRIES", "").split(",") if c.strip()}
    all_traffic = str(os.getenv("TAKESURVEY_PIXELS_ALL_TRAFFIC", "true")).strip().lower() not in {"0", "false", "no", "off"}
    panel_member = bool(str(qp.get("panel") or "").strip()) and not str(qp.get("panel")).startswith(("[", "{", "%"))
    if all_traffic and not panel_member and country not in skip:
        for platform in AD_PLATFORMS:
            extra = get_platform_config(platform)
            if extra and all((p["platform"], p["pixel_id"]) != (extra["platform"], extra["pixel_id"]) for p in pixels):
                pixels.append(extra)
    return JSONResponse(content={"pixel": config, "pixels": pixels, "adClick": is_ad_click(qp)}, headers={"Cache-Control": "no-store"})


@router.get("/api/adpixel")
async def ad_pixel_decision(
    request: Request,
    rid: str = Query(None, description="SFWID, the rid from the ad URL, or fbclid"),
):
    """
    Called once by the /adpixel thank-you page (React). Returns the pixel to
    render, or null. Format, existence, completion, ad source and once-only
    are all checked (and the fire stamped) server-side; a null never says why.
    """
    await _refresh_ad_sources()
    rid = _extract_rid(request, rid)
    pixel = None
    next_url = None
    if rid:
        try:
            pixel = await claim_pixel_fire(get_async_url_parameters_collection(), rid)
        except Exception as pixel_err:
            print(f"[warn] Ad pixel claim failed for rid={rid}: {pixel_err}")
        # Ad Traffic complete (owner, 2026-12-06): after the pixel, Panel recruitment.
        try:
            record = None
            if ObjectId.is_valid(rid):
                record = await get_async_url_parameters_collection().find_one(
                    {"_id": ObjectId(rid), "paidAds": True, "status": "COMPLETE"}, {"traffic_source": 1, "adTracking": 1})
            if record:
                next_url = ad_sources.panel_signup_url(record, content="survey_complete")
        except Exception as next_err:
            print(f"[warn] Ad complete next-page lookup failed for rid={rid}: {next_err}")
    return JSONResponse(
        content={"pixel": pixel, **({"next": next_url} if next_url else {})},
        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"},
    )


@router.get("/surveyterminate")
async def survey_terminate_callback(
    request: Request,
    rid: str = Query(None, description="Traffic record ID (SFWID)"),
):
    """
    Callback when respondent is terminated from an adhoc project survey.
    `&type=security` marks a client fraud / quality terminate (final, never re-routed);
    this path is already proxied by nginx, unlike /surveysecurity.
    """
    is_security = str(request.query_params.get("type", "")).strip().lower() in {"security", "fraud", "quality"}
    return await _handle_project_survey_callback(
        request, _extract_rid(request, rid), "security" if is_security else "terminate")


@router.get("/surveysecurity")
async def survey_security_callback(
    request: Request,
    rid: str = Query(None, description="Traffic record ID (SFWID)"),
):
    """Client terminated the respondent for fraud / quality (not a screen-out). Never re-routed."""
    return await _handle_project_survey_callback(request, _extract_rid(request, rid), "security")


@router.get("/surveyquotafull")
async def survey_quotafull_callback(
    request: Request,
    rid: str = Query(None, description="Traffic record ID (SFWID)"),
):
    """Callback when adhoc project survey quota is full."""
    return await _handle_project_survey_callback(request, _extract_rid(request, rid), "quotafull")


@router.get("/cpx-response")
async def cpx_callback(
    request: Request,
    msg: str = Query(None, description="Response type: complete or out (can also be message_id)"),
    status: str = Query(None, description="Response status: complete or out (alternative to msg)"),
    message_id: str = Query(None, description="Message ID (alternative identifier)"),
    trans_id: str = Query(None, description="Transaction ID (preferred, replaces message_id)"),
    rid: str = Query(None, description="CPX respondent ID (optional, for backwards compatibility)"),
    subid_2: Optional[str] = Query(None, alias="subid_2", description="RID passed via subid_2 from CPX"),
    sfwid: str = Query(None, description="SFWID passed via subid_1 from CPX - PRIMARY identifier"),
    subid_1: Optional[str] = Query(None, alias="subid_1", description="Legacy subid_1 (SFWID)"),
    subid: Optional[str] = Query(None, alias="subid", description="Legacy subid (SFWID)")
):
    """
    CPX Survey Callback Handler (LEGACY - prefer /cpx-api/cpx-postback for new integrations)
    
    URL formats supported:
    - /cpx-response?msg={type}&trans_id={trans_id}&sfwid={subid_1}
    - /cpx-response?msg={message_id}&status={status}&sfwid={subid_1}
    
    - msg: "complete" or "out" (terminate) OR can be message_id
    - status: "complete" or "out" (alternative to msg for status)
    - message_id: Message identifier
    - trans_id: Transaction ID (preferred identifier, replaces message_id)
    - sfwid: The SFWID (traffic record _id) passed via subid_1 - PRIMARY identifier
    
    Logic:
    1. Use sfwid (from subid_1) to find the traffic record
    2. Get the vendorId from the traffic record
    3. Look up vendor's redirect URL (completeRD or terminateRD)
    4. Append the original respondentId from the traffic record to vendor's redirect URL
    5. Update traffic status and redirect to vendor
    """
    try:
        if status:
            status_code = status
        elif msg and msg.lower() in ["complete", "out", "terminate", "quotafull", "quality_terminate"]:
            status_code = msg
        else:
            status_code = "out"
        
        resolved_sfwid = sfwid or subid_1 or subid
        resolved_rid = rid or subid_2
        print(
            f"ðŸ“¥ CPX Callback received: msg={msg}, resolved_status={status_code}, "
            f"sfwid={resolved_sfwid}, rid={resolved_rid}"
        )
        
        if not resolved_sfwid and not resolved_rid:
            return RedirectResponse(url=f"{FRONTEND_URL}/survey-error")
        
        decoded_sfwid = resolved_sfwid
        
        if status_code.lower() == "complete":
            new_status = "COMPLETE"
            redirect_type = "completeRD"
        else: 
            new_status = "TERMINATED"
            redirect_type = "terminateRD"
        
        # Async DB collections
        async_url_collection = get_async_url_parameters_collection()
        async_vendors_col = get_async_vendors_collection()
        async_logs_col = get_async_cpx_callback_logs_collection()
        
        # Immediate callback logging (Async)
        initial_log_id = None
        try:
            initial_log_entry = {
                "timestamp": datetime.utcnow(),
                "callback_url": str(request.url),
                "msg_param": msg,
                "status_code": status_code,
                "new_status": new_status,
                "decoded_sfwid": decoded_sfwid,
                "rid_received": resolved_rid,
                "trans_id": trans_id,
                "processing_status": "pending",
                "success": False
            }
            log_result = await async_logs_col.insert_one(initial_log_entry)
            initial_log_id = log_result.inserted_id
        except Exception as log_error:
            print(f"[warn] Failed to log callback: {log_error}")
        
        # Idempotency Check (Async)
        hour_bucket = datetime.utcnow().strftime("%Y%m%d%H")
        callback_key = f"{decoded_sfwid}:{new_status}:{hour_bucket}"
        
        existing_callback = await async_logs_col.find_one({
            "callback_key": callback_key,
            "success": True
        })
        if existing_callback:
            print(f"[warn] Duplicate CPX callback: {callback_key}")
            existing_redirect = existing_callback.get("vendor_redirect_url")
            if existing_redirect:
                # The saved URL is from before the Panel token was added: sign it again,
                # or the Panel rejects the member with "Invalid redirect token" (2026-11-29).
                try:
                    _dup_rec = await async_url_collection.find_one({"_id": ObjectId(decoded_sfwid)}, {"panelId": 1, "params": 1}) or {}
                except Exception:
                    _dup_rec = {}
                return RedirectResponse(url=_panel_signed_redirect(existing_redirect, _dup_rec))
            return RedirectResponse(url=f"{FRONTEND_URL}/survey-error")
        
        # Find traffic record asynchronously
        traffic_record = None
        if decoded_sfwid:
            try:
                traffic_record = await async_url_collection.find_one({"_id": ObjectId(decoded_sfwid)})
            except Exception:
                pass
            
            if not traffic_record:
                traffic_record = await async_url_collection.find_one({"_id": decoded_sfwid})

        # Fallback path: CPX may return only RID (vendor respondent ID) in some integrations.
        # Use most recent traffic record for that respondent.
        if not traffic_record and resolved_rid:
            traffic_record = await async_url_collection.find_one(
                {"respondentId": str(resolved_rid)},
                sort=[("createdAt", -1)]
            )
            if traffic_record:
                decoded_sfwid = str(traffic_record.get("_id"))
                print(f"â„¹ï¸ CPX callback matched by rid fallback: rid={resolved_rid}, sfwid={decoded_sfwid}")
        
        if not traffic_record:
            print(f"âŒ No traffic record found for SFWID={decoded_sfwid}, rid={resolved_rid}")
            return RedirectResponse(url=f"{FRONTEND_URL}/survey-error")
        
        traffic_id = str(traffic_record["_id"])
        vendor_id = traffic_record.get("vendorId")
        original_respondent_id = traffic_record.get("respondentId")
        
        # Look up vendor asynchronously
        vendor = None
        vendor_redirect_url = None
        
        if vendor_id:
            vendor = await async_vendors_col.find_one({"vid": vendor_id})
            if not vendor and str(vendor_id).isdigit():
                vendor = await async_vendors_col.find_one({"vid": int(vendor_id)})
                
            if vendor:
                redirect_urls = vendor.get(redirect_type, [])
                vendor_variable = vendor.get("vendorVariable", "rid")
                
                if redirect_urls and len(redirect_urls) > 0:
                    base_url = redirect_urls[0].strip()
                    if base_url:
                        # Smarter URL construction to avoid double RID=
                        if base_url.endswith(f"&{vendor_variable}=") or base_url.endswith(f"?{vendor_variable}="):
                            vendor_redirect_url = f"{base_url}{original_respondent_id}"
                        elif f"&{vendor_variable}=" in base_url or f"?{vendor_variable}=" in base_url:
                            # If it's already there but has no value, we might have RID=&RID=
                            # Best to just append if not clearly at the end
                            if base_url.endswith(f"{vendor_variable}="):
                                vendor_redirect_url = f"{base_url}{original_respondent_id}"
                            else:
                                separator = "&" if "?" in base_url else "?"
                                vendor_redirect_url = f"{base_url}{separator}{vendor_variable}={original_respondent_id}"
                        else:
                            separator = "&" if "?" in base_url else "?"
                            vendor_redirect_url = f"{base_url}{separator}{vendor_variable}={original_respondent_id}"

        # Update traffic record asynchronously
        update_data = {
            "status": new_status,
            "updatedAt": datetime.utcnow(),
            "cpxCallbackUrl": str(request.url)
        }
        if vendor_redirect_url:
            update_data["outUrl"] = vendor_redirect_url
        if new_status == "COMPLETE":
            update_data["completedAt"] = datetime.utcnow()
        
        await async_url_collection.update_one(
            {"_id": ObjectId(traffic_id)},
            {"$set": update_data}
        )
        
        # Update callback log asynchronously
        if initial_log_id:
            try:
                await async_logs_col.update_one(
                    {"_id": initial_log_id},
                    {"$set": {
                        "callback_key": callback_key,
                        "processing_status": "completed",
                        "traffic_id": traffic_id,
                        "traffic_found": traffic_record is not None,
                        "vendor_id": vendor_id,
                        "vendor_found": vendor is not None,
                        "vendor_name": vendor.get("name") if vendor else None,
                        "respondent_id": original_respondent_id,
                        "redirect_type": redirect_type,
                        "vendor_redirect_url": vendor_redirect_url,
                        "success": vendor_redirect_url is not None,
                        "completed_at": datetime.utcnow()
                    }}
                )
            except Exception as log_error:
                print(f"[warn] Failed to update CPX log: {log_error}")
        
        # Encrypt rid and append panel= to the redirect URL (Panel vendors only).
        # AES-256-GCM encryption prevents URL spoofing / fabricated completions.
        if vendor_redirect_url:
            _panel_placeholders = {
                "{PANEL}", "[PANEL]", "[%PANEL%]", "%PANEL%", "[PANEL%]", "{PANELIST}", "[PANELIST]"
            }
            _raw_panel = (
                traffic_record.get("panelId")
                or (traffic_record.get("params") or {}).get("panel")
                or ""
            )
            _cpx_panel_id = str(_raw_panel).strip()[:50]
            if _cpx_panel_id and _cpx_panel_id.upper() not in _panel_placeholders:
                import os as _os2, base64 as _b642
                from urllib.parse import (
                    urlparse as _urlparse2, parse_qs as _parse_qs2,
                    urlencode as _urlencode2, urlunparse as _urlunparse2,
                )
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM as _AESGCM2

                _parsed2 = _urlparse2(vendor_redirect_url)
                _params2 = _parse_qs2(_parsed2.query, keep_blank_values=True)
                _secret_hex2 = _os2.environ.get("REDIRECT_TOKEN_SECRET", "")
                _rid_val2 = (_params2.get("rid") or [""])[0]
                if _rid_val2 and _secret_hex2 and len(_secret_hex2) == 64:
                    try:
                        _key2 = bytes.fromhex(_secret_hex2)
                        _nonce2 = _os2.urandom(12)
                        _ct2 = _AESGCM2(_key2).encrypt(_nonce2, _rid_val2.encode(), None)
                        _params2["rid"] = [_b642.urlsafe_b64encode(_nonce2 + _ct2).decode().rstrip("=")]
                    except Exception as _enc_err2:
                        print(f"WARNING: CPX rid encryption failed: {_enc_err2}")
                _params2["panel"] = [_cpx_panel_id]
                vendor_redirect_url = _urlunparse2(
                    _parsed2._replace(query=_urlencode2({k: v[0] for k, v in _params2.items()}))
                )

        # Handle final redirect
        if new_status == "COMPLETE":
            if vendor_redirect_url:
                print(f"CPX Complete (ASYNC): Redirecting to vendor: {vendor_redirect_url}")
                return RedirectResponse(url=vendor_redirect_url)
            else:
                return RedirectResponse(url=f"{FRONTEND_URL}/thankyou")
        else:
            # CPX TERMINATED: Try to redirect to a random CINT survey as fallback
            # (not Panel members: they go back to the survey wall after every survey)
            try:
                cint_result = None if survey_routing.panel_step_by_step(traffic_record) else                     await get_random_cint_fallback_link(traffic_record, traffic_id)
                if cint_result:
                    print(f"CINT fallback: Redirecting CPX-terminated user to Cint survey {cint_result['survey_id']}")
                    return RedirectResponse(url=cint_result["entry_link"])
            except Exception as cint_err:
                print(f"WARNING: CINT fallback failed: {cint_err}")

            # CINT fallback failed - redirect to vendor terminate URL
            if vendor_redirect_url:
                print(f"CPX terminated, CINT fallback failed: Redirecting to vendor terminate: {vendor_redirect_url}")
                return RedirectResponse(url=vendor_redirect_url)
            else:
                return RedirectResponse(url=ZOHO_TERMINATE_URL)
        
    except Exception as e:
        print(f"âŒ Error in CPX callback: {e}")
        import traceback
        traceback.print_exc()
        
        error_log = {
            "timestamp": datetime.utcnow(),
            "callback_url": str(request.url),
            "msg_param": msg,
            "status_param": status,
            "sfwid_param": decoded_sfwid if 'decoded_sfwid' in locals() else resolved_sfwid,
            "success": False,
            "error": str(e),
            "error_type": type(e).__name__,
            "traceback": traceback.format_exc()
        }
        
        if get_async_cpx_callback_logs_collection() is not None:
            try:
                # Use await for async collection
                await get_async_cpx_callback_logs_collection().insert_one(error_log)
                print(f"ðŸ“ Logged error to callback logs")
            except Exception as log_err:
                print(f"[warn] Failed to log error: {log_err}")
        
        # Always redirect to terminate page on error
        return RedirectResponse(url=ZOHO_TERMINATE_URL)


@router.get("/api/cpx-callback-logs")
def get_cpx_callback_logs(
    request: Request,
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=100, description="Records per page"),
    success_filter: Optional[str] = Query(None, description="Filter by success status: true/false/all"),
    sfwid: Optional[str] = Query(None, description="Only callbacks for this traffic record (SFWID)"),
    q: Optional[str] = Query(None, description="Exact SFWID, respondent ID or RID received"),
):
    """
    Get CPX callback logs for monitoring
    Requires authentication
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        if cpx_callback_logs_collection is None:
            raise HTTPException(status_code=503, detail="Callback logs collection not initialized")
        
        # Build query
        query = {}
        if success_filter == "true":
            query["success"] = True
        elif success_filter == "false":
            query["success"] = False
        # Traffic page: a respondent's entry row shows its callbacks (joined by SFWID).
        and_terms = []
        sfwid_val = (sfwid or "").strip()
        if sfwid_val:
            and_terms.append({"$or": [{"decoded_sfwid": sfwid_val}, {"traffic_id": sfwid_val}]})
        q_val = (q or "").strip()
        if q_val:
            and_terms.append({"$or": [{"decoded_sfwid": q_val}, {"traffic_id": q_val},
                                      {"respondent_id": q_val}, {"rid_received": q_val}]})
        if and_terms:
            query["$and"] = and_terms

        skip = (page - 1) * page_size

        # Single aggregation to get counts + paginated results in one round-trip
        MAX_TIME_MS = 8000
        pipeline = [
            {"$match": query},
            {"$sort": {"timestamp": -1}},
            {"$facet": {
                "metadata": [
                    {"$group": {"_id": "$success", "count": {"$sum": 1}}}
                ],
                "data": [
                    {"$skip": skip},
                    {"$limit": page_size}
                ]
            }}
        ]
        facet_result = list(cpx_callback_logs_collection.aggregate(pipeline, maxTimeMS=MAX_TIME_MS))
        
        if facet_result:
            meta = facet_result[0].get("metadata", [])
            logs = facet_result[0].get("data", [])
        else:
            meta = []
            logs = []

        success_count = 0
        failed_count = 0
        for m in meta:
            if m["_id"] is True:
                success_count = m["count"]
            elif m["_id"] is False:
                failed_count = m["count"]
        total = success_count + failed_count

        # If filtered, total is only the matching subset
        if success_filter == "true":
            total = success_count
        elif success_filter == "false":
            total = failed_count
        
        total_pages = (total + page_size - 1) // page_size if total > 0 else 1
        
        # Convert ObjectId to string
        for log in logs:
            log["_id"] = str(log["_id"])
            if log.get("timestamp"):
                log["timestamp"] = log["timestamp"].isoformat()
        
        return {
            "logs": logs,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages
            },
            "stats": {
                "total": success_count + failed_count,
                "success": success_count,
                "failed": failed_count
            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error fetching CPX callback logs: {e}")
        raise HTTPException(status_code=500, detail=f"Error: {str(e)}")


@router.delete("/api/cpx-callback-logs")
def clear_cpx_callback_logs(request: Request):
    """
    Clear all CPX callback logs
    Requires authentication
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        if cpx_callback_logs_collection is None:
            raise HTTPException(status_code=503, detail="Callback logs collection not initialized")
        
        result = cpx_callback_logs_collection.delete_many({})
        
        return {
            "message": "Logs cleared",
            "deleted_count": result.deleted_count
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error clearing CPX callback logs: {e}")
        raise HTTPException(status_code=500, detail=f"Error: {str(e)}")


# ===================================================================================
# ZERO-DELAY IP PREFETCH ENDPOINT
# ===================================================================================
# This endpoint is called when the parsing page loads (before user clicks PROCEED)
# It captures the user's real IP from server headers (CloudFlare/Nginx) instantly
# This eliminates the 3-9 second delay of calling external IP services
# ===================================================================================

@router.get("/api/prefetch-ip")
def prefetch_client_ip(request: Request):
    """
    Instantly capture client IP from server headers on page load.
    
    This endpoint replaces the slow external IP service calls (ipify, ipinfo, ip.sb)
    by using CloudFlare/Nginx headers that are already available on every request.
    
    Benefits:
    - Instant (0ms) vs 3-9 seconds from external APIs
    - More reliable (always available, never fails)
    - Same IP the user will have when clicking through to CPX surveys
    
    Called by: TrafficFlowParser.jsx on component mount
    
    Returns:
        {
            "ip": "123.45.67.89",
            "source": "CF-Connecting-IP" | "X-Forwarded-For" | "X-Real-IP" | "direct",
            "userAgent": "Mozilla/5.0...",
            "timestamp": "2026-02-04T10:30:00.000Z"
        }
    """
    try:
        # Import IP extraction utilities
        from utils import extract_real_client_ip, extract_user_agent
        
        # Extract IP from headers (instant, no external calls)
        client_ip, ip_source = extract_real_client_ip(request)
        user_agent = extract_user_agent(request)
        
        # Log for monitoring
        geo_country = request.headers.get("CF-IPCountry", "").lower().strip()
        print(f"ðŸ“ Prefetch IP: {client_ip} (source: {ip_source}, geo_country: {geo_country or 'unknown'})")
        
        return JSONResponse(content={
            "ip": client_ip,
            "source": ip_source,
            "geoCountry": geo_country,
            "userAgent": user_agent,
            "timestamp": datetime.utcnow().isoformat() + "Z"
        })
        
    except Exception as e:
        print(f"âŒ Prefetch IP error: {e}")
        return JSONResponse(
            status_code=500,
            content={
                "ip": None,
                "source": "error",
                "error": str(e)
            }
        )


@router.post("/api/store")
async def store_url_params(request: Request, data: Dict[str, Any] = Body(...)):
    """
    Store URL parameters from survey tracking
    Creates a traffic record with vid, cc, rid if available
    Also attempts to allocate a survey to the respondent
    
    ZERO-DELAY OPTIMIZATION:
    - Client may provide prefetched IP from /api/prefetch-ip endpoint
    - If client provides valid IP, use it (maintains consistency with prefetch)
    - Otherwise, extract from server headers as fallback
    """
    await _refresh_ad_sources()
    try:
        if url_parameters_collection is None:
            raise HTTPException(status_code=500, detail="Database not connected")

        def normalize_country_code(raw_value: Any) -> str:
            """Return a normalized ISO2-like country code or empty string for placeholders."""
            placeholder_tokens = {
                "{CC}", "[CC]", "[%CC%]", "%CC%", "[CC%]", "{COUNTRY}", "[COUNTRY]"
            }
            value = str(raw_value or "").strip().upper()
            if not value or value in placeholder_tokens:
                return ""
            if value == "GB":
                return "UK"
            return value

        def normalize_panel_id(raw_value: Any) -> str:
            placeholder_tokens = {
                "{PANEL}", "[PANEL]", "[%PANEL%]", "%PANEL%", "[PANEL%]", "{PANELIST}", "[PANELIST]"
            }
            value = str(raw_value or "").strip()
            if not value or value.upper() in placeholder_tokens:
                return ""
            return value[:50]
        
        # Extract traffic parameters
        params = data.get('params', {})
        vendor_id = params.get('vid', '')
        country_code = normalize_country_code(params.get('cc', ''))
        _raw_rid = params.get('rid', '')
        # Detect unsubstituted CINT/Lucid variable placeholders (e.g. old entry links
        # that still use {RID} instead of [%RID%]).  Fall back to fedResponseID which
        # CINT always substitutes automatically with a real UUID.
        _UNSUBSTITUTED = {"{RID}", "{rid}", "[RID]", "[rid]", "{PID}", "{pid}",
                          "[%RID%]", "[%PID%]", "%RID%", "%PID%"}
        if not _raw_rid or _raw_rid in _UNSUBSTITUTED:
            respondent_id = params.get('fedResponseID') or params.get('fedresponseid') or _raw_rid or ''
        else:
            respondent_id = _raw_rid
        panel_id = normalize_panel_id(params.get('panel', ''))
        project_number = str(params.get('pid', '') or '').strip()
        api_flag = str(params.get('api', '') or '').strip().lower()
        is_project_adhoc_flow = api_flag == "false" and bool(project_number)
        # Router link: no pid; Torpedo qualifies the respondent and picks the survey
        is_router_flow = (
            api_flag == "false" and not project_number
            and str(params.get("route", "")).strip().lower() in {"1", "true", "yes"}
        )
        enable_cint_primary_fallback = os.getenv("ENABLE_CINT_PRIMARY_FALLBACK", "false").strip().lower() in {
            "1", "true", "yes", "on"
        }
        
        # Landing pre-screen terminate (asked one question per page): not living in
        # the detected country, no data consent, or under 18. Recorded as
        # PRESCREEN_TERM; the respondent goes to their vendor's terminate redirect
        # and never reaches a survey.
        prescreen_reason = str(data.get("prescreenTerm") or "").strip().lower()
        if prescreen_reason:
            if prescreen_reason not in {"country", "consent", "underage"}:
                raise HTTPException(status_code=400, detail="Unknown pre-screen reason")
            print(f"PRESCREEN TERM ({prescreen_reason}) vid={vendor_id} rid={respondent_id} panel={panel_id}")
            fwd_ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() or (request.client.host if request.client else "")
            now_utc = datetime.utcnow()
            try:
                await get_async_url_parameters_collection().insert_one({
                    "timestamp": now_utc.isoformat(),
                    "status": "PRESCREEN_TERM",
                    "prescreenTermReason": prescreen_reason,
                    "createdAt": now_utc,
                    "updatedAt": now_utc,
                    "respondentId": respondent_id,
                    "vendorId": vendor_id,
                    "countryCode": country_code,
                    "panelId": panel_id,
                    "params": params or {},
                    "url": str(data.get("url") or "")[:2000],
                    "clientIp": fwd_ip,
                    "userAgent": str(data.get("userAgent") or request.headers.get("user-agent") or "")[:500],
                })
            except Exception as rec_err:
                print(f"[warn] could not record pre-screen term: {rec_err}")
            redirect_url = f"{FRONTEND_URL}/survey-error?error=not_eligible"
            if vendor_id:
                try:
                    vendor_doc = await asyncio.wait_for(_resolve_vendor_async(vendor_id), timeout=3.0)
                    redirect_url = _build_vendor_redirect_url(vendor_doc, ["terminateRD"], redirect_url, respondent_id)
                except Exception:
                    pass
            if panel_id:
                redirect_url = f"{redirect_url}{'&' if '?' in redirect_url else '?'}panel={panel_id}"
            return JSONResponse(content={
                "allocation_success": False,
                "allocation_error": "prescreen_term",
                "prescreen_term": True,
                "redirect_url": redirect_url,
            })

        # Security check (question + hidden trap + minimum time). A failure is
        # final: the visit is recorded as SECURITY_TERM ("Security Term") and the
        # respondent goes to their vendor's terminate redirect — never to a survey.
        # A verified SurveyFieldwork Panel member skips the security check --
        # decided here from the panel's own profile, never from the browser.
        panel_member = bool(panel_id) and bool(await panel_profile.fetch(panel_id))
        if panel_member:
            bot_action, bot_reason, bot_attempt = "pass", "panel_member", 0
        else:
            bot_action, bot_reason, bot_attempt = bot_check.decide(data.get("botCheck"))
        if bot_action == "retry":
            # A stale question or a first wrong answer: ask again (nothing is
            # recorded and no survey is touched, so the CPX one-call rule holds).
            print(f"SECURITY RETRY ({bot_reason}, attempt {bot_attempt}) vid={vendor_id} rid={respondent_id}")
            return JSONResponse(content={
                "allocation_success": False,
                "allocation_error": "security_retry",
                "security_retry": True,
                "retry_reason": "wrong_answer" if bot_reason == "wrong_answer" else "refresh",
                "botCheck": bot_check.issue(attempt=bot_attempt),
            })
        if bot_action == "term":
            print(f"SECURITY TERM ({bot_reason}) vid={vendor_id} rid={respondent_id} panel={panel_id}")
            fwd_ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() or (request.client.host if request.client else "")
            now_utc = datetime.utcnow()
            try:
                await get_async_url_parameters_collection().insert_one({
                    "timestamp": now_utc.isoformat(),
                    "status": "SECURITY_TERM",
                    "securityTermReason": bot_reason,
                    "createdAt": now_utc,
                    "updatedAt": now_utc,
                    "respondentId": respondent_id,
                    "vendorId": vendor_id,
                    "countryCode": country_code,
                    "panelId": panel_id,
                    "params": params or {},
                    "url": str(data.get("url") or "")[:2000],
                    "clientIp": fwd_ip,
                    "userAgent": str(data.get("userAgent") or request.headers.get("user-agent") or "")[:500],
                })
            except Exception as rec_err:
                print(f"[warn] could not record security term: {rec_err}")
            redirect_url = f"{FRONTEND_URL}/survey-error?error=security"
            if vendor_id:
                try:
                    vendor_doc = await asyncio.wait_for(_resolve_vendor_async(vendor_id), timeout=3.0)
                    redirect_url = _build_vendor_redirect_url(vendor_doc, ["securityRD", "terminateRD"], redirect_url, respondent_id)
                except Exception:
                    pass
            redirect_url = _panel_signed_redirect(redirect_url, {"panelId": panel_id})
            return JSONResponse(content={
                "allocation_success": False,
                "allocation_error": "security_term",
                "security_term": True,
                "redirect_url": redirect_url,
            })

        traffic_id = None
        entry_link = None
        survey_id = None
        actual_provider = None
        allocation_success = False
        allocation_error = None  # Track allocation failure reason for debugging
        sfw_blocked = False  # fraud gate turned this entry away (Ad Traffic: no Panel-signup offer)
        
        # ===================================================================================
        # IP EXTRACTION: Prefer client-provided (from prefetch), fallback to server headers
        # ===================================================================================
        # The frontend calls /api/prefetch-ip on page load which returns server-side IP
        # The client then sends this IP in the request body for consistency
        # If client doesn't provide IP, we extract it ourselves from headers
        
        # Import utilities for server-side extraction
        from utils import extract_real_client_ip, extract_user_agent
        
        # Check if client provided IP (from browser-based collection)
        client_provided_ip = data.get('clientIp')
        client_ip_source = data.get('ipSource', 'unknown')
        geo_ip_country = normalize_country_code(data.get('ipCountry') or data.get('geoCountry') or "")

        # Validate client-provided IP (accept both IPv4 and IPv6)
        def is_valid_ip(ip_str):
            """Check if IP is valid (IPv4 or IPv6)"""
            if not ip_str or not isinstance(ip_str, str):
                return False
            # IPv4: contains dots
            # IPv6: contains colons
            # Basic validation - more robust than just checking for dots
            return ('.' in ip_str and ip_str.replace('.', '').replace(':', '').isdigit()) or \
                   (':' in ip_str and all(c in '0123456789abcdefABCDEF:' for c in ip_str))

        if client_provided_ip and is_valid_ip(client_provided_ip):
            # Use client-provided IP (from browser - CRITICAL for CPX compatibility)
            client_ip = client_provided_ip
            print(f"ðŸ“ Using browser-collected IP: {client_ip} (source: {client_ip_source})")
            print(f"   [ok] This IP will match what CPX sees when user clicks survey")
        else:
            # Fallback: Extract from server headers (may cause mismatch on mobile)
            client_ip, client_ip_source = extract_real_client_ip(request)
            print(f"ðŸ“ Using server-extracted IP: {client_ip} (source: {client_ip_source})")
            print(f"   [warn] Server IP may differ from browser IP on mobile networks")
        
        # Extract User-Agent from request headers (for CPX fingerprint matching)
        client_user_agent = data.get('userAgent') or request.headers.get("User-Agent") or ""
        print(f"ðŸ“± User-Agent: {client_user_agent[:80]}..." if len(client_user_agent) > 80 else f"ðŸ“± User-Agent: {client_user_agent}")
        
        # Ad attribution (utm_*, campaign/adset/ad ids, fbclid, _fbp/_fbc) + traffic_source,
        # plus SFW quality inputs (our visitor cookie id, browser bot signals)
        ad_fields = {
            **extract_ad_tracking(params, data, dict(request.cookies)),
            **entry_quality_fields(data),
        }
        # "Open in Chrome" split test (services/inapp_browser.py): which arm the
        # visitor was in, and whether this entry arrived in Chrome from the offer.
        if str(data.get("inAppArm") or "") in inapp_browser.ARMS:
            ad_fields["inAppArm"] = str(data["inAppArm"])
        if str((params or {}).get("from_inapp") or "") == "1":
            ad_fields["fromInApp"] = True
        # Country of the connecting IP as Cloudflare sees it (server-side, not
        # browser-supplied). The traffic service never stored geoIpCountry, so the
        # SFW geo check had nothing to compare against.
        cf_country = normalize_country_code(request.headers.get("CF-IPCountry") or "")
        if cf_country and cf_country not in {"XX", "T1"}:  # XX unknown, T1 Tor
            ad_fields["cfIpCountry"] = cf_country
        elif cf_country == "T1":
            ad_fields["cfIpTor"] = True

        # Extract device fingerprint from client
        device_fingerprint = data.get('deviceFingerprint', '')
        fingerprint_components = data.get('fingerprintComponents', {})
        
        # Extract email from client.
        # Fallback to common URL param names because parsing pages may only forward
        # query params and not a dedicated body email field.
        def _extract_user_email(payload: Dict[str, Any], parsed_params: Dict[str, Any]) -> str:
            candidate_keys = (
                "email",
                "email_id",
                "emailid",
                "user_email",
                "mail",
                "mail_id",
                "mailid",
            )

            body_email = str(payload.get("email") or "").strip()
            if body_email:
                return body_email

            for key in candidate_keys:
                value = parsed_params.get(key)
                if value is None:
                    continue
                candidate = str(value).strip()
                if candidate:
                    return candidate

            return ""

        user_email = _extract_user_email(data, params)

        # Qualification answers (routing engine) and Paid Ads PII. Paid Ads respondents
        # must give name, email, phone and panel consent; nobody else is asked for PII.
        ad_fields["qualificationAnswers"] = survey_routing.clean_answers(data.get("qualification"))
        # Panel members: study answers from earlier visits count (the landing page
        # no longer asks them), and today's are remembered for next time.
        if panel_id:
            try:
                _tdb = get_async_url_parameters_collection().database
                _remembered = await member_answers.recall(_tdb, panel_id)
                await member_answers.remember(_tdb, panel_id, ad_fields["qualificationAnswers"])
                ad_fields["qualificationAnswers"] = {**_remembered, **ad_fields["qualificationAnswers"]}
            except Exception as m_err:
                print(f"[warn] remembered answers skipped for {panel_id}: {m_err}")
        entry_vendor = None
        if vendor_id:
            try:
                entry_vendor = await asyncio.wait_for(_resolve_vendor_async(vendor_id), timeout=3.0)
            except Exception as v_err:
                print(f"[warn] vendor lookup for PII check failed: {v_err}")
        if survey_routing.is_paid_ads(entry_vendor, ad_fields.get("traffic_source")):
            pii, pii_error = survey_routing.clean_pii(data.get("pii"))
            if pii_error:
                raise HTTPException(status_code=400, detail=pii_error)
            # `email` (what the panel-lead promotion mails) only for panel opt-ins;
            # everyone's address is kept as contactEmail
            user_email = pii.pop("email", "")
            ad_fields.update(pii)
            ad_fields["paidAds"] = True
        else:
            # PII is collected from ad-network traffic only (owner, 2026-12-06): no
            # email from any other source, typed or passed in the entry link.
            user_email = ""
        if user_email:
            print(f"ðŸ“§ User email: {user_email}")

        # Extract CPX User Profiling Parameters (CRITICAL for survey matching)
        raw_day = data.get('birthday_day')
        raw_month = data.get('birthday_month')
        raw_year = data.get('birthday_year')
        
        # Safely convert to integers for formatting and provider use
        def to_safe_int(val, default=None):
            try:
                if val is None or val == "": return default
                return int(val)
            except (ValueError, TypeError):
                return default

        birthday_day = to_safe_int(raw_day)
        birthday_month = to_safe_int(raw_month)
        birthday_year = to_safe_int(raw_year)
        
        gender = data.get('gender', '').strip().lower()
        zip_code = data.get('zip_code', '').strip()
        known = await panel_profile.fetch(panel_id) if panel_id else None
        if known and (birthday_year is None or not gender):
            birthday_day = birthday_day or known["birthday_day"]
            birthday_month = birthday_month or known["birthday_month"]
            birthday_year = birthday_year or known["birthday_year"]
            gender = gender or known["gender"]
            zip_code = zip_code or known["zip_code"]
        # Ad traffic base profile (2026-12-05): date of birth and gender are required.
        if ad_fields.get("paidAds") and not known:
            if None in (birthday_day, birthday_month, birthday_year) or not gender:
                raise HTTPException(status_code=400, detail="Please enter your date of birth and gender.")
        ip_region = (data.get('ipRegion') or '').strip()   # state/province from ipinfo.io
        ip_city   = (data.get('ipCity')   or '').strip()   # city from ipinfo.io
        ip_postal = (data.get('ipPostal') or '').strip()   # postal/zip from ipinfo.io

        # Build geo-based profile variables (US state/zip â†’ Lucid variable IDs 45/47)
        effective_country = geo_ip_country or country_code
        # India: a Panel member's own state / city / PIN beat the IP guess (2026-11-29).
        _tgt = ((known or {}).get("targeting") or {}) if str(effective_country or "").upper() == "IN" else {}
        _tgt = {k: v for k, v in _tgt.items() if str(v or "").strip().lower() not in ("", "other")}  # "Other": use the IP
        geo_profiling_params = _build_geo_profiling_params(
            country_code=effective_country,
            ip_region=_tgt.get("state") or ip_region,
            ip_postal=_tgt.get("zip_code") or zip_code or ip_postal,
            ip_city=_tgt.get("city") or ip_city,
        )

        # If URL cc is missing/placeholder, use trusted geolocation country for routing.
        if not country_code and effective_country:
            country_code = effective_country

        cint_profiling_params = _derive_cint_profiling_params(
            birthday_day=birthday_day,
            birthday_month=birthday_month,
            birthday_year=birthday_year,
            gender=gender,
            extra_profile_params=geo_profiling_params,
        )
        profiling_data = {
            "birthday_day": birthday_day,
            "birthday_month": birthday_month,
            "birthday_year": birthday_year,
            "gender": gender,
            "zip_code": zip_code,
            "ip_region": ip_region,
            "ip_city": ip_city,
            "ip_postal": ip_postal,
            "cint_profile_params": cint_profiling_params,
        }
        # Targeting profile (state, city, PIN, children, NCCS): a panel member's
        # profile first, then what the landing page asked (services/respondent_profile.py).
        _, profile_answers = respondent_profile.split_answers(ad_fields.get("qualificationAnswers") or {})
        profiling_data = respondent_profile.merge(
            profiling_data, (known or {}).get("targeting") or {}, respondent_profile.from_landing_answers(profile_answers))
        if known and known.get("panelAnswers"):
            profiling_data["panelAnswers"] = known["panelAnswers"]  # codes for panel-question criteria
        if ad_fields.get("paidAds"):
            # Ad Traffic base profile in one place (stage 2): country from the IP
            # (Cloudflare first), state / city from the IP unless the visitor answered.
            ad_fields["adProfile"] = {
                "country": survey_routing.norm_country(ad_fields.get("cfIpCountry") or effective_country or country_code),
                "state": profiling_data.get("state") or ip_region,
                "city": profiling_data.get("city") or ip_city,
                "age": survey_routing.age_on(profiling_data),
                "gender": gender,
            }

        # Log profiling data if provided
        if birthday_day is not None and birthday_month is not None and birthday_year is not None:
            try:
                print(f"ðŸ“… User DOB: {birthday_year}-{birthday_month:02d}-{birthday_day:02d}")
            except Exception as e:
                print(f"ðŸ“… User DOB: {birthday_year}-{birthday_month}-{birthday_day} (format error: {e})")
        if gender:
            print(f"âš§ User gender: {gender}")
        if zip_code:
            print(f"ðŸ“® User zip/postal code: {zip_code}")

        if cint_profiling_params:
            print(f"CINT profiling params prepared: {cint_profiling_params}")

        # Log IP extraction for debugging
        if not client_ip:
            print("[warn] WARNING: No valid IP could be extracted! CPX API targeting may fail.")
        
        # ===================================================================================
        # STEP 1: CREATE TRAFFIC RECORD (SFWID) - ASYNCHRONOUS
        # ===================================================================================
        async_url_collection = get_async_url_parameters_collection()
        
        # If traffic service is available, use its async method
        if traffic_service and vendor_id and country_code and respondent_id:
            try:
                # Check if traffic_service has the async method we just added
                if hasattr(traffic_service, 'async_create_traffic_record'):
                    traffic_id = await traffic_service.async_create_traffic_record(
                        vendor_id=vendor_id,
                        country_code=country_code,
                        respondent_id=respondent_id,
                        url=data.get('url'),
                        user_agent=client_user_agent,
                        params=params,
                        client_ip=client_ip,
                        ip_source=client_ip_source,
                        device_fingerprint=device_fingerprint,
                        fingerprint_source="client",
                        fingerprint_components=fingerprint_components,
                        email=user_email,
                        profiling_data=profiling_data,
                        panel_id=panel_id,
                        extra_fields=ad_fields,
                    )
                else:
                    # Fallback to direct async insertion if service not updated yet
                    data.update(ad_fields)
                    data['timestamp'] = datetime.utcnow().isoformat()
                    data['status'] = 'INCOMPLETE'
                    data['createdAt'] = datetime.utcnow()
                    data['respondentId'] = respondent_id
                    data['vendorId'] = vendor_id
                    data['countryCode'] = country_code
                    result = await async_url_collection.insert_one(data)
                    traffic_id = str(result.inserted_id)
                
                print(f"[ok] Created traffic record (ASYNC SFWID): {traffic_id}")
            except Exception as e:
                print(f"[warn] Failed to create async traffic record: {e}")
        
        # Legacy fallback - store as before but async
        if not traffic_id:
            try:
                # Build a clean record instead of inserting raw request data
                # (raw data may contain non-BSON-serializable values)
                fallback_record = {
                    'timestamp': datetime.utcnow().isoformat(),
                    'status': 'INCOMPLETE',
                    'createdAt': datetime.utcnow(),
                    'updatedAt': datetime.utcnow(),
                    'respondentId': respondent_id,
                    'vendorId': vendor_id,
                    'countryCode': country_code,
                    'geoIpCountry': geo_ip_country,
                    'clientIp': client_ip,
                    'ipSource': client_ip_source,
                    'userAgent': client_user_agent,
                    'deviceFingerprint': device_fingerprint,
                    'params': params or {},
                    'panelId': panel_id,
                    'email': user_email,
                    'profilingData': profiling_data,
                    **ad_fields,
                }
                result = await async_url_collection.insert_one(fallback_record)
                traffic_id = str(result.inserted_id)
                print(f"[ok] Created traffic record (LEGACY FALLBACK): {traffic_id}")
            except Exception as fallback_err:
                print(f"[warn] Legacy fallback traffic record creation also failed: {fallback_err}")
                # traffic_id remains None; allocation block will be skipped gracefully
        
        # ===============================================================================
        # CASE 1: PROJECT-BASED (ADHOC) FLOW (api=false & pid=<project_number>)
        # ===============================================================================
        # SurveyFieldwork Panel members: our own projects first; CPX / Cint only when
        # nothing fits or our projects terminate them (after=projects on the way back).
        panel_first = (panel_member and not is_project_adhoc_flow and not is_router_flow
                       and survey_routing.panel_projects_first(params))
        if (is_project_adhoc_flow or is_router_flow or panel_first) and traffic_id:
            projects_col = get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS)
            record = await async_url_collection.find_one({"_id": ObjectId(traffic_id)}) or {}
            ip_country = survey_routing.norm_country(record.get("cfIpCountry") or country_code)
            answers = record.get("qualificationAnswers") or {}
            profile = record.get("profilingData") or {}
            try:
                bank = await survey_routing.load_bank(projects_col.database)
            except Exception as b_err:
                bank = {}
                print(f"[warn] question bank load failed: {b_err}")
            project_doc = None
            target = None        # the project this respondent is sent to
            route_reason = ""    # entry_link | prescreen_fail | country | router_link | project_closed
            no_country_survey = False  # no live project at all in this person's country -> CPX / Cint
            prescreen = None

            if is_project_adhoc_flow:
                print(f"Strategy: PROJECT-BASED (ADHOC). PID={project_number}, SFWID={traffic_id}")
                project_doc = await _resolve_live_project_async(project_number)
                if not project_doc or not (project_doc.get("liveLink") or project_doc.get("clientLink")):
                    # Paused, closed, missing or link-less study: a live study in the respondent's
                    # own country that they qualify for, or the vendor's terminate redirect.
                    route_reason = "project_closed"
                    print(f"Project {project_number} is not live -> live project in {ip_country}")
                else:
                    project_cc = survey_routing.norm_country(project_doc.get("countryCode"))
                    country_ok = not (survey_routing.country_routing_enabled()
                                      and project_cc and ip_country and project_cc != ip_country)
                    qual_ok, reasons = survey_routing.evaluate(project_doc, answers, profile, bank)
                    if survey_routing.project_qualification(project_doc, bank)["enabled"] or not (country_ok and qual_ok):
                        prescreen = {"surveyNo": str(project_doc.get("surveyNo")), "passed": country_ok and qual_ok,
                                     "reasons": ([] if country_ok else ["country"]) + reasons,
                                     "country": ip_country, "at": datetime.utcnow()}
                    if country_ok and qual_ok:
                        target, route_reason = project_doc, "entry_link"
                    else:
                        # For non-API studies, always search for another survey — no routing feature flag needed.
                        route_reason = "prescreen_fail" if country_ok else "country"
            elif panel_first:
                print(f"Strategy: PANEL MEMBER -> our projects first. country={ip_country}, SFWID={traffic_id}")
                route_reason = "panel_first"
            elif not survey_routing.routing_enabled():
                allocation_error = "No survey available"  # router links need SURVEY_ROUTING_ENABLED
            else:
                print(f"Strategy: ROUTER. country={ip_country}, SFWID={traffic_id}")
                route_reason = "router_link"

            if prescreen:
                await async_url_collection.update_one({"_id": ObjectId(traffic_id)}, {"$set": {"prescreen": prescreen}})

            # Router link, or the entry project didn't fit: next eligible survey in this country
            if target is None and route_reason in ("prescreen_fail", "country", "router_link", "panel_first", "project_closed"):
                try:
                    candidates = await asyncio.wait_for(survey_routing.eligible_projects(
                        async_url_collection, projects_col, record, ip_country,
                        [str(project_number)] if project_number else [],
                        # Panel members: highest chance of completing first (2026-11-24);
                        # live routing-enabled projects without qualifications are included
                        # Ad traffic too (stage 3, 2026-12-05): paid per complete.
                        objective="conversion" if route_reason == "panel_first" or ad_fields.get("paidAds") else "balanced",
                        same_country_any_live=route_reason == "project_closed"), timeout=5.0)
                    # Ad Traffic never goes to CPX / Cint (owner, 2026-12-06).
                    if not candidates and is_project_adhoc_flow and ip_country and not ad_fields.get("paidAds"):
                        no_country_survey = not await survey_routing.routable_projects(
                            projects_col, ip_country, same_country_any_live=True)
                except Exception as r_err:
                    candidates = []
                    print(f"[warn] routing lookup failed for {traffic_id}: {r_err}")
                if candidates:
                    target = candidates[0]
                elif route_reason == "panel_first":
                    print(f"Panel member {traffic_id}: none of our projects fits -> CPX / Cint")
                else:
                    allocation_error = "No survey available"

            if target is not None:
                survey_id = str(target.get("surveyNo") or project_number)
                entry_link, client_variable = await _build_project_entry_link(target, traffic_id)
                allocation_success = True
                actual_provider = "PROJECT"
                update_fields = {
                    "status": "INCOMPLETE",
                    "assignedSurveyId": survey_id,
                    "redirectUrl": entry_link,
                    "surveySource": "PROJECT",
                    "projectId": str(target.get("_id")),
                    "client_variable": client_variable,
                    "updatedAt": datetime.utcnow().isoformat(),
                    # how they arrived: panel/vendor pid link, router link, or re-routed at entry
                    "entryType": {"entry_link": "pid_link", "router_link": "router_link",
                                  "prescreen_fail": "rerouted_prescreen",
                                  "country": "rerouted_country",
                                  "project_closed": "rerouted_closed",
                                  "panel_first": "panel_project"}.get(route_reason, route_reason),
                }
                if route_reason != "entry_link":
                    # counted under the survey they actually entered
                    update_fields.update({"params.pid": survey_id, "params.api": "false",
                                          "routedFrom": "panel" if route_reason == "panel_first" else str(project_number or "router"),
                                          "entryPid": str(project_number or ""), "routingAttempt": 1})
                    if target.get("_alloc"):
                        update_fields["allocation"] = target["_alloc"]
                    if route_reason == "panel_first":
                        update_fields["panelFirst"] = True  # CPX / Cint if our projects terminate them
                        update_fields["surveyLoi"] = _as_loi(target.get("loi"))  # the Panel pays members by LOI
                        # where they go if our projects terminate them: this landing link again
                        landing_url = str(data.get("url") or "")
                        if not landing_url.startswith("http"):
                            from urllib.parse import urlencode as _urlencode
                            landing_url = f"{FRONTEND_URL}/takesurvey?{_urlencode({k: v for k, v in params.items() if isinstance(v, str)})}"
                        update_fields["panelReturnUrl"] = landing_url[:2000]
                session_id = await survey_routing.start_session(async_url_collection.database, record, ip_country)
                update_fields["routingSessionId"] = session_id
                await async_url_collection.update_one({"_id": ObjectId(traffic_id)}, {"$set": update_fields})
                if session_id:
                    await survey_routing.record_attempt(async_url_collection.database, session_id,
                                                        traffic_id, survey_id, route_reason)
                print(f"[ok] PROJECT allocation success: survey {survey_id} ({route_reason})")

                # SFW quality score (fail-open: a scoring problem never blocks entry)
                if sfw_quality.is_enabled():
                    try:
                        quality = await asyncio.wait_for(
                            sfw_quality.score_entry(async_url_collection, ObjectId(traffic_id), target),
                            timeout=3.0,
                        )
                    except Exception as q_err:
                        quality = None
                        print(f"[warn] SFW scoring skipped for {traffic_id}: {q_err}")
                    if quality:
                        print(f"SFW score {traffic_id}: {quality['sfwScore']} {quality['sfwBand']} {quality['sfwFlags']}")
                    if sfw_quality.should_block(quality, vendor_id, paid_ads=bool(ad_fields.get("paidAds"))):
                        allocation_success = False
                        entry_link = None
                        allocation_error = "No survey available"  # never says why
                        sfw_blocked = True
                        await async_url_collection.update_one(
                            {"_id": ObjectId(traffic_id)},
                            {"$set": {"status": "SFW_BLOCKED", "redirectUrl": None}},
                        )
                        if session_id:
                            await survey_routing.close_attempt(async_url_collection.database, session_id,
                                                               traffic_id, "SFW_BLOCKED", final=True)
            elif no_country_survey:
                # Off the project's books (params.pid) so an exchange complete never counts as ours.
                country_code = normalize_country_code(record.get("cfIpCountry") or "") or country_code
                await async_url_collection.update_one(
                    {"_id": ObjectId(traffic_id)},
                    {"$set": {"params.api": "true", "params.pid": "", "entryPid": str(project_number),
                              "entryType": "api_no_country_survey", "countryCode": country_code}})
                print(f"No live project in {ip_country} for {traffic_id} -> CPX / Cint")
            elif (route_reason or prescreen) and route_reason != "panel_first":
                await async_url_collection.update_one(
                    {"_id": ObjectId(traffic_id)},
                    {"$set": {"status": "NOT_ROUTED", "notRoutedReason": route_reason or "prescreen_fail",
                              "updatedAt": datetime.utcnow().isoformat()}},
                )

            if not allocation_success:
                print(f"PROJECT allocation failed: {allocation_error}")

        # ===============================================================================
        # CASE 2: CPX/CINT FLOW (Standard API flow)
        # ===============================================================================
        elif not allocation_success and vendor_id and country_code and traffic_id:
            print(f"ðŸ”€ Strategy: CPX ONLY at start. SFWID={traffic_id}")
        
        # ============================================
        # HELPER FUNCTION: CPX Allocation (ASYNCHRONOUS)
        # ============================================
        async def try_cpx_allocation():
            nonlocal allocation_success, entry_link, survey_id, actual_provider, allocation_error
            
            try:
                # Log CPX routing attempt
                print(f"ðŸ“ CPX ASYNC: IP={client_ip}, SFWID={traffic_id}")
                
                # Check if CPX service is available
                if cpx_service is None:
                    print("[warn] CPX ASYNC: CPX service not available")
                    allocation_error = "CPX service not available"
                    return False
                
                # Use internal mid context for tracking
                import uuid
                cpx_mid = uuid.uuid4().hex[:16]
                
                # Send BOTH identifiers to CPX:
                # - ext_user_id (vendor_user_id) = SFWID for callback correlation
                # - subid_2 = original RID for downstream vendor flow continuity
                cpx_vendor_user_id = traffic_id
                cpx_subid_2 = respondent_id
                
                # Select the correct method based on service capabilities
                if hasattr(cpx_service, 'async_fetch_and_allocate_for_respondent'):
                    result = await cpx_service.async_fetch_and_allocate_for_respondent(
                        vendor_user_id=cpx_vendor_user_id,
                        internal_tracking_id=traffic_id,
                        subid_2=cpx_subid_2,
                        user_ip=client_ip,
                        user_agent=client_user_agent,
                        country_code=country_code,
                        email=user_email,
                        birthday_day=birthday_day,
                        birthday_month=birthday_month,
                        birthday_year=birthday_year,
                        gender=gender,
                        zip_code=zip_code,
                    )
                else:
                    # Fallback to thread if async version not yet fully ready
                    result = await asyncio.to_thread(
                        cpx_service.fetch_and_allocate_for_respondent,
                        vendor_user_id=cpx_vendor_user_id,
                        internal_tracking_id=traffic_id,
                        subid_2=cpx_subid_2,
                        user_ip=client_ip,
                        user_agent=client_user_agent,
                        country_code=country_code,
                        email=user_email,
                        birthday_day=birthday_day,
                        birthday_month=birthday_month,
                        birthday_year=birthday_year,
                        gender=gender,
                        zip_code=zip_code,
                    )
                
                if result.get("success"):
                    entry_link = result.get("entry_link", "")
                    survey_id = result.get("survey_id", "")
                    allocation_success = True
                    actual_provider = "CPX"
                    allocation_error = None
                    
                    # Update traffic record asynchronously (only if we have a valid traffic_id)
                    if traffic_id:
                        async_url_collection = get_async_url_parameters_collection()
                        await async_url_collection.update_one(
                            {"_id": ObjectId(traffic_id)},
                            {"$set": {
                                "status": "INCOMPLETE",
                                "assignedSurveyId": str(survey_id),
                                "redirectUrl": entry_link,
                                "surveySource": "CPX",
                                "cpx_mid": cpx_mid,
                                # Survey length: the SurveyFieldwork Panel pays members by LOI.
                                "surveyLoi": _as_loi((result.get("survey") or {}).get("loi") or result.get("loi")),
                                "updatedAt": datetime.utcnow().isoformat(),
                            }}
                        )
                    else:
                        print("[warn] CPX allocation succeeded but no traffic_id to update record")
                    return True
                cpx_error = (
                    result.get("error")
                    or result.get("message")
                    or "No CPX survey available for this respondent"
                )
                allocation_error = f"CPX allocation failed: {cpx_error}"
                return False
                    
            except Exception as e:
                print(f"[warn] CPX async allocation error: {e}")
                allocation_error = f"CPX allocation exception: {str(e)}"
                return False

        
        # ============================================
        # HELPER FUNCTION: CINT Allocation (ASYNCHRONOUS)
        # ============================================
        async def try_cint_allocation():
            nonlocal allocation_success, entry_link, survey_id, actual_provider, allocation_error
            
            try:
                # Fetch fresh candidates from CINT offerwall API (Async)
                # Use GeoIP-verified country to avoid mismatch terminations
                effective_country = geo_ip_country or country_code
                respondent_age_for_cint = None
                age_str_for_cint = cint_profiling_params.get("42", "")
                if age_str_for_cint:
                    try:
                        respondent_age_for_cint = int(age_str_for_cint)
                    except (ValueError, TypeError):
                        pass
                if effective_country != country_code and country_code:
                    print(f"   ðŸŒ CINT allocation: using geoIpCountry={effective_country!r} (declared: {country_code!r})")
                member_floor = _panel_member_price_floor(effective_country) if str(vendor_id or "") in PANEL_VENDOR_IDS else None
                candidates = await fetch_cint_offerwall_candidates(effective_country, limit=50, respondent_age=respondent_age_for_cint,
                                                                   price_floor=member_floor)
                
                if not candidates:
                    allocation_error = "CINT fallback has no candidates for this country"
                    return False

                ai_allocation_meta = {"ranked": False}  # AI re-ranking retired; kept for the traffic record shape

                # Try candidates one by one until we get a working entry link
                # user_email is accessible from the enclosing /api/store scope
                for sid in candidates[:5]:
                    link = await create_cint_entry_link(
                        sid,
                        traffic_id,
                        user_email=user_email,
                        profiling_params=cint_profiling_params,
                    )
                    if link:
                        entry_link = link
                        survey_id = sid
                        allocation_success = True
                        actual_provider = "CINT"
                        allocation_error = None
                        
                        # Update traffic record asynchronously
                        async_url_collection = get_async_url_parameters_collection()
                        hashed_pid = hashlib.sha256(traffic_id.encode()).hexdigest()
                        try:
                            from tasks.cint_survey_cleanup import get_cached_offerwall as _cint_cache
                        except ImportError:
                            from .tasks.cint_survey_cleanup import get_cached_offerwall as _cint_cache
                        _cint_survey = next((x for x in (_cint_cache().get("surveys") or []) if str(x.get("SurveyNumber")) == str(survey_id)), {})
                        await async_url_collection.update_one(
                            {"_id": ObjectId(traffic_id)},
                            {"$set": {
                                "status": "INCOMPLETE",
                                "assignedSurveyId": survey_id,
                                "redirectUrl": entry_link,
                                "surveySource": "CINT",
                                # Survey length: the SurveyFieldwork Panel pays members by LOI.
                                "surveyLoi": _as_loi(_cint_survey.get("LengthOfInterview") or _cint_survey.get("BidLengthOfInterview")),
                                "currentCintSurveyId": survey_id,
                                "cint_hashed_pid": hashed_pid,
                                "cint_profiling_params": cint_profiling_params,
                                "geoIpCountry": geo_ip_country,
                                "aiAllocation": ai_allocation_meta,
                                "updatedAt": datetime.utcnow().isoformat(),
                            }}
                        )

                        # Record allocation in cint_metrics for completion-weighted scoring
                        try:
                            metrics_col = get_async_collection("cint_research", "cint_metrics")
                            await metrics_col.update_one(
                                {"survey_id": survey_id},
                                {"$inc": {"allocations": 1},
                                 "$set": {"last_allocation": datetime.utcnow()}},
                                upsert=True,
                            )
                        except Exception:
                            pass  # non-critical — don't block allocation

                        return True
                return False
                    
            except Exception as e:
                print(f"[warn] CINT async allocation error: {e}")
                allocation_error = f"CINT allocation exception: {str(e)}"
                return False
        
        # ===============================================================================
        # EXECUTE ALLOCATION STRATEGY
        # ===============================================================================
        # api=false&pid=<n> is an explicit request for ONE named project. If that
        # project could not be allocated, the correct outcome is an error - never a
        # CPX/CINT survey. This guard previously omitted is_project_adhoc_flow, so a
        # project that was missing, not live, or had no liveLink silently diverted the
        # respondent into CPX: the client's project lost the complete and the traffic
        # was attributed to the wrong source.
        # One exception (owner, 2026-12-17): no live project at all in the respondent's country.
        if is_project_adhoc_flow and not allocation_success and not no_country_survey:
            print(
                f"âŒ PROJECT flow failed for pid={project_number}; NOT falling back to "
                f"CPX/CINT. Reason: {allocation_error}"
            )
        elif ad_fields.get("paidAds") and not allocation_success:
            # Ad Traffic (owner, 2026-12-06): our projects only, never CPX / Cint.
            # Nothing fits -> Panel recruitment (dead end below), no pixel.
            print(f"Ad Traffic {traffic_id}: no project of ours fits -> Panel recruitment (no CPX / Cint)")
        elif not allocation_success and vendor_id and country_code and traffic_id:
            async def _run_allocation():
                nonlocal allocation_success, allocation_error
                # Try CPX allocation first (with 8s timeout)
                try:
                    await asyncio.wait_for(try_cpx_allocation(), timeout=8.0)
                except asyncio.TimeoutError:
                    print("â±ï¸ CPX allocation timed out after 8s")
                    allocation_error = "CPX allocation timed out"

                # If CPX fails and we have country code, fallback to CINT (with 12s timeout)
                if not allocation_success and country_code:
                    if enable_cint_primary_fallback:
                        print("ðŸ“Œ CPX allocation failed, attempting CINT fallback (enabled via env)...")
                        try:
                            await asyncio.wait_for(try_cint_allocation(), timeout=12.0)
                        except asyncio.TimeoutError:
                            print("â±ï¸ CINT allocation timed out after 12s")
                            allocation_error = "CINT allocation timed out"
                    else:
                        print("ðŸ“Œ CPX allocation failed; CINT primary fallback is disabled")
                        if not allocation_error:
                            allocation_error = "No CPX survey available for this respondent"

            # Overall allocation timeout: 15 seconds max
            try:
                await asyncio.wait_for(_run_allocation(), timeout=15.0)
            except asyncio.TimeoutError:
                print("â±ï¸ Overall allocation timed out after 15s")
                if not allocation_error:
                    allocation_error = "Survey allocation timed out (15s)"
        
        # ===============================================================================
        # BUILD RESPONSE
        # ===============================================================================
        response_data = {
            "id": str(traffic_id) if traffic_id else None,
            "type": actual_provider.lower() if actual_provider else "unknown",
            "entry_link": entry_link or "",
            "survey_id": survey_id or "",
            "traffic_id": str(traffic_id) if traffic_id else "",
            "allocation_success": allocation_success,
            "allocation_error": allocation_error,
            "source": actual_provider or "UNKNOWN",
            "debug_info": {
                "provider": actual_provider,
                "ip": client_ip,
                "country_code": country_code,
                "vendor_id": vendor_id,
            }
        }
        
        if not allocation_success:
            print(f"[warn] No allocation achieved. Error: {allocation_error}")
            if no_country_survey:
                await async_url_collection.update_one(
                    {"_id": ObjectId(traffic_id)},
                    {"$set": {"status": "NOT_ROUTED", "notRoutedReason": "no_country_survey",
                              "updatedAt": datetime.utcnow().isoformat()}})
            # Build vendor terminate redirect so the user is sent back to vendor
            if ad_fields.get("paidAds") and not sfw_blocked and traffic_id:
                # Ad Traffic dead end (stage 3): no survey fits -> Panel signup, credited
                # to the ad source. Fraud-gate blocks get the plain terminate page.
                record_now = await async_url_collection.find_one({"_id": ObjectId(traffic_id)}, {"traffic_source": 1, "adTracking": 1}) or {}
                response_data["redirect_url"] = ad_sources.panel_signup_url(record_now)
                await async_url_collection.update_one(
                    {"_id": ObjectId(traffic_id)},
                    {"$set": {"deadEnd": "panel_signup", "deadEndAt": datetime.utcnow()}})
            elif vendor_id:
                try:
                    vendor_doc = await _resolve_vendor_async(vendor_id)
                    terminate_url = _build_vendor_redirect_url(
                        vendor_doc, ["terminateRD"], ZOHO_TERMINATE_URL, respondent_id
                    )
                    terminate_url = _panel_signed_redirect(terminate_url, {"panelId": panel_id})
                    response_data["redirect_url"] = terminate_url
                    print(f"ðŸ”€ Terminate redirect: {terminate_url}")
                except Exception as vex:
                    print(f"[warn] Could not build vendor terminate URL: {vex}")
                    response_data["redirect_url"] = f"{ZOHO_TERMINATE_URL}?id={respondent_id}" if respondent_id else ZOHO_TERMINATE_URL
            else:
                response_data["redirect_url"] = f"{ZOHO_TERMINATE_URL}?id={respondent_id}" if respondent_id else ZOHO_TERMINATE_URL
        
        return response_data

    except HTTPException:
        raise
    except Exception as e:
        print(f"âŒ Error in /api/store: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Traffic store error: {str(e)}")


@router.get("/cpx/redirect")
async def cpx_redirect(request: Request, id: str = Query(..., description="Traffic record ID")):
    """
    Redirect to CPX survey entry link.
    
    The frontend calls this endpoint after successfully storing traffic data and allocating a survey.
    This endpoint:
    1. Retrieves the traffic record by ID
    2. Extracts the CPX entry link from redirectUrl
    3. Performs a 302 HTTP redirect to the survey
    
    The HTTP redirect (not JS redirect) is CRITICAL because:
    - CPX needs the request origin to match expectations
    - JS redirects can expose parameters in different ways
    - Server-side 302 redirect preserves CPX URL integrity
    """
    try:
        if url_parameters_collection is None:
            raise HTTPException(status_code=500, detail="Database not connected")
        
        # Get traffic record
        try:
            traffic_id = ObjectId(id)
            record = await get_async_url_parameters_collection().find_one({"_id": traffic_id})
        except Exception:
            # If ID is not a valid ObjectId, try as string match
            record = await get_async_url_parameters_collection().find_one({"_id": id})
        
        if not record:
            print(f"âŒ CPX Redirect: Traffic record not found: {id}")
            raise HTTPException(status_code=404, detail=f"Traffic record not found: {id}")
        
        # Get the entry link from the record
        entry_link = (record.get("redirectUrl") or record.get("entry_link") or "").strip()
        
        if not entry_link:
            print(f"âŒ CPX Redirect: No entry link in traffic record {id}")
            raise HTTPException(status_code=400, detail="No survey entry link available")
        
        # Validate redirect URL for safety while allowing CPX, CINT, and project links.
        parsed_entry_link = urlparse(entry_link)

        # Entry links are stored in three shapes and only one of them parses cleanly.
        # Supply the missing scheme and re-parse; validation still runs on the result,
        # including the CPX host allowlist, so this never skips a check.
        #
        #   "//host/path"  protocol-relative. urlparse finds the host but leaves the
        #                  scheme empty, so it CLEARS the host check and then fails
        #                  the validator with "URL must use HTTP or HTTPS". This is
        #                  what was 400ing live traffic.
        #   "host/path"    no scheme at all. urlparse reports hostname=None and treats
        #                  the whole string as a path, failing the host check.
        #   "/path"        a path on our own host, not a survey link. Deliberately
        #                  left alone so it fails the host check with a message
        #                  saying the stored value is relative.
        if not parsed_entry_link.scheme:
            if entry_link.startswith("//"):
                entry_link = f"https:{entry_link}"
                parsed_entry_link = urlparse(entry_link)
            elif not entry_link.startswith("/"):
                entry_link = f"https://{entry_link}"
                parsed_entry_link = urlparse(entry_link)

        entry_host = (parsed_entry_link.hostname or "").lower()
        survey_source = str(record.get("surveySource") or "").upper()

        if not entry_host:
            print(f"âŒ CPX Redirect: Invalid entry link host for traffic record {id}: {entry_link[:80]}...")
            raise HTTPException(
                status_code=400,
                detail="Survey entry link has no host (stored value is relative or malformed)",
            )

        is_local_dev = entry_host in {"localhost", "127.0.0.1", "::1"}
        if is_local_dev:
            if parsed_entry_link.scheme not in ("http", "https"):
                print(f"âŒ CPX Redirect: Invalid localhost scheme: {parsed_entry_link.scheme}")
                raise HTTPException(
                    status_code=400,
                    detail=f"Survey entry link uses unsupported scheme '{parsed_entry_link.scheme}'",
                )
        else:
            is_valid, error_msg = validate_redirect_url(entry_link, require_https=False)
            if not is_valid:
                print(
                    f"❌ CPX Redirect: rejected entry link for traffic record {id}: "
                    f"{error_msg} [scheme={parsed_entry_link.scheme or '(none)'}, "
                    f"host={entry_host or '(none)'}] {entry_link[:80]}..."
                )
                # scheme/host (never the full URL - it carries respondent ids) so a
                # live 400 names its own cause instead of needing a shell on the box.
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Invalid survey entry link: {error_msg} "
                        f"[scheme={parsed_entry_link.scheme or '(none)'}, host={entry_host or '(none)'}]"
                    ),
                )

        # CPX allocations must always redirect to a CPX-owned HTTPS host.
        # Match the apex or a true subdomain, NOT a bare suffix: endswith(
        # "cpx-research.com") alone also accepts "evilcpx-research.com", a
        # registrable domain an attacker could own and use to capture the 302.
        is_cpx_host = entry_host == "cpx-research.com" or entry_host.endswith(".cpx-research.com")
        if survey_source == "CPX":
            if parsed_entry_link.scheme != "https" or not is_cpx_host:
                print(
                    f"âŒ CPX Redirect: Invalid CPX host '{entry_host}' "
                    f"(source={survey_source}, id={id})"
                )
                raise HTTPException(status_code=400, detail="Invalid CPX entry link domain")
        
        # Perform HTTP 302 redirect (preserves CPX parameters and request integrity)
        print(f"[ok] CPX Redirect: Redirecting SFWID {id} to survey")
        return RedirectResponse(url=entry_link, status_code=302)
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"âŒ Error in /cpx/redirect: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"CPX redirect error: {str(e)}")


@router.get("/api/traffic/stats")
async def get_traffic_stats(
    request: Request,
    survey_id: str = Query(None, description="Optional survey ID to filter stats")
):
    """
    Get traffic statistics by status, optionally filtered by survey_id
    Requires authentication
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        if traffic_service is None:
            raise HTTPException(status_code=503, detail="Traffic service not initialized")
        
        # Check cache first (60s TTL to avoid repeated heavy queries)
        cache_key = _get_traffic_cache_key("stats", survey_id=survey_id)
        cached = _get_traffic_cached(cache_key)
        if cached is not None:
            return cached
        
        stats = await asyncio.to_thread(traffic_service.get_traffic_stats, survey_id=survey_id)
        _set_traffic_cached(cache_key, stats, ttl=60)
        return stats
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error getting traffic stats: {e}")
        raise HTTPException(status_code=500, detail=f"Stats error: {str(e)}")


@router.get("/api/traffic/project-stats")
async def get_project_traffic_stats(
    request: Request,
    pid: str = Query(..., description="Survey number (PID) to filter by"),
):
    """
    Get traffic stats for a specific project by its survey number.
    Filters api=false records matching the given pid.
    """
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")

        if traffic_service is None:
            raise HTTPException(status_code=503, detail="Traffic service not initialized")

        stats = await asyncio.to_thread(traffic_service.get_project_traffic_stats, pid)
        return stats
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error getting project traffic stats: {e}")
        raise HTTPException(status_code=500, detail=f"Project stats error: {str(e)}")


@router.post("/api/traffic/project-stats/batch")
async def get_projects_traffic_stats_batch(request: Request, payload: Dict[str, Any] = Body(...)):
    """Stats for up to 100 projects in one request: {"pids": [...]} -> {pid: stats}.
    The Projects page loads them 100 at a time instead of one request each."""
    session_id = request.headers.get("Authorization")
    if not session_id:
        raise HTTPException(status_code=401, detail="Missing session token")
    if traffic_service is None:
        raise HTTPException(status_code=503, detail="Traffic service not initialized")
    pids = [str(p) for p in (payload.get("pids") or []) if p not in (None, "")]
    if len(pids) > 100:
        raise HTTPException(status_code=400, detail="At most 100 pids per request")
    return await asyncio.to_thread(traffic_service.get_projects_traffic_stats, pids)


@router.get("/api/traffic/dashboard-stats")
async def get_dashboard_traffic_stats(
    request: Request,
    days: int = Query(7, ge=1, le=30, description="Number of days for daily trend"),
    survey_id: str = Query(None, description="Optional survey ID to filter stats"),
    bypass_cache: bool = Query(False, description="Force fresh stats"),
):
    """
    Get dashboard-oriented traffic stats:
    totals, status split, daily trend, top countries, and completes by source.
    Requires authentication.
    """
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")

        if traffic_service is None:
            raise HTTPException(status_code=503, detail="Traffic service not initialized")

        cache_key = _get_traffic_cache_key("dashboard_stats", days=days, survey_id=survey_id)
        if not bypass_cache:
            cached = _get_traffic_cached(cache_key)
            if cached is not None:
                return cached

        stats = await asyncio.to_thread(traffic_service.get_dashboard_traffic_stats, days=days, survey_id=survey_id)
        _set_traffic_cached(cache_key, stats, ttl=60)
        return stats
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error getting dashboard traffic stats: {e}")
        raise HTTPException(status_code=500, detail=f"Dashboard stats error: {str(e)}")


@router.get("/traffic/surveys-stats")
async def get_all_surveys_traffic_stats(request: Request):
    """
    Get aggregated traffic statistics (clicks and completes) for all surveys.
    Returns survey_id -> {"clicks": int, "completes": int} mapping.
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        if traffic_service is None:
            raise HTTPException(status_code=503, detail="Traffic service not initialized")
        
        surveys_stats = await asyncio.to_thread(traffic_service.get_all_surveys_traffic_stats)
        return {"surveys_stats": surveys_stats}
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error getting all surveys traffic stats: {e}")
        raise HTTPException(status_code=500, detail=f"Stats error: {str(e)}")


@router.post("/api/traffic/assign-survey")
def assign_survey_batch(
    request: Request,
    data: Dict[str, Any] = Body(...)
):
    """
    Assign a survey to a batch of NEW traffic records
    
    Body:
    {
        "survey_id": "57572480",
        "survey_url": "https://click.cpx-research.com/index.php",
        "client_id": "10754",
        "batch_size": 100
    }
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        if traffic_service is None:
            raise HTTPException(status_code=503, detail="Traffic service not initialized")
        
        # Extract parameters
        survey_id = data.get('survey_id')
        survey_url = data.get('survey_url')
        client_id = data.get('client_id')
        batch_size = data.get('batch_size', 100)
        
        if not all([survey_id, survey_url, client_id]):
            raise HTTPException(
                status_code=400,
                detail="Missing required fields: survey_id, survey_url, client_id"
            )
        
        # Perform batch assignment
        result = traffic_service.batch_assign_surveys(
            survey_id=survey_id,
            survey_url=survey_url,
            client_id=client_id,
            batch_size=batch_size
        )
        
        return result
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error assigning survey batch: {e}")
        raise HTTPException(status_code=500, detail=f"Assignment error: {str(e)}")


@router.get("/api/traffic/new-batch")
def get_new_traffic_batch(
    request: Request,
    batch_size: int = Query(100, ge=1, le=1000, description="Batch size (1-1000)")
):
    """
    Get a batch of NEW traffic records
    Requires authentication
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        if traffic_service is None:
            raise HTTPException(status_code=503, detail="Traffic service not initialized")
        
        batch = traffic_service.get_new_traffic_batch(batch_size)
        
        return {
            "count": len(batch),
            "batch_size": batch_size,
            "records": batch
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error getting traffic batch: {e}")
        raise HTTPException(status_code=500, detail=f"Batch error: {str(e)}")


@router.get("/api/traffic/list")
async def list_traffic_records(
    request: Request,
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Records per page"),
    status: Optional[str] = Query(None, description="Filter by status"),
    search: Optional[str] = Query(None, description="Search term"),
    survey_id: Optional[str] = Query(None, description="Filter by survey ID"),
    bypass_cache: bool = Query(False, description="Force fresh data"),
):
    """
    List all traffic records with pagination and optional filters
    Requires authentication
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        if traffic_service is None:
            raise HTTPException(status_code=503, detail="Traffic service not initialized")
        
        # Check cache first (skip if bypass_cache or search query)
        cache_key = _get_traffic_cache_key(
            "list", page=page, page_size=page_size, 
            status=status, search=search, survey_id=survey_id
        )
        
        # Don't cache search queries as they're usually unique
        if not bypass_cache and not search:
            cached_result = _get_traffic_cached(cache_key)
            if cached_result is not None:
                return cached_result
        
        result = await asyncio.to_thread(
            traffic_service.list_traffic_records,
            page=page,
            page_size=page_size,
            status=status,
            search=search,
            survey_id=survey_id,
        )
        
        # Cache the result (skip search queries)
        if not search:
            _set_traffic_cached(cache_key, result)
        
        return result
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error listing traffic records: {e}")
        raise HTTPException(status_code=500, detail=f"List error: {str(e)}")


@router.delete("/api/traffic/delete")
def delete_traffic_records(
    request: Request,
    data: Dict[str, Any] = Body(...)
):
    """
    Delete multiple traffic records by IDs
    
    Body:
    {
        "ids": ["id1", "id2", "id3"]
    }
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        if traffic_service is None:
            raise HTTPException(status_code=503, detail="Traffic service not initialized")
        
        ids = data.get('ids', [])
        if not ids:
            raise HTTPException(status_code=400, detail="No IDs provided")
        
        # Convert string IDs to ObjectId and delete
        object_ids = []
        for id_str in ids:
            try:
                object_ids.append(ObjectId(id_str))
            except Exception:
                pass  # Skip invalid IDs
        
        if not object_ids:
            raise HTTPException(status_code=400, detail="No valid IDs provided")
        
        result = traffic_service.traffic_collection.delete_many({"_id": {"$in": object_ids}})
        
        return {
            "deleted_count": result.deleted_count,
            "requested_count": len(ids)
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error deleting traffic records: {e}")
        raise HTTPException(status_code=500, detail=f"Delete error: {str(e)}")


# ============================================================================
# ASYNC TRAFFIC ENDPOINTS
# ============================================================================
# These endpoints return immediately with operation_id for long-running tasks

@router.post("/api/traffic/async/batch-assign")
def start_async_batch_assign(
    request: Request,
    data: Dict[str, Any] = Body(...)
):
    """
    Start async batch survey assignment for traffic records
    Returns operation_id immediately, poll for status
    
    Body:
    {
        "traffic_ids": ["id1", "id2", ...],
        "survey_id": "survey_id"
    }
    """
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        traffic_ids = data.get('traffic_ids', [])
        survey_id = data.get('survey_id')
        
        if not traffic_ids:
            raise HTTPException(status_code=400, detail="No traffic IDs provided")
        if not survey_id:
            raise HTTPException(status_code=400, detail="No survey ID provided")
        
        # Start async task
        try:
            from ..tasks.async_helpers import start_batch_assign_surveys
            operation_id = start_batch_assign_surveys(traffic_ids, survey_id)
            
            return {
                "status": "started",
                "operation_id": operation_id,
                "poll_url": f"/operations/async/{operation_id}/status",
                "message": f"Batch assignment started for {len(traffic_ids)} records"
            }
        except ImportError:
            raise HTTPException(status_code=503, detail="Async tasks not configured")
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error starting async batch assign: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/api/traffic/async/bulk-delete")
def start_async_bulk_delete(
    request: Request,
    data: Dict[str, Any] = Body(...)
):
    """
    Start async bulk delete of traffic records
    Returns operation_id immediately, poll for status
    
    Body:
    {
        "filter": {"status": "complete", "created_before": "2024-01-01"}
    }
    or
    {
        "ids": ["id1", "id2", ...]
    }
    """
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        filter_criteria = data.get('filter', {})
        ids = data.get('ids', [])
        
        if not filter_criteria and not ids:
            raise HTTPException(status_code=400, detail="Provide either filter or ids")
        
        try:
            from ..tasks.async_helpers import start_bulk_delete_traffic
            operation_id = start_bulk_delete_traffic(filter_criteria if filter_criteria else {"ids": ids})
            
            return {
                "status": "started",
                "operation_id": operation_id,
                "poll_url": f"/operations/async/{operation_id}/status",
                "message": "Bulk delete operation started"
            }
        except ImportError:
            raise HTTPException(status_code=503, detail="Async tasks not configured")
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error starting async bulk delete: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/api/traffic/async/generate-stats")
def start_async_generate_stats(
    request: Request,
    data: Dict[str, Any] = Body(default={})
):
    """
    Start async generation of comprehensive traffic statistics
    Returns operation_id immediately, poll for status
    
    Body (optional):
    {
        "date_range": {"start": "2024-01-01", "end": "2024-12-31"},
        "group_by": ["survey_id", "vendor", "status"]
    }
    """
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        date_range = data.get('date_range', {})
        group_by = data.get('group_by', ['status'])
        
        try:
            from ..tasks.async_helpers import start_traffic_stats_generation
            operation_id = start_traffic_stats_generation(date_range, group_by)
            
            return {
                "status": "started",
                "operation_id": operation_id,
                "poll_url": f"/operations/async/{operation_id}/status",
                "message": "Statistics generation started"
            }
        except ImportError:
            raise HTTPException(status_code=503, detail="Async tasks not configured")
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error starting async stats generation: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/traffic/async/reports/{report_id}")
def get_traffic_report(
    request: Request,
    report_id: str
):
    """
    Retrieve a generated traffic report by ID
    """
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        if traffic_service is None:
            raise HTTPException(status_code=503, detail="Traffic service not initialized")
        
        # Look up report in database
        db = traffic_service.traffic_collection.database
        report = db.traffic_reports.find_one({"_id": ObjectId(report_id)})
        
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")
        
        # Convert ObjectId to string
        report["_id"] = str(report["_id"])
        
        return report
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error retrieving traffic report: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/traffic/export")
def export_traffic_records(
    request: Request,
    status: Optional[str] = Query(None, description="Filter by status"),
    survey_id: Optional[str] = Query(None, description="Filter by survey ID"),
    start_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    limit: int = Query(10000, ge=1, le=50000, description="Maximum records to export"),
):
    """
    Export all historic traffic records with URL information
    
    Returns for each record:
    - SFWID (traffic record ID)
    - Redirect URL (survey entry URL)  
    - Client URL (appended vendor redirect URL with respondent ID)
    - Out URL (raw vendor redirect URL)
    - Status, timestamps, and other metadata
    
    Requires authentication
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        if url_parameters_collection is None:
            raise HTTPException(status_code=503, detail="Traffic collection not initialized")
        
        # Build query
        query = {}
        
        if status:
            query["status"] = status.upper()
        
        if survey_id:
            query["assignedSurveyId"] = survey_id
        
        if start_date or end_date:
            date_query = {}
            if start_date:
                try:
                    start_dt = datetime.strptime(start_date, "%Y-%m-%d")
                    date_query["$gte"] = start_dt
                except ValueError:
                    raise HTTPException(status_code=400, detail="Invalid start_date format. Use YYYY-MM-DD")
            if end_date:
                try:
                    end_dt = datetime.strptime(end_date, "%Y-%m-%d")
                    end_dt = end_dt.replace(hour=23, minute=59, second=59)
                    date_query["$lte"] = end_dt
                except ValueError:
                    raise HTTPException(status_code=400, detail="Invalid end_date format. Use YYYY-MM-DD")
            if date_query:
                query["createdAt"] = date_query
        
        # Get total count
        total_count = url_parameters_collection.count_documents(query)
        
        # Fetch records
        records = list(
            url_parameters_collection.find(query)
            .sort("createdAt", -1)
            .limit(limit)
        )
        
        # Serialize for export
        export_records = []
        for record in records:
            # Format dates
            created_at = record.get("createdAt")
            updated_at = record.get("updatedAt")
            assigned_at = record.get("assignedAt")
            completed_at = record.get("completedAt")
            
            export_record = {
                "sfwid": str(record.get("_id", "")),
                "status": record.get("status", ""),
                "vendor_id": record.get("vendorId", ""),
                "country_code": record.get("countryCode", ""),
                "respondent_id": record.get("respondentId", ""),
                "survey_id": record.get("assignedSurveyId", ""),
                # URL Fields
                "redirect_url": record.get("redirectUrl", ""),  # Survey entry URL
                "out_url": record.get("outUrl", ""),  # Client redirect URL (with respondent appended)
                "cpx_callback_url": record.get("cpxCallbackUrl", ""),  # Callback URL from CPX
                # Cint Fields
                "survey_source": record.get("surveySource", ""),
                "cint_entry_link": record.get("currentCintLink", ""),
                "cint_callback_url": record.get("cintCallbackUrl", ""),
                "cint_survey_id": record.get("currentCintSurveyId", ""),
                "cint_hashed_pid": record.get("cint_hashed_pid", ""),
                # Timestamps
                "created_at": created_at.isoformat() if created_at else None,
                "updated_at": updated_at.isoformat() if updated_at else None,
                "assigned_at": assigned_at.isoformat() if assigned_at else None,
                "completed_at": completed_at.isoformat() if completed_at else None,
                # Raw params
                "params": record.get("params", {}),
            }
            export_records.append(export_record)
        
        return {
            "total_available": total_count,
            "exported_count": len(export_records),
            "limit_applied": limit,
            "filters": {
                "status": status,
                "survey_id": survey_id,
                "start_date": start_date,
                "end_date": end_date,
            },
            "records": export_records
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error exporting traffic records: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Export error: {str(e)}")


@router.get("/api/traffic/export/csv")
def export_traffic_csv(
    request: Request,
    status: Optional[str] = Query(None, description="Display status: Complete, Incomplete, Quota Full, Terminate"),
    search: Optional[str] = Query(None, description="Same search as the traffic list"),
    survey_id: Optional[str] = Query(None, description="Filter by survey ID"),
    start_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD); default 30 days ago"),
    end_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    limit: int = Query(50000, ge=1, le=100000, description="Maximum records to export"),
):
    """
    Export traffic records as CSV, filtered exactly like the traffic list.

    Streams rows as they are read (only the exported fields are fetched), so the
    download starts at once instead of after all records are loaded. Without a
    start_date the export covers the last 30 days (owner 2026-11-18: the
    unfiltered export of ~790k records was too slow).
    """
    from fastapi.responses import StreamingResponse
    import io
    import csv
    from app.services.traffic_service import traffic_filter_query

    session_id = request.headers.get("Authorization")
    if not session_id:
        raise HTTPException(status_code=401, detail="Missing session token")
    if url_parameters_collection is None:
        raise HTTPException(status_code=503, detail="Traffic collection not initialized")

    query = traffic_filter_query(status, (search or "").strip() or None, survey_id)

    def _day(value: str, name: str) -> datetime:
        try:
            return datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid {name} format. Use YYYY-MM-DD")

    start_dt = _day(start_date, "start_date") if start_date else datetime.utcnow() - timedelta(days=30)
    date_query = {"$gte": start_dt}
    if end_date:
        date_query["$lte"] = _day(end_date, "end_date").replace(hour=23, minute=59, second=59)
    query["createdAt"] = date_query

    columns = [
        ("SFWID", "_id"), ("Status", "status"), ("Vendor ID", "vendorId"),
        ("Country Code", "countryCode"), ("Respondent ID", "respondentId"),
        ("Panelist ID", "panelId"), ("Survey ID", "assignedSurveyId"), ("Survey Source", "surveySource"),
        ("Redirect URL", "redirectUrl"), ("Client URL (Out URL)", "outUrl"),
        ("Return URL", "projectCallbackUrl"), ("CPX Callback URL", "cpxCallbackUrl"),
        ("Cint Entry Link", "currentCintLink"), ("Cint Callback URL", "cintCallbackUrl"),
        ("Cint Survey ID", "currentCintSurveyId"), ("Cint Hashed PID", "cint_hashed_pid"),
        ("Created At", "createdAt"), ("Assigned At", "assignedAt"), ("Completed At", "completedAt"),
    ]
    projection = {field: 1 for _, field in columns}

    def _cell(value) -> str:
        if value is None:
            return ""
        if isinstance(value, datetime):
            return value.isoformat()
        return str(value)

    def _rows():
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([label for label, _ in columns])
        cursor = (url_parameters_collection.find(query, projection)
                  .sort("createdAt", -1).limit(limit).batch_size(2000))
        try:
            for n, record in enumerate(cursor, 1):
                writer.writerow([_cell(record.get(field)) for _, field in columns])
                if n % 1000 == 0:
                    yield buf.getvalue().encode("utf-8")
                    buf.seek(0)
                    buf.truncate(0)
            yield buf.getvalue().encode("utf-8")
        finally:
            cursor.close()

    filename = f"traffic_export_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.csv"
    return StreamingResponse(_rows(), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename={filename}"})


# ============================================
# CPX DIAGNOSTIC ENDPOINTS
# ============================================

@router.get("/api/debug/cpx-test")
def test_cpx_multi_country(
    request: Request,
    countries: str = Query("IN,US,GB,CA", description="Comma-separated ISO2 country codes to test"),
    test_ip: Optional[str] = Query(None, description="Optional test IP (defaults to request IP)"),
):
    """
    CPX Multi-Country Diagnostic Endpoint
    
    Tests CPX API availability for multiple countries to diagnose screenout issues.
    This helps identify if the root cause is CPX survey inventory availability
    for specific regions (e.g., India).
    
    Returns count_available_surveys for each country tested.
    """
    import requests
    import hashlib
    import json
    
    try:
        # Get CPX credentials from environment or cpx_service
        app_id = os.getenv("CPX_APP_ID", "")
        secure_hash_key = os.getenv("CPX_SECURE_HASH_KEY", "")
        
        if not app_id or not secure_hash_key:
            # Try to get from cpx_service if injected
            if cpx_service:
                app_id = cpx_service.app_id
                secure_hash_key = cpx_service.secure_hash_key
        
        if not app_id or not secure_hash_key:
            raise HTTPException(status_code=503, detail="CPX credentials not configured")
        
        # Get test IP (use provided or extract from request)
        client_ip = test_ip or request.headers.get("CF-Connecting-IP") or \
                    request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or \
                    request.headers.get("X-Real-IP") or \
                    (request.client.host if request.client else "127.0.0.1")
        
        user_agent = request.headers.get("User-Agent", "Mozilla/5.0 Diagnostic Test")
        
        # Parse countries
        country_list = [c.strip().upper() for c in countries.split(",") if c.strip()]
        
        results = {
            "timestamp": datetime.utcnow().isoformat(),
            "test_ip": client_ip,
            "user_agent": user_agent[:80],
            "countries_tested": country_list,
            "results": {},
            "summary": {
                "total_tested": 0,
                "with_surveys": 0,
                "without_surveys": 0,
                "errors": 0
            }
        }
        
        CPX_API_URL = "https://live-api.cpx-research.com/api/get-surveys.php"
        
        for country in country_list:
            results["summary"]["total_tested"] += 1
            
            # Generate test ext_user_id
            test_ext_user_id = f"diagnostic_test_{country}_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}"
            secure_hash = hashlib.md5(f"{test_ext_user_id}-{secure_hash_key}".encode()).hexdigest()
            
            params = {
                "app_id": app_id,
                "ext_user_id": test_ext_user_id,
                "output_method": "api",
                "ip_user": client_ip,
                "user_agent": user_agent,
                "limit": 100,
                "secure_hash": secure_hash,
                "user_country_code": country,
            }
            
            try:
                response = requests.get(CPX_API_URL, params=params, timeout=15)
                response.raise_for_status()
                data = response.json()
                
                count = data.get("count_available_surveys", 0)
                status = data.get("status", "unknown")
                message = data.get("message_not_found", "")
                surveys = data.get("surveys", []) or data.get("info", [])
                
                country_result = {
                    "count_available_surveys": count,
                    "status": status,
                    "message": message,
                    "survey_count_in_response": len(surveys) if surveys else 0,
                    "sample_survey": None,
                    "error": None
                }
                
                # Include sample survey info (without href for security)
                if surveys and len(surveys) > 0:
                    sample = surveys[0]
                    country_result["sample_survey"] = {
                        "id": sample.get("id"),
                        "title": sample.get("survey_title", sample.get("title", ""))[:50],
                        "loi": sample.get("loi"),
                        "payout_publisher_usd": sample.get("payout_publisher_usd"),
                        "conversion_rate": sample.get("conversion_rate")
                    }
                    results["summary"]["with_surveys"] += 1
                else:
                    results["summary"]["without_surveys"] += 1
                
                results["results"][country] = country_result
                
            except Exception as e:
                results["results"][country] = {
                    "count_available_surveys": 0,
                    "status": "error",
                    "message": str(e),
                    "survey_count_in_response": 0,
                    "sample_survey": None,
                    "error": str(e)
                }
                results["summary"]["errors"] += 1
        
        # Add diagnostic conclusion
        if results["summary"]["with_surveys"] == 0:
            results["diagnosis"] = "CRITICAL: No surveys found for ANY country. Check CPX credentials or account status."
        elif "IN" in results["results"] and results["results"]["IN"]["count_available_surveys"] == 0:
            other_countries_with_surveys = [c for c in country_list if c != "IN" and 
                                            results["results"].get(c, {}).get("count_available_surveys", 0) > 0]
            if other_countries_with_surveys:
                results["diagnosis"] = f"ROOT CAUSE IDENTIFIED: CPX has NO survey inventory for India (IN), but has surveys for {', '.join(other_countries_with_surveys)}. This explains the screenouts for Indian traffic."
            else:
                results["diagnosis"] = "No India surveys and no surveys for other tested countries."
        else:
            india_count = results["results"].get("IN", {}).get("count_available_surveys", 0)
            results["diagnosis"] = f"India has {india_count} surveys available. Screenouts may be due to filter settings or entry guard blocks."
        
        return results
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error in CPX multi-country test: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"CPX diagnostic error: {str(e)}")


@router.get("/api/debug/entry-guard-stats")
def get_entry_guard_stats(
    request: Request,
    hours: int = Query(24, ge=1, le=168, description="Hours to look back (1-168)"),
):
    """
    Entry Guard Analytics Endpoint
    
    Shows statistics about CPX entry guards to diagnose if duplicate
    ext_user_id blocking is contributing to screenouts.
    """
    try:
        if cpx_entry_guards_collection is None:
            raise HTTPException(status_code=503, detail="Entry guards collection not initialized")
        
        # Time window for recent stats
        since = datetime.utcnow() - timedelta(hours=hours)
        
        # Get overall counts by status
        status_counts = {}
        for status in [CPX_GUARD_STATUS_CREATED, CPX_GUARD_STATUS_REDIRECTED, CPX_GUARD_STATUS_LOCKED]:
            status_counts[status] = cpx_entry_guards_collection.count_documents({"status": status})
        
        # Get recent entries
        recent_count = cpx_entry_guards_collection.count_documents({"created_at": {"$gte": since}})
        
        # Get entries with duplicate attempts
        with_duplicates = cpx_entry_guards_collection.count_documents({"duplicate_attempt_count": {"$gt": 0}})
        
        # Get top duplicates (most blocked)
        top_duplicates = list(
            cpx_entry_guards_collection.find(
                {"duplicate_attempt_count": {"$gt": 0}},
                {"ext_user_id": 1, "duplicate_attempt_count": 1, "status": 1, "created_at": 1, "client_ip": 1}
            ).sort("duplicate_attempt_count", -1).limit(10)
        )
        
        for doc in top_duplicates:
            doc["_id"] = str(doc["_id"])
            if doc.get("created_at"):
                doc["created_at"] = doc["created_at"].isoformat()
        
        # Get recent entries with IPs (for geo analysis)
        recent_entries = list(
            cpx_entry_guards_collection.find(
                {"created_at": {"$gte": since}},
                {"ext_user_id": 1, "status": 1, "client_ip": 1, "created_at": 1}
            ).sort("created_at", -1).limit(20)
        )
        
        for entry in recent_entries:
            entry["_id"] = str(entry["_id"])
            if entry.get("created_at"):
                entry["created_at"] = entry["created_at"].isoformat()
        
        # Total count
        total_guards = cpx_entry_guards_collection.count_documents({})
        
        return {
            "timestamp": datetime.utcnow().isoformat(),
            "time_window_hours": hours,
            "total_guards": total_guards,
            "status_breakdown": status_counts,
            "recent_entries_count": recent_count,
            "entries_with_duplicate_attempts": with_duplicates,
            "duplicate_rate": round((with_duplicates / total_guards * 100), 2) if total_guards > 0 else 0,
            "top_blocked_ext_user_ids": top_duplicates,
            "recent_entries": recent_entries,
            "diagnosis": f"{'HIGH' if with_duplicates > total_guards * 0.2 else 'LOW'} duplicate rate ({with_duplicates}/{total_guards}). " + 
                        ("Entry guards may be blocking legitimate traffic." if with_duplicates > total_guards * 0.2 else "Entry guard blocking is not a significant factor.")
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error fetching entry guard stats: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Entry guard stats error: {str(e)}")


@router.get("/api/debug/cpx-diagnostic-logs")
def get_cpx_diagnostic_logs(
    request: Request,
    hours: int = Query(24, ge=1, le=168, description="Hours to look back (1-168)"),
    country: Optional[str] = Query(None, description="Filter by country code (e.g., IN, US)"),
    outcome: Optional[str] = Query(None, description="Filter by outcome (surveys_found, no_surveys_after_filter)"),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=100, description="Records per page"),
):
    """
    Get CPX diagnostic logs showing filter outcomes and survey availability.
    
    This helps identify if screenouts are due to:
    - No CPX surveys for the region
    - Over-restrictive filter settings
    - Specific rejection reasons (LOI, CPI, IR)
    """
    from db import cpx as _cpx_db

    try:
        # Connect to cpx_diagnostic_logs
        cpx_db = _cpx_db()
        diagnostic_logs = cpx_db["cpx_diagnostic_logs"]
        
        # Time window
        since = datetime.utcnow() - timedelta(hours=hours)
        
        # Build query
        query = {"timestamp": {"$gte": since}}
        if country:
            query["country_code"] = country.upper()
        if outcome:
            query["outcome"] = outcome
        
        # Get total count
        total = diagnostic_logs.count_documents(query)
        
        # Calculate pagination
        skip = (page - 1) * page_size
        total_pages = (total + page_size - 1) // page_size if total > 0 else 1
        
        # Fetch logs (newest first)
        logs = list(
            diagnostic_logs.find(query)
            .sort("timestamp", -1)
            .skip(skip)
            .limit(page_size)
        )
        
        # Convert ObjectId to string
        for log in logs:
            log["_id"] = str(log["_id"])
            if log.get("timestamp"):
                log["timestamp"] = log["timestamp"].isoformat()
        
        # Aggregations for summary
        country_stats = list(diagnostic_logs.aggregate([
            {"$match": {"timestamp": {"$gte": since}}},
            {"$group": {
                "_id": "$country_code",
                "total_requests": {"$sum": 1},
                "surveys_found": {"$sum": {"$cond": [{"$eq": ["$outcome", "surveys_found"]}, 1, 0]}},
                "no_surveys": {"$sum": {"$cond": [{"$eq": ["$outcome", "no_surveys_after_filter"]}, 1, 0]}},
                "avg_cpx_surveys": {"$avg": "$cpx_response.surveys_returned"},
                "avg_after_filter": {"$avg": "$filter_results.surveys_after_filter"}
            }},
            {"$sort": {"total_requests": -1}}
        ]))
        
        # Get filter rejection breakdown
        rejection_totals = list(diagnostic_logs.aggregate([
            {"$match": {"timestamp": {"$gte": since}}},
            {"$group": {
                "_id": None,
                "total_loi_rejected": {"$sum": "$filter_results.rejection_stats.loi_too_high"},
                "total_cpi_rejected": {"$sum": "$filter_results.rejection_stats.cpi_too_low"},
                "total_ir_rejected": {"$sum": "$filter_results.rejection_stats.ir_too_low"},
                "total_no_href": {"$sum": "$filter_results.rejection_stats.no_href"},
            }}
        ]))
        
        rejection_summary = rejection_totals[0] if rejection_totals else {
            "total_loi_rejected": 0,
            "total_cpi_rejected": 0,
            "total_ir_rejected": 0,
            "total_no_href": 0
        }
        if "_id" in rejection_summary:
            del rejection_summary["_id"]
        
        return {
            "timestamp": datetime.utcnow().isoformat(),
            "time_window_hours": hours,
            "filters_applied": {
                "country": country,
                "outcome": outcome
            },
            "country_summary": country_stats,
            "rejection_summary": rejection_summary,
            "logs": logs,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages
            },
            "diagnosis": _generate_diagnostic_summary(country_stats, rejection_summary) if country_stats else "No diagnostic data available"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error fetching CPX diagnostic logs: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Diagnostic logs error: {str(e)}")


def _generate_diagnostic_summary(country_stats: list, rejection_summary: dict) -> str:
    """Generate a human-readable diagnostic summary"""
    summary_parts = []
    
    # Check India specifically
    india_stats = next((s for s in country_stats if s["_id"] == "IN"), None)
    if india_stats:
        success_rate = round((india_stats["surveys_found"] / india_stats["total_requests"] * 100), 1) if india_stats["total_requests"] > 0 else 0
        if success_rate < 10:
            summary_parts.append(f"CRITICAL: India survey success rate is only {success_rate}% ({india_stats['surveys_found']}/{india_stats['total_requests']})")
        elif success_rate < 50:
            summary_parts.append(f"WARNING: India survey success rate is low at {success_rate}%")
    
    # Check rejection reasons
    total_rejections = sum([
        rejection_summary.get("total_loi_rejected", 0),
        rejection_summary.get("total_cpi_rejected", 0),
        rejection_summary.get("total_ir_rejected", 0),
        rejection_summary.get("total_no_href", 0)
    ])
    
    if total_rejections > 0:
        cpi_pct = round((rejection_summary.get("total_cpi_rejected", 0) / total_rejections * 100), 1) if total_rejections > 0 else 0
        if cpi_pct > 50:
            summary_parts.append(f"CPI filter is rejecting {cpi_pct}% of surveys. Consider lowering min_cpi.")
        
        loi_pct = round((rejection_summary.get("total_loi_rejected", 0) / total_rejections * 100), 1) if total_rejections > 0 else 0
        if loi_pct > 50:
            summary_parts.append(f"LOI filter is rejecting {loi_pct}% of surveys. Consider increasing max_loi.")
    
    return " | ".join(summary_parts) if summary_parts else "No critical issues detected"


# ============================================================================
# VENDOR TRAFFIC INTEGRATION
# ============================================================================
# Flow: Vendor â†’ /takesurvey (parsing page) â†’ Client live link
#        â†’ Client returns via /vendor-response â†’ Vendor redirect URL
# ============================================================================


@router.get("/takesurvey")
async def vendor_takesurvey(
    request: Request,
    api: str = Query(None, description="Use 'false' with pid for project-based flow"),
    pid: str = Query(None, description="Project number (surveyNo) from study pool"),
    vid: str = Query(None, description="Vendor ID"),
    cc: str = Query(None, description="Country code (ISO2)"),
    rid: str = Query(None, description="Respondent ID from vendor — stored, replaced with SFWID"),
):
    """
    Vendor Traffic Parsing Page

    Receives vendor traffic, creates a traffic record (SFWID), resolves the live
    project from the study pool, injects SFWID into the client's live link, and
    immediately redirects the respondent to the client survey.

    URL format:
        /takesurvey?api=false&pid=<project_no>&vid=<vendor_id>&cc=<country_code>&rid=<respondent_id>

    Traffic flow:
        Vendor â†’ /takesurvey â†’ Client live link (SFWID injected)
            â†’ /vendor-response?status=<status>&sfwid=<SFWID>
                â†’ Vendor redirect URL (original RID appended)
    """
    try:
        print(f"ðŸ“¥ /takesurvey hit: api={api}, pid={pid}, vid={vid}, cc={cc}, rid={rid}")

        placeholder_tokens = {"{CC}", "[CC]", "[%CC%]", "%CC%", "[CC%]", "{COUNTRY}", "[COUNTRY]"}

        api_flag = str(api or "").strip().lower()
        # All traffic (both CPX/CINT api=true and project-based api=false&pid)
        # must go through the frontend parsing page first. The /api/store endpoint
        # already handles the project flow when pid is present (is_project_adhoc_flow).
        is_project_flow = False  # always route through frontend

        # Serve the frontend parser page for all /takesurvey requests.
        # We serve index.html directly so the URL stays at /takesurvey (no redirect).
        if not is_project_flow:
            normalized_cc = str(cc or "").strip().upper()
            if normalized_cc == "GB":
                normalized_cc = "UK"

            if normalized_cc in placeholder_tokens:
                normalized_cc = ""

            if normalized_cc:
                cc = normalized_cc

            # cc can be inferred later from geo IP on /api/store when omitted by vendor.
            # Ad clicks carry no per-person rid; the parser page mints one.
            qp = request.query_params
            if not rid:
                await _refresh_ad_sources()
            if not vid or (not rid and not is_ad_click(qp)):
                print("âŒ /takesurvey: Missing required params (vid, rid)")
                return RedirectResponse(url=f"{FRONTEND_URL}/survey-error?error=missing_params")

            import os as _os
            from fastapi.responses import FileResponse as _FileResponse
            react_index = "/var/www/campaign_platform/Campaign_platform/dist/index.html"
            if _os.path.exists(react_index):
                print(f"â†ªï¸ /takesurvey: Serving React app directly (URL preserved at /takesurvey)")
                return _FileResponse(react_index)

            # Fallback for dev environments where dist/ is not present
            forwarded_query = request.url.query or ""
            parser_url = f"{FRONTEND_URL}/survey-start"
            if forwarded_query:
                parser_url = f"{parser_url}?{forwarded_query}"
            print(f"â†ªï¸ /takesurvey: Fallback redirect to parser page: {parser_url}")
            return RedirectResponse(url=parser_url)

        if not vid or not cc or not rid:
            print("âŒ /takesurvey: Missing required params (vid, cc, rid)")
            return RedirectResponse(url=f"{FRONTEND_URL}/survey-error?error=missing_params")

        project_number = str(pid).strip()
        vendor_id_raw = str(vid).strip()
        country_code = str(cc).strip().lower()
        respondent_id = str(rid).strip()

        # Try to coerce vendor_id to int; keep as string otherwise
        try:
            vendor_id = int(vendor_id_raw)
        except (ValueError, TypeError):
            vendor_id = vendor_id_raw

        # --- Step 1: Resolve vendor (for later use in /vendor-response) ---
        vendor_doc = await _resolve_vendor_async(vendor_id)
        if not vendor_doc:
            print(f"[warn] /takesurvey: Vendor {vendor_id} not found — proceeding without vendor record")

        # --- Step 2: Resolve project from study pool ---
        project_doc = await _resolve_live_project_async(project_number)
        if not project_doc:
            print(f"âŒ /takesurvey: Live project not found for pid={project_number}")
            return RedirectResponse(
                url=f"{FRONTEND_URL}/survey-error?error=project_not_found&pid={project_number}"
            )

        base_live_link = (
            project_doc.get("liveLink")
            or project_doc.get("clientLink")
            or ""
        ).strip()

        if not base_live_link:
            print(f"âŒ /takesurvey: Project {project_number} has no live link configured")
            return RedirectResponse(
                url=f"{FRONTEND_URL}/survey-error?error=no_live_link&pid={project_number}"
            )

        # --- Step 3: Create traffic record ---
        ip_source = "CF-Connecting-IP"
        client_ip = (
            request.headers.get("CF-Connecting-IP")
            or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            or request.headers.get("X-Real-IP")
            or (request.client.host if request.client else "")
        )
        user_agent = request.headers.get("User-Agent", "")

        traffic_record = {
            "source": "VENDOR_DIRECT",
            "status": "INCOMPLETE",
            "createdAt": datetime.utcnow(),
            "updatedAt": datetime.utcnow(),
            "respondentId": respondent_id,
            "vendorId": vendor_id,
            "countryCode": country_code,
            "projectNumber": project_number,
            "clientIp": client_ip,
            "ipSource": ip_source,
            "userAgent": user_agent,
            "params": {
                "api": api,
                "pid": project_number,
                "vid": vendor_id_raw,
                "cc": country_code,
                "rid": respondent_id,
            },
        }

        async_url_collection = get_async_url_parameters_collection()
        result = await async_url_collection.insert_one(traffic_record)
        sfwid = str(result.inserted_id)
        print(f"[ok] /takesurvey: Traffic record created — SFWID={sfwid}")

        # --- Step 4: Resolve client variable from finance customer record ---
        client_variable = await _resolve_project_client_variable_async(project_doc)
        print(f"   Client variable: '{client_variable or '(auto-detect)'}'")

        # --- Step 5: Build entry link — replace respondent placeholder with SFWID ---
        entry_link = _replace_live_link_respondent(base_live_link, sfwid, client_variable)
        survey_id = project_doc.get("surveyNo") or project_number

        print(f"   Live link (original) : {base_live_link}")
        print(f"   Entry link (SFWID in): {entry_link}")

        # --- Step 6: Update traffic record with allocation info ---
        await async_url_collection.update_one(
            {"_id": result.inserted_id},
            {
                "$set": {
                    "assignedSurveyId": str(survey_id),
                    "redirectUrl": entry_link,
                    "surveySource": "PROJECT",
                    "projectId": str(project_doc.get("_id", "")),
                    "client_variable": client_variable,
                    "updatedAt": datetime.utcnow(),
                }
            },
        )

        print(f"[ok] /takesurvey: Redirecting SFWID={sfwid} â†’ {entry_link[:80]}...")
        return RedirectResponse(url=entry_link)

    except Exception as e:
        print(f"âŒ /takesurvey error: {e}")
        import traceback
        traceback.print_exc()
        return RedirectResponse(url=f"{FRONTEND_URL}/survey-error?error=internal")


@router.get("/vendor-response")
async def vendor_response_callback(
    request: Request,
    status: str = Query(..., description="Survey outcome: complete, terminate, quota_full"),
    sfwid: str = Query(None, description="SFWID — our traffic record ID (set as client variable)"),
    rid: str = Query(None, description="Respondent ID (optional fallback)"),
):
    """
    Vendor Traffic Return Redirect Handler

    Called by client when respondent finishes/exits the survey.
    Looks up the traffic record by SFWID, updates status, and redirects
    to the vendor's completeRD or terminateRD URL with the original RID appended.

    URL format (client tredirects):
        Complete : /vendor-response?status=complete&sfwid=<SFWID>
        Terminate: /vendor-response?status=terminate&sfwid=<SFWID>
        Quota    : /vendor-response?status=quota_full&sfwid=<SFWID>
    """
    try:
        print(f"ðŸ“¥ /vendor-response hit: status={status}, sfwid={sfwid}")

        # --- Map status ---
        status_mapping = {
            "complete": "COMPLETE",
            "terminate": "TERMINATED",
            "quota_full": "OVERQUOTA",
            "quotafull": "OVERQUOTA",
        }
        new_status = status_mapping.get((status or "").lower(), "TERMINATED")
        is_complete = new_status == "COMPLETE"

        if not sfwid:
            print("âŒ /vendor-response: No sfwid provided")
            return RedirectResponse(url=f"{FRONTEND_URL}/survey-error?error=missing_sfwid")

        # --- Look up traffic record ---
        async_url_collection = get_async_url_parameters_collection()
        traffic_record = None

        # Primary: by ObjectId
        try:
            traffic_record = await async_url_collection.find_one({"_id": ObjectId(sfwid)})
            if traffic_record:
                print(f"[ok] /vendor-response: Found traffic record by ObjectId: {sfwid}")
        except Exception:
            pass

        # Fallback: string _id
        if not traffic_record:
            traffic_record = await async_url_collection.find_one({"_id": sfwid})

        if not traffic_record:
            print(f"[warn] /vendor-response: Traffic record not found for sfwid={sfwid}")
            return RedirectResponse(url=f"{FRONTEND_URL}/survey-error?error=not_found")

        vendor_id = traffic_record.get("vendorId")
        respondent_id = traffic_record.get("respondentId", rid or "")
        print(f"   vendorId={vendor_id}, respondentId={respondent_id}, new_status={new_status}")

        # --- Update traffic record ---
        update_fields = {
            "status": new_status,
            "vendorCallbackUrl": str(request.url),
            "updatedAt": datetime.utcnow(),
        }
        if is_complete:
            update_fields["completedAt"] = datetime.utcnow()

        await async_url_collection.update_one(
            {"_id": traffic_record["_id"]},
            {"$set": update_fields},
        )

        # --- Resolve vendor and build redirect URL ---
        fallback_url = f"{FRONTEND_URL}/thankyou" if is_complete else f"{FRONTEND_URL}/survey-error"

        if vendor_id:
            vendor_doc = await _resolve_vendor_async(vendor_id)
            redirect_fields = ["completeRD"] if is_complete else ["terminateRD"]
            redirect_url = _build_vendor_redirect_url(
                vendor_doc, redirect_fields, fallback_url, respondent_id
            )
        else:
            redirect_url = fallback_url
            if respondent_id:
                sep = "&" if "?" in redirect_url else "?"
                redirect_url = f"{redirect_url}{sep}rid={respondent_id}"

        def sanitize_panel_id(raw_value: Any) -> str:
            placeholder_tokens = {
                "{PANEL}", "[PANEL]", "[%PANEL%]", "%PANEL%", "[PANEL%]", "{PANELIST}", "[PANELIST]"
            }
            value = str(raw_value or "").strip()
            if not value or value.upper() in placeholder_tokens:
                return ""
            return value[:50]

        panel_id = sanitize_panel_id(
            traffic_record.get("panelId")
            or (traffic_record.get("params") or {}).get("panel")
            or ""
        )
        if panel_id:
            sep = "&" if "?" in redirect_url else "?"
            redirect_url = f"{redirect_url}{sep}panel={panel_id}"

        print(f"[ok] /vendor-response: {new_status} â†’ {redirect_url}")
        return RedirectResponse(url=redirect_url)

    except Exception as e:
        print(f"âŒ /vendor-response error: {e}")
        import traceback
        traceback.print_exc()
        return RedirectResponse(url=f"{FRONTEND_URL}/survey-error?error=internal")


