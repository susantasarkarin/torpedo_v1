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

# Configuration for traffic flow redirects - always from environment file
FRONTEND_URL = os.getenv("FRONTEND_URL", "https://torpedo.cogentixresearch.com")

ZOHO_COMPLETE_URL = f"{FRONTEND_URL}/thankyou"
ZOHO_TERMINATE_URL = f"{FRONTEND_URL}/nosurvey"
ZOHO_QUOTA_URL = f"{FRONTEND_URL}/nosurvey"

# This will be injected from main.py
url_parameters_collection: Optional[Collection] = None
traffic_service: Optional[Any] = None
vendors_collection: Optional[Collection] = None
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


def _panel_no_survey_url(terminate_url: str) -> str:
    """The Panel's terminate return, pointed at its no-survey return instead
    (/api/surveys/redirect/nosurvey): nothing was attempted, so no screen-out."""
    return terminate_url.replace("/api/surveys/redirect/terminate", "/api/surveys/redirect/nosurvey", 1)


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
    "timebucks",    # TimeBucks app
    ";wv)",         # Android WebView pattern
    "micromessenger",  # WeChat
    "snapchat",     # Snapchat
    "tiktok",       # TikTok
]


def is_webview_user_agent(user_agent: str) -> tuple:
    """
    TASK 5: Detect if user agent indicates WebView traffic.
    
    
    Returns:
        tuple: (is_webview: bool, detected_signature: str or None)
    """
    if not user_agent:
        return False, None
    
    ua_lower = user_agent.lower()
    
    for signature in WEBVIEW_SIGNATURES:
        if signature.lower() in ua_lower:
            print(f"ðŸš« WEBVIEW DETECTED: User agent contains '{signature}' - in-app browser")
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



# =============================================================================
# PROJECT-BASED (ADHOC) SURVEY CALLBACKS — api=false flow
# These endpoints are called by external survey tools (e.g. Zoho) when a
# respondent completes, terminates, or hits quota-full on an adhoc project.
# Look up traffic record â†’ vendor â†’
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

        # A complete we do not accept (too fast, or after a terminate): ends as a
        # security terminate at the vendor; the client's own answer is kept in clientStatus.
        fraud_stop = ""
        if is_complete and traffic_record.get("surveySource") == "PROJECT":
            try:
                fraud_project = None
                if traffic_record.get("projectId"):
                    fraud_project = await get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS).find_one(
                        {"_id": ObjectId(traffic_record["projectId"])}, {"loi": 1})
                fraud_stop = sfw_quality.completion_fraud(traffic_record, fraud_project)
            except Exception as f_err:
                print(f"[warn] completion check skipped for {rid}: {f_err}")
        if fraud_stop:
            print(f"[fraud] complete refused for {rid}: {fraud_stop}")
            outcome, is_complete = "security", False
            new_status, rd_field = status_map[outcome]
            fallback_url = f"{FRONTEND_URL}/survey-error"

        # 2. Update traffic record status
        update_fields = {
            **({"clientStatus": "COMPLETE", "fraudStop": fraud_stop,
                "sfwFlags": sorted({*(traffic_record.get("sfwFlags") or []), fraud_stop})} if fraud_stop else {}),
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
                if new_status == "COMPLETE":
                    await survey_routing.close_attempt(async_url_collection.database,
                                                       traffic_record["routingSessionId"], rid, new_status, final=True)
                elif step_by_step:
                    # Panel member: back to the survey wall; the next click offers the next study that fits.
                    await survey_routing.close_attempt(async_url_collection.database,
                                                       traffic_record["routingSessionId"], rid, new_status, final=True)
                    print(f"[ok] Panel member {rid} {new_status} in our project -> back to the survey wall")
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
    What the landing page (/takesurvey) must ask: every question set on the entry
    project or on any other live project in the visitor's country, once each, up front
    (owner, 2026-12-21) -- so after a terminate no study is skipped for a missing answer.
    Paid Ads traffic also gets the PII + panel-consent form.
    """
    await _refresh_ad_sources()
    qp = dict(request.query_params)
    country = survey_routing.norm_country(request.headers.get("CF-IPCountry") or qp.get("cc") or "")
    projects: list = []
    pid = str(qp.get("pid") or "").strip()
    if pid:
        project = await _resolve_live_project_async(pid)
        if project and (project.get("liveLink") or project.get("clientLink")):
            project_cc = survey_routing.norm_country(project.get("countryCode"))
            if not (survey_routing.country_routing_enabled() and project_cc and country and project_cc != country):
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
    if pid or (survey_routing.routing_enabled() and str(qp.get("route", "")).lower() in {"1", "true", "yes"}):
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
        # Which of the page's own questions to show: dob, state, city, postal, gender.
        "ask": [] if known_profile else survey_routing.entry_steps(projects, bank, paid),
        # Targeting questions (state, city, PIN, children) only for what the
        # surveys screen on and a panel member's profile does not already hold.
        "questions": survey_routing.questions_for(projects, bank, known=known_targeting, country=country,
                                                  limit=100,  # never cut short: a missing answer screens out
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


@router.post("/api/routing/question-preview", dependencies=[Depends(verify_session)])
async def routing_question_preview(body: Dict[str, Any] = Body(...)):
    """What respondents will be asked with these (unsaved) qualifications -- the same
    functions as the landing config above, so the preview cannot differ from the page.
    `own`: the ids this project needs itself; the rest are for other live projects."""
    country = survey_routing.norm_country(body.get("countryCode"))
    project = {"countryCode": country, "qualification": body.get("qualification")}
    projects_col = get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS)
    bank = await survey_routing.load_bank(projects_col.database)
    await panel_questions.load()
    survey_no = str(body.get("surveyNo") or "")
    projects = [project] + [p for p in await survey_routing.routable_projects(projects_col, country)
                            if str(p.get("surveyNo") or "") != survey_no]
    return {"ask": survey_routing.entry_steps(projects, bank),
            "questions": survey_routing.questions_for(projects, bank, limit=100, country=country),
            "own": survey_routing.entry_steps([project], bank)
            + [q["id"] for q in survey_routing.questions_for([project], bank, limit=100, country=country)]}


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
    - Same IP the user will have when clicking through to the survey
    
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
        # Detect unsubstituted sample-exchange variable placeholders (e.g. old entry
        # links that still use {RID} instead of [%RID%]). Fall back to fedResponseID,
        # which those exchanges substitute with a real UUID.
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
            # recorded and no survey is touched).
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
            # Use client-provided IP (from browser)
            client_ip = client_provided_ip
            print(f"ðŸ“ Using browser-collected IP: {client_ip} (source: {client_ip_source})")
        else:
            # Fallback: Extract from server headers (may cause mismatch on mobile)
            client_ip, client_ip_source = extract_real_client_ip(request)
            print(f"ðŸ“ Using server-extracted IP: {client_ip} (source: {client_ip_source})")
            print(f"   [warn] Server IP may differ from browser IP on mobile networks")
        
        # Extract User-Agent from request headers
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

        # Respondent profile (date of birth, gender, postcode) for study targeting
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

        effective_country = geo_ip_country or country_code
        # If URL cc is missing/placeholder, use trusted geolocation country for routing.
        if not country_code and effective_country:
            country_code = effective_country

        profiling_data = {
            "birthday_day": birthday_day,
            "birthday_month": birthday_month,
            "birthday_year": birthday_year,
            "gender": gender,
            "zip_code": zip_code,
            "ip_region": ip_region,
            "ip_city": ip_city,
            "ip_postal": ip_postal,
        }
        # Targeting profile (state, city, PIN, children): a panel member's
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

        # Log IP extraction for debugging
        if not client_ip:
            print("[warn] WARNING: No valid IP could be extracted!")
        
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
        # SurveyFieldwork Panel members: our own projects only (CPX / Cint ended
        # 2026-12-19). Nothing fits -> back to the survey wall with "no surveys now".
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
                    try:  # one entry per person and per IP; a repeat goes on to another live study
                        repeat = await asyncio.wait_for(survey_routing.repeat_entry(
                            async_url_collection, projects_col, record, project_doc), timeout=3.0)
                        if repeat:
                            qual_ok, reasons = False, reasons + [repeat]
                    except Exception as rep_err:
                        print(f"[warn] repeat-entry check skipped for {traffic_id}: {rep_err}")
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
                        same_country_any_live=route_reason == "project_closed",
                        # Panel members: SFW Panel's own links only (default supplier, 2026-12-24)
                        vendor_only=survey_routing.panel_vendor_id() if route_reason == "panel_first" else None),
                        timeout=5.0)
                except Exception as r_err:
                    candidates = []
                    print(f"[warn] routing lookup failed for {traffic_id}: {r_err}")
                if candidates:
                    target = candidates[0]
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
                        update_fields["panelFirst"] = True
                        update_fields["surveyLoi"] = _as_loi(target.get("loi"))  # the Panel pays members by LOI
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
            elif route_reason or prescreen:
                await async_url_collection.update_one(
                    {"_id": ObjectId(traffic_id)},
                    {"$set": {"status": "NOT_ROUTED", "notRoutedReason": ("panel_no_survey" if route_reason == "panel_first"
                                                                          else route_reason or "prescreen_fail"),
                              "updatedAt": datetime.utcnow().isoformat()}},
                )

            if not allocation_success:
                print(f"PROJECT allocation failed: {allocation_error}")

        elif traffic_id and not ad_fields.get("paidAds"):
            # api=true vendor traffic used to go to CPX / Cint; those exchanges ended
            # 2026-12-19, so it now gets the vendor's terminate redirect.
            allocation_error = "No survey available"
            await async_url_collection.update_one(
                {"_id": ObjectId(traffic_id)},
                {"$set": {"status": "NOT_ROUTED", "notRoutedReason": "no_exchange",
                          "updatedAt": datetime.utcnow().isoformat()}})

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
                    if panel_member and not sfw_blocked:
                        # Panel member with nothing to take: the Panel shows "no surveys
                        # right now" and records no screen-out.
                        terminate_url = _panel_no_survey_url(terminate_url)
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
    302 to the survey entry link stored on a traffic record (the takesurvey page
    calls this after /api/store allocated a study). The path keeps its old CPX
    name because live landing pages and saved links use it; CPX itself ended
    2026-12-19.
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
            print(f"âŒ Survey redirect: Traffic record not found: {id}")
            raise HTTPException(status_code=404, detail=f"Traffic record not found: {id}")
        
        # Get the entry link from the record
        entry_link = (record.get("redirectUrl") or record.get("entry_link") or "").strip()
        
        if not entry_link:
            print(f"âŒ Survey redirect: No entry link in traffic record {id}")
            raise HTTPException(status_code=400, detail="No survey entry link available")
        
        # Validate redirect URL for safety.
        parsed_entry_link = urlparse(entry_link)

        # Entry links are stored in three shapes and only one of them parses cleanly.
        # Supply the missing scheme and re-parse; validation still runs on the result,
        # so this never skips a check.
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

        if not entry_host:
            print(f"âŒ Survey redirect: Invalid entry link host for traffic record {id}: {entry_link[:80]}...")
            raise HTTPException(
                status_code=400,
                detail="Survey entry link has no host (stored value is relative or malformed)",
            )

        is_local_dev = entry_host in {"localhost", "127.0.0.1", "::1"}
        if is_local_dev:
            if parsed_entry_link.scheme not in ("http", "https"):
                print(f"âŒ Survey redirect: Invalid localhost scheme: {parsed_entry_link.scheme}")
                raise HTTPException(
                    status_code=400,
                    detail=f"Survey entry link uses unsupported scheme '{parsed_entry_link.scheme}'",
                )
        else:
            is_valid, error_msg = validate_redirect_url(entry_link, require_https=False)
            if not is_valid:
                print(
                    f"Survey redirect: rejected entry link for traffic record {id}: "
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

        # Perform HTTP 302 redirect
        print(f"[ok] Survey redirect: Redirecting SFWID {id} to survey")
        return RedirectResponse(url=entry_link, status_code=302)
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"âŒ Error in /cpx/redirect: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Survey redirect error: {str(e)}")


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
        "survey_url": "https://survey.example.com/start",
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
                "survey_source": record.get("surveySource", ""),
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
        ("Return URL", "projectCallbackUrl"),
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
        # All traffic (api=true and project-based api=false&pid)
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


