import os
import traceback
import re
import logging
from pathlib import Path as _FilePath
from fastapi import FastAPI, HTTPException, Body, Path, Query, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import Response, RedirectResponse
from dotenv import load_dotenv
from typing import List, Dict, Any, Optional
from urllib.parse import urlparse
from bson import ObjectId
from datetime import datetime, timedelta
from fastapi import Path
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from fastapi import Request, Depends, APIRouter
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

# Configure logging
logger = logging.getLogger(__name__)

# Set up basic logging configuration if not already configured
if not logging.getLogger().hasHandlers():
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )

# httpx logs every request URL at INFO -- query string included, so API keys
# passed as parameters (Google CSE's key=...) were written to the backend log
# in plain text (found 2026-10-15). Errors still come through our own logging.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

# Auth utilities for password hashing
from auth import hash_password, verify_password, needs_rehash, migrate_user_password

# URL validation utility
from utils import validate_redirect_url

# Session store for Redis-backed sessions
from session_store import get_session_store, SessionStore, SESSION_TTL_SECONDS as REDIS_SESSION_TTL
from routers import traffic as traffic_router
from routers import cpx_api as cpx_api_router
from routers import cpx_app as cpx_router
from routers import finance as finance_router
from routers import settings as settings_router
from routers import gmail as gmail_router
from routers import gmail_app_router as gmail_api_router
from routers import rfq as rfq_router
from routers import operations as operations_router
from routers import health as health_router
from routers import users as users_router
from routers import roles as roles_router
from routers import approvals as approvals_router
from routers import auth_handler as auth_handler_router
from app.services.cpx_service import CPXService
from routers import survey_allocation as survey_allocation_router
from routers import panel as panel_router
from routers import cint as cint_router
from app.integrations.cint_integration import CintIntegration
from leads import router as leads_router
from routers import mail_operations as mail_operations_router
from routers import prompt_management as prompt_management_router
from routers import automation as automation_router

# Ensure stdout/stderr use UTF-8 on Windows consoles to avoid UnicodeEncodeError
import sys

# CORS setup using centralized config
from config import CORS_ORIGINS

# Register CORS middleware later when app is created (see bottom of file)
try:
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
except Exception:
    # If reconfigure not available or fails, continue without raising
    pass
# ----------------------------
# Load environment variables
# ----------------------------
load_dotenv(_FilePath(__file__).resolve().parent / ".env", override=False)

# ----------------------------
# Config
# ----------------------------
#changes 4
API_BASE = os.getenv("API_BASE", "http://139.59.32.72:8000")
# CINT webhook callback URL (must be publicly accessible for CINT servers)
CINT_WEBHOOK_CALLBACK_URL = os.getenv("CINT_WEBHOOK_CALLBACK_URL", "http://139.59.32.72:8000/api/cint/webhooks/opportunities") 

# MONGO_URI can be set via .env or configured via Settings UI (profile > settings)
# Default to localhost if not provided
MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017/")

# CORS origins come from config.py (imported above), which parses the env var
# AND refuses "*" outright. This block used to re-read the same variable with a
# "*" default and shadow the imported name, so the guard in config.py protected
# nothing and an unset CORS_ORIGINS silently opened the API to every origin
# with allow_credentials=True. Deleted (TOR-31) — config.py is the only reader.

# ----------------------------
# MongoDB connection (pooled singleton — shared across all modules)
# ----------------------------
from database import get_client, get_database

client = get_client()
db = get_database("email_automation")

# Traffic flow database (from app.py)
try:
    traffic_db = client["traffic_flow_db"]
    url_parameters_collection = traffic_db["url_parameters"]
    # Test connection
    client.admin.command('ping')
    print("✅ MongoDB connected successfully (including traffic_flow_db)!")
except Exception as e:
    url_parameters_collection = None
    print(f"⚠️ MongoDB traffic_flow_db connection issue: {e}")
    print("   Traffic flow endpoints will have limited functionality")

contacts_collection = db["contacts"]
lists_collection = db["lists"]
templates_collection = db["templates"]
reports_collection = db["reports"]
projects_collection = db["projects"]
vendors_collection = db["vendors"]  # Vendors collection for CPX callback handling

# CPX and settings collections
try:
    settings_db = client["torpedo_settings"]
    app_settings_collection = settings_db["app_settings"]
    print("✅ Settings collection initialized")
except Exception as e:
    app_settings_collection = None
    print(f"⚠️ Settings collection initialization issue: {e}")

try:
    cpx_db = client["cpx_research"]
    cpx_surveys_collection = cpx_db["cpx_surveys"]
    cpx_filters_collection = cpx_db["cpx_filters"]
    print("✅ CPX collections initialized")
except Exception as e:
    cpx_surveys_collection = None
    cpx_filters_collection = None
    print(f"⚠️ CPX collections initialization issue: {e}")

# Auth endpoints are handled by the `routers/auth_handler.py` APIRouter.
# The router is mounted both at `/` and `/api` for backward compatibility
# with legacy tests and the frontend client.
# ----------------------------
# Session infrastructure lives in ONE place (TOR-19). main.py used to define
# its own serializer, its own 500-entry cache and its own verify_session
# alongside session_state's copies; login wrote to one and verification read
# the other, so the cache never hit and logout could not purge what
# verification consulted. Import, don't duplicate.
from session_state import serializer, sessions, SESSION_TTL_SECONDS, get_session_store_instance, verify_session, issue_token, revoke_session, bump_epoch
from config import SESSION_SECRET as SECRET_KEY



# ----------------------------
# FastAPI app
# ----------------------------
APP_VERSION = "1.0.0"
APP_NAME = "Campaign Platform API"

app = FastAPI(
    title=APP_NAME,
    version=APP_VERSION,
    description="Campaign Platform Backend API - Leads, Traffic, Finance, CPX Integration"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# GZip compression for responses > 500 bytes (speeds up large JSON payloads)
app.add_middleware(GZipMiddleware, minimum_size=500)

# ----------------------------
# Global Exception Handler - Ensures all errors return JSON
# ----------------------------
from starlette.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request, exc):
    """Convert all HTTP exceptions to JSON responses"""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": exc.detail,
            "status_code": exc.status_code,
            "path": str(request.url.path)
        }
    )

@app.exception_handler(Exception)
async def general_exception_handler(request, exc):
    """Convert all unhandled exceptions to JSON responses"""
    print(f"❌ Unhandled exception: {type(exc).__name__}: {str(exc)}")
    traceback.print_exc()
    return JSONResponse(
        status_code=500,
        content={
            "error": f"Internal server error: {type(exc).__name__}",
            "status_code": 500,
            "path": str(request.url.path),
            "detail": str(exc)[:200]  # Limit error message length
        }
    )

# ----------------------------
# Performance Timing Middleware
# ----------------------------
import time as perf_time
from starlette.middleware.base import BaseHTTPMiddleware

class TimingMiddleware(BaseHTTPMiddleware):
    """Track request timing and add X-Response-Time header"""
    
    async def dispatch(self, request, call_next):
        start_time = perf_time.perf_counter()
        response = await call_next(request)
        process_time = (perf_time.perf_counter() - start_time) * 1000
        response.headers["X-Response-Time"] = f"{process_time:.2f}ms"
        
        # Log slow requests (>1 second)
        if process_time > 1000:
            print(f"⚠️ SLOW REQUEST: {request.method} {request.url.path} - {process_time:.0f}ms")
        
        return response

app.add_middleware(TimingMiddleware)

# Login required for data-changing requests (auth_guard.py, 2026-10-19): an
# outside scanner enrolled 817 leads through an unauthenticated endpoint.
from auth_guard import AuthGuard
app.add_middleware(AuthGuard)


# Cloudflare's cache-everything rule on this host stores any response that has
# no Cache-Control for 4 hours and serves it to everyone (2026-12-01: admin
# /api/rfq and /sales/accounts answers fetched once without a login kept being
# served after the login fix; /cpx/redirect 404s and the Panel's vendor lookup
# were cached too). API answers are per-request data: no-store unless a route
# sets its own Cache-Control. Static files are served by nginx, not here.
class NoStoreByDefault(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        if "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store, private"
        return response

app.add_middleware(NoStoreByDefault)


# ----------------------------
# Root Health Check
# ----------------------------
@app.get("/", tags=["health"])
async def root():
    """Root endpoint - API info and health check"""
    return {
        "name": APP_NAME,
        "version": APP_VERSION,
        "status": "running",
        "timestamp": datetime.utcnow().isoformat()
    }


@app.get("/health", tags=["health"])
async def health_check():
    """Health check endpoint for load balancers and monitoring"""
    return {
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat(),
        "version": APP_VERSION
    }


@app.get("/system/health", tags=["health"])
async def system_health():
    """
    Comprehensive system health check for lead ingestion pipeline.
    
    Returns status for all critical components:
    - Gmail mailboxes configured
    - Lead ingestion activity (last 24h)
    - AI classification status
    - Database connectivity
    """
    now = datetime.utcnow()
    twenty_four_hours_ago = now - timedelta(hours=24)
    
    health = {
        "timestamp": now.isoformat(),
        "version": APP_VERSION,
        "status": "healthy",
        "checks": {},
        "warnings": [],
        "errors": []
    }
    
    # Check 1: Gmail Mailboxes Configured
    try:
        gmail_db = client['torpedo_gmail']
        mailboxes_collection = gmail_db['workspace_mailboxes']
        mailbox_count = mailboxes_collection.count_documents({})
        health["checks"]["gmail_mailboxes"] = {
            "count": mailbox_count,
            "status": "ok" if mailbox_count > 0 else "warning"
        }
        if mailbox_count == 0:
            health["warnings"].append("No Gmail mailboxes configured - Gmail lead source inactive")
    except Exception as e:
        health["checks"]["gmail_mailboxes"] = {"status": "error", "error": str(e)}
        health["errors"].append(f"Gmail mailbox check failed: {e}")
    
    # Check 2: Email Sync Activity (last 24h)
    try:
        email_metadata = gmail_db.get_collection('email_metadata')
        recent_emails = email_metadata.count_documents({
            "internal_date": {"$gte": twenty_four_hours_ago}
        })
        health["checks"]["email_sync_24h"] = {
            "count": recent_emails,
            "status": "ok" if recent_emails > 0 else "warning"
        }
        if recent_emails == 0:
            health["warnings"].append("No emails synced in last 24 hours")
    except Exception as e:
        health["checks"]["email_sync_24h"] = {"status": "error", "error": str(e)}

    # Initialize lead collections
    leads_raw_collection = gmail_db.get_collection('leads_raw')
    leads_enriched_collection = gmail_db.get_collection('leads_enriched')

    # Check 3: Lead Ingestion Activity (last 24h)
    try:
        leads_today = leads_raw_collection.count_documents({
            "created_at": {"$gte": twenty_four_hours_ago}
        })
        total_leads = leads_raw_collection.count_documents({})
        health["checks"]["lead_ingestion_24h"] = {
            "new_leads": leads_today,
            "total_leads": total_leads,
            "status": "ok" if leads_today > 0 else "warning"
        }
        if leads_today == 0:
            health["warnings"].append("No new leads ingested in last 24 hours")
    except Exception as e:
        health["checks"]["lead_ingestion_24h"] = {"status": "error", "error": str(e)}
        health["errors"].append(f"Lead ingestion check failed: {e}")
    
    # Check 4: AI Classification Status
    try:
        pending_classification = leads_raw_collection.count_documents({
            "classification_status": "pending"
        })
        classified = leads_raw_collection.count_documents({
            "classification_status": {"$in": ["completed", "classified"]}
        })
        health["checks"]["ai_classification"] = {
            "pending": pending_classification,
            "classified": classified,
            "status": "ok" if pending_classification < 100 else "warning"
        }
        if pending_classification > 100:
            health["warnings"].append(f"{pending_classification} leads awaiting classification")
    except Exception as e:
        health["checks"]["ai_classification"] = {"status": "error", "error": str(e)}
    
    # Check 5: Lead Sources Distribution
    try:
        pipeline = [
            {"$group": {"_id": "$source", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}}
        ]
        source_dist = list(leads_raw_collection.aggregate(pipeline))
        health["checks"]["lead_sources"] = {
            "distribution": {s["_id"] or "unknown": s["count"] for s in source_dist},
            "status": "ok"
        }
    except Exception as e:
        health["checks"]["lead_sources"] = {"status": "error", "error": str(e)}
    
    # Check 6: Enrichment Status
    try:
        enriched_count = leads_enriched_collection.count_documents({})
        health["checks"]["enrichment"] = {
            "enriched_leads": enriched_count,
            "status": "ok"
        }
    except Exception as e:
        health["checks"]["enrichment"] = {"status": "error", "error": str(e)}
    
    # Check 7: Unique Email Index
    try:
        indexes = leads_raw_collection.index_information()
        has_email_index = any('email' in idx.get('key', [{}])[0] for idx in indexes.values())
        health["checks"]["email_unique_index"] = {
            "exists": has_email_index,
            "status": "ok" if has_email_index else "warning"
        }
        if not has_email_index:
            health["warnings"].append("Email unique index not found - deduplication may be slow")
    except Exception as e:
        health["checks"]["email_unique_index"] = {"status": "error", "error": str(e)}
    
    # Check 8: Gmail → Lead Pipeline Health (CRITICAL)
    try:
        # Get inbound emails in last 24h
        inbound_emails_24h = email_metadata.count_documents({
            "direction": "inbound",
            "internal_date": {"$gte": twenty_four_hours_ago}
        })
        # Get leads from gmail source in last 24h
        gmail_leads_24h = leads_raw_collection.count_documents({
            "source": "gmail",
            "created_at": {"$gte": twenty_four_hours_ago}
        })
        
        pipeline_status = "ok"
        if inbound_emails_24h > 0 and gmail_leads_24h == 0:
            pipeline_status = "critical"
            health["errors"].append(f"CRITICAL: {inbound_emails_24h} inbound emails but 0 leads created - pipeline broken")
        elif inbound_emails_24h > 10 and gmail_leads_24h < (inbound_emails_24h * 0.1):
            pipeline_status = "warning"
            health["warnings"].append(f"Low conversion: {inbound_emails_24h} emails → {gmail_leads_24h} leads")
        
        health["checks"]["gmail_to_lead_pipeline"] = {
            "inbound_emails_24h": inbound_emails_24h,
            "gmail_leads_24h": gmail_leads_24h,
            "conversion_rate": round(gmail_leads_24h / max(inbound_emails_24h, 1) * 100, 1),
            "status": pipeline_status
        }
    except Exception as e:
        health["checks"]["gmail_to_lead_pipeline"] = {"status": "error", "error": str(e)}
    
    # Check 9: Dedup Collision Count (from ingestion logs)
    try:
        ingestion_log = db.get_collection('ingestion_log')
        dedup_collisions_24h = ingestion_log.count_documents({
            "action": {"$in": ["skipped", "updated"]},
            "timestamp": {"$gte": twenty_four_hours_ago}
        })
        health["checks"]["dedup_collisions_24h"] = {
            "count": dedup_collisions_24h,
            "status": "ok"
        }
    except Exception as e:
        health["checks"]["dedup_collisions_24h"] = {"count": 0, "status": "unavailable"}
    
    # Overall status determination (RED conditions)
    if health["errors"]:
        health["status"] = "unhealthy"  # RED
    elif len(health["warnings"]) > 2:
        health["status"] = "degraded"   # YELLOW
    
    return health


# ----------------------------
# Include Routers
# ----------------------------
# Traffic flow router (separate database)
if url_parameters_collection is not None:
    traffic_router.set_url_parameters_collection(url_parameters_collection)
    
    # Initialize Traffic Service if CPX surveys are also available
    if cpx_surveys_collection is not None:
        try:
            from app.services.traffic_service import TrafficService
            traffic_service_instance = TrafficService(
                traffic_collection=url_parameters_collection,
                surveys_collection=cpx_surveys_collection
            )
            traffic_router.set_traffic_service(traffic_service_instance)
            print("✅ Traffic service initialized")
        except Exception as e:
            print(f"⚠️ Traffic service initialization issue: {e}")
    
    # Inject Survey Allocation Service into traffic router
    try:
        from app.services.survey_allocation_service import get_survey_allocation_service
        survey_allocation_service_instance = get_survey_allocation_service()
        traffic_router.set_survey_allocation_service(survey_allocation_service_instance)
        print("✅ Survey allocation service injected into traffic router")
    except Exception as e:
        print(f"⚠️ Survey allocation service injection issue: {e}")

# ============================================
# CPX Callback/Postback Collections (MUST be before router inclusion)
# ============================================
# Inject vendors collection into traffic router for CPX callback handling
try:
    traffic_router.set_vendors_collection(vendors_collection)
    print("✅ Vendors collection injected into traffic router")
except Exception as e:
    print(f"⚠️ Vendors collection injection issue: {e}")

# Initialize CPX callback logs collection and inject into traffic router
try:
    cpx_callback_logs_collection = traffic_db["cpx_callback_logs"]
    traffic_router.set_cpx_callback_logs_collection(cpx_callback_logs_collection)
    print("✅ CPX callback logs collection initialized")
except Exception as e:
    print(f"⚠️ CPX callback logs collection issue: {e}")

# Initialize CPX S2S postback logs collection for redirect verification
try:
    cpx_postback_logs_for_traffic = traffic_db["cpx_postback_logs"]
    traffic_router.set_cpx_postback_logs_collection(cpx_postback_logs_for_traffic)
    print("✅ CPX postback logs injected into traffic router for S2S verification")
except Exception as e:
    print(f"⚠️ CPX postback logs injection issue: {e}")

app.include_router(traffic_router.router)
app.include_router(traffic_router.router, prefix="/api")

# Auth router (login/logout/profile) must be mounted before any auth-protected routes
try:
    app.include_router(auth_handler_router.router)
    app.include_router(auth_handler_router.router, prefix="/api")
    print("✅ Auth router included at / and /api")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Auth router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

try:
    app.include_router(finance_router.router)
    print("✅ Finance router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Finance router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

def get_cpx_config() -> Dict[str, Any]:
    """Load CPX configuration from app settings with env fallbacks."""
    stored = {}
    try:
        if app_settings_collection is not None:
            stored = app_settings_collection.find_one({"_id": "app_config"}) or {}
    except Exception as e:
        print(f"⚠️ Could not load CPX settings from database: {e}")
        stored = {}

    return {
        "cpx_app_id": stored.get("cpx_app_id", os.getenv("CPX_APP_ID", "")),
        "cpx_ext_user_id": stored.get("cpx_ext_user_id", os.getenv("CPX_EXT_USER_ID", "")),
        "cpx_secure_hash_key": stored.get("cpx_secure_hash_key", os.getenv("CPX_SECURE_HASH_KEY", "")),
        "cpx_api_timeout": stored.get("cpx_api_timeout", int(os.getenv("CPX_API_TIMEOUT", "30"))),
        "cpx_fetch_limit": stored.get("cpx_fetch_limit", int(os.getenv("CPX_FETCH_LIMIT", "1000"))),
    }


def get_survey_filter_settings() -> Dict[str, Any]:
    """
    Get survey filter settings from settings database.
    Used for CPX filtering, cleanup, and refresh scheduling.
    """
    defaults = {
        "max_loi": 30,  # Increased from 20 to show more surveys
        "min_cpi": 0.3,  # Lowered from 1.0 to show more surveys
        "min_incidence": 10,  # Lowered from 60 to show more surveys
        "deletion_period_days": 7,
        "auto_refresh_enabled": True,
        "refresh_interval_seconds": 60,  # 1 minute
    }

    if app_settings_collection is not None:
        try:
            stored = app_settings_collection.find_one({"_id": "survey_filters"})
            if stored:
                return {
                    "max_loi": stored.get("max_loi", defaults["max_loi"]),
                    "min_cpi": stored.get("min_cpi", defaults["min_cpi"]),
                    "min_incidence": stored.get("min_incidence", defaults["min_incidence"]),
                    "deletion_period_days": stored.get("deletion_period_days", defaults["deletion_period_days"]),
                    "auto_refresh_enabled": stored.get("auto_refresh_enabled", defaults["auto_refresh_enabled"]),
                    "refresh_interval_seconds": stored.get("refresh_interval_seconds", defaults["refresh_interval_seconds"]),
                }
        except Exception as e:
            print(f"⚠️ Could not read survey filter settings: {e}")

    return defaults


# CPX Research router
if cpx_surveys_collection is not None and cpx_filters_collection is not None:
    # Get CPX config from settings database (with env vars as fallback)
    cpx_config = get_cpx_config()
    
    # Initialize CPX service with database collections
    cpx_service = CPXService(
        app_id=cpx_config["cpx_app_id"],
        ext_user_id=cpx_config["cpx_ext_user_id"],
        secure_hash_key=cpx_config["cpx_secure_hash_key"],
        api_timeout=cpx_config["cpx_api_timeout"],
        fetch_limit=cpx_config.get("cpx_fetch_limit", 1000),
        surveys_collection=cpx_surveys_collection,
        filters_collection=cpx_filters_collection,
        settings_collection=app_settings_collection,  # Pass settings collection for filter settings
        survey_allocation_service=survey_allocation_service_instance,  # Inject survey allocation service for metrics
    )
    cpx_router.set_cpx_service(cpx_service)
    traffic_router.set_cpx_service(cpx_service)  # Inject CPX service into traffic router for survey allocation
    app.include_router(cpx_router.router)
    print("✅ CPX Research router initialized")
    print("✅ CPX service injected into traffic router")
else:
    print("⚠️ CPX Research router not initialized due to database connection issue")

# Cint Integration Setup
try:
    from database_setup_cint import setup_cint_database
    # Initialize Cint database collections
    setup_cint_database(mongo_uri=MONGO_URI)
    print("✅ Cint database collections initialized")
    
    # Initialize CintIntegration with environment variables or defaults
    cint_integration = CintIntegration.load_from_env()
    cint_integration.initialize()
    
    # Wire up services to router for dependency injection
    cint_router.set_cint_service(cint_integration.cint_service)
    cint_router.set_cint_allocation_ext(cint_integration.allocation_extension)
    traffic_router.set_cint_service(cint_integration.cint_service)  # Inject CINT service into traffic router for survey allocation
    
    # Register Cint router
    app.include_router(cint_router.router, prefix="/api/cint", tags=["Cint Research"])
    print("✅ Cint Research router initialized")
    print(f"✅ Cint integration active (Supplier Code: {cint_integration.supplier_code})")
except Exception as e:
    print(f"⚠️ Cint Research setup failed: {e}")
    import traceback
    traceback.print_exc()


# ============================================
#CPX API Router (trans_id based flow - no message_id)
# ============================================
try:
    # Initialize survey_transactions collection for the new CPX API flow
    survey_transactions_collection = traffic_db["survey_transactions"]
    cpx_postback_logs_collection = traffic_db["cpx_postback_logs"]
    
    # ============================================
    # CPX ENTRY GUARD COLLECTION (TASK 3 - Single-Use ext_user_id)
    # ============================================
    # This collection prevents ext_user_id reuse which causes CPX to reject traffic
    # with errors like: already_clicked, already_do_internal, api_standart_screen_out
    cpx_entry_guards_collection = traffic_db["cpx_entry_guards"]
    
    # Create indexes for CPX entry guards
    try:
        # Unique index on ext_user_id to prevent reuse
        cpx_entry_guards_collection.create_index("ext_user_id", unique=True, background=True)
        cpx_entry_guards_collection.create_index("status", background=True)
        cpx_entry_guards_collection.create_index("created_at", background=True)
        # TTL index to auto-expire old entries after 7 days
        cpx_entry_guards_collection.create_index("created_at", expireAfterSeconds=604800, background=True)
        print("✅ CPX entry guards collection initialized with unique ext_user_id index")
    except Exception as idx_err:
        print(f"⚠️ CPX entry guards index may already exist: {idx_err}")
    
    # Inject into traffic router
    traffic_router.set_cpx_entry_guards_collection(cpx_entry_guards_collection)
    
    # Create unique index on trans_id to prevent duplicate transactions
    # This is CRITICAL for idempotency and fraud prevention
    try:
        survey_transactions_collection.create_index("trans_id", unique=True, background=True)
        print("✅ Unique index on trans_id created/verified")
    except Exception as idx_err:
        print(f"⚠️ trans_id index may already exist or error: {idx_err}")
    
    # Create index on subid for faster lookups by SFWID
    try:
        survey_transactions_collection.create_index("subid", background=True)
        survey_transactions_collection.create_index("status", background=True)
        survey_transactions_collection.create_index("created_at", background=True)
        print("✅ Additional indexes on survey_transactions created/verified")
    except Exception as idx_err:
        print(f"⚠️ Additional indexes warning: {idx_err}")
    
    # Inject collections into cpx_api_router
    cpx_api_router.set_survey_transactions_collection(survey_transactions_collection)
    cpx_api_router.set_cpx_postback_logs_collection(cpx_postback_logs_collection)
    cpx_api_router.set_url_parameters_collection(url_parameters_collection)  # Traffic records
    cpx_api_router.set_vendors_collection(vendors_collection)  # Vendors for postback forwarding
    
    # Include the CPX API router (trans_id based flow)
    app.include_router(cpx_api_router.router)
    print("✅ CPX API router initialized (trans_id flow)")
    print("✅ Survey transactions collection initialized")
    print("✅ CPX vendor postback forwarding enabled")
except Exception as e:
    print(f"⚠️ CPX API router not initialized: {e}")
    import traceback
    traceback.print_exc()

# Settings router
try:
    app.include_router(settings_router.router)
    print("✅ Settings router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Settings router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Health router for system monitoring
try:
    app.include_router(health_router.router)
    print("✅ Health router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Health router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Health router v2 — overview, deliverability, alerts
try:
    from routers.health_router_v2 import router as health_router_v2
    app.include_router(health_router_v2)
    print("✅ Health router v2 included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Health router v2. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Performance monitoring router
try:
    from routers import performance as performance_router
    app.include_router(performance_router.router)
    print("✅ Performance router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Performance router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Gmail router for Gmail API integration (legacy - IMAP based)
try:
    app.include_router(gmail_router.router)
    print("✅ Gmail router included (legacy)")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Gmail router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# New Gmail API router (OAuth + metadata-only storage + AI classification)
try:
    app.include_router(gmail_api_router.router)
    print("✅ Gmail API router included (new)")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Gmail API router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Gmail Workspace router (Service Account with Domain-Wide Delegation)
try:
    from routers import gmail_workspace as gmail_workspace_router
    app.include_router(gmail_workspace_router.router)
    print("✅ Gmail Workspace router included (Service Account)")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Gmail Workspace router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Survey Allocation & Quality Control Engine router
try:
    app.include_router(survey_allocation_router.router)
    print("✅ Survey Allocation router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Survey Allocation router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Survey Pool Management router (sync/activate surveys from CPX/CINT)
try:
    from routers import survey_pool as survey_pool_router
    app.include_router(survey_pool_router.router, prefix="/api")
    print("✅ Survey Pool router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Survey Pool router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Leads AI Classification router
try:
    app.include_router(leads_router.router)
    print("✅ Leads AI Classification router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Leads router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Classified Gmail router (Email classification and move to leads)
try:
    from routers import classified_gmail as classified_gmail_router
    
    app.include_router(classified_gmail_router.router)
    print("✅ Classified Gmail router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Classified Gmail router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Email Patterns Discovery router
try:
    from routers import email_patterns as email_patterns_router
    
    app.include_router(email_patterns_router.router)
    print("✅ Email Patterns router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Email Patterns router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Company Cache router
try:
    from routers import company_cache as company_cache_router
    
    app.include_router(company_cache_router.router)
    print("✅ Company Cache router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Company Cache router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Lead Generation Agents router
try:
    from leads.agent_router import router as agent_router
    app.include_router(agent_router)
    print("✅ Lead Generation Agents router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Lead Agents router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Multi-Agent System router (Phase 3-6 agents + Orchestrator)
try:
    from leads.multi_agent_router import router as multi_agent_router
    
    app.include_router(multi_agent_router)
    print("✅ Multi-Agent System router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Multi-Agent System router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Automation System router (Autonomous lead routing, email optimization, schedule optimization)
try:
    app.include_router(automation_router.router)
    print("✅ Automation System router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Automation System router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Panel (Survey Panel User Portal) router
try:
    app.include_router(panel_router.router)
    # Also mounted under /api, matching panel_join (PANEL_INVITE_JOIN_URL is
    # /api/panel/invite/join). The bare /panel/* paths collide with the SPA's
    # own /panel/* client routes, which is harmless for the XHR calls the app
    # makes but not for GET /panel/verify-email — that link is opened directly
    # from an email client, and on the bare path the SPA would answer with
    # index.html instead of the backend confirming the address.
    app.include_router(panel_router.router, prefix="/api")
    print("✅ Panel (Survey Panel) router included (/panel and /api/panel)")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Panel router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Clay-Level Features router (List building, enrichment, workbooks)
try:
    from leads.clay_routes import router as clay_routes
    
    app.include_router(clay_routes)
    print("✅ Clay-Level Features router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Clay router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# "Needs your attention" for the main dashboard
from routers import attention as attention_router
app.include_router(attention_router.router, prefix="/api")
from routers import ai_queue as ai_queue_router
app.include_router(ai_queue_router.router)

# RFQ (Request for Quote) router
try:
    app.include_router(rfq_router.router, prefix="/api")
    print("✅ RFQ router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: RFQ router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Mail Operations router (Mail segregation, summaries, contact extraction)
try:
    app.include_router(mail_operations_router.router, prefix="/api")
    print("✅ Mail Operations router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Mail Operations router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Prompt Management router (AI agent prompt management)
try:
    app.include_router(prompt_management_router.router, prefix="/api")
    print("✅ Prompt Management router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Prompt Management router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Email Campaigns router (Bulk email sending with templates and signatures)
try:
    from routers import email_campaigns as email_campaigns_router
    app.include_router(email_campaigns_router.router)
    print("✅ Email Campaigns router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Email Campaigns router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Campaign Automation router is mounted once, further down (see "automated outreach with tracking")

# Deliverability Monitoring router (Agent 11)
try:
    from routers import deliverability as deliverability_router
    app.include_router(deliverability_router.router)
    print("✅ Deliverability router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Deliverability router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Operations router (Operations-Finance integration)
try:
    app.include_router(operations_router.router)
    print("✅ Operations router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Operations router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Mystery Shopping router
try:
    from routers import mystery_shopping as mystery_shopping_router
    app.include_router(mystery_shopping_router.router)
    print("✅ Mystery Shopping router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Mystery Shopping router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Sales Dashboard router
try:
    from routers import sales_dashboard as sales_dashboard_router
    app.include_router(sales_dashboard_router.router)
    print("✅ Sales Dashboard router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Sales Dashboard router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Sales Accounts router
try:
    from routers import sales_accounts as sales_accounts_router
    app.include_router(sales_accounts_router.router)
    print("✅ Sales Accounts router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Sales Accounts router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Unified Vendors router
try:
    from routers import unified_vendors as unified_vendors_router
    app.include_router(unified_vendors_router.router)
    print("✅ Unified Vendors router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Unified Vendors router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Vendor Leads router (for vendor qualification workflow)
try:
    from routers import vendor_leads as vendor_leads_router
    app.include_router(vendor_leads_router.router)
    print("✅ Vendor Leads router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Vendor Leads router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Email Sync router
try:
    from email_sync.router import router as email_sync_router
    app.include_router(email_sync_router, prefix="/api/v1")
    print("✅ Email Sync router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Email Sync router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Unified Inbox router (aggregated email view)
try:
    from routers import unified_inbox as unified_inbox_router
    app.include_router(unified_inbox_router.router, prefix="/api")
    print("✅ Unified Inbox router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Unified Inbox router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Campaigns router (cold outreach sequences)
try:
    from routers import campaigns as campaigns_router
    app.include_router(campaigns_router.router)
    print("✅ Campaigns router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Campaigns router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Campaign Automation router (automated outreach with tracking)
try:
    from routers import campaign_automation as campaign_automation_router
    app.include_router(campaign_automation_router.router)
    print("✅ Campaign Automation router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Campaign Automation router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Sales Outreach router (Business Unit configs, AI settings)
try:
    from routers import sales_outreach as sales_outreach_router
    app.include_router(sales_outreach_router.router)
    print("✅ Sales Outreach router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Sales Outreach router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Cold Outreach router (campaigns, lead enrollment, send processor)
try:
    from routers import cold_outreach_router as cold_outreach_router_module
    app.include_router(cold_outreach_router_module.router)
    print("✅ Cold Outreach router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Cold Outreach router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# LinkedIn Automation router (connection requests and messaging)
try:
    from routers import linkedin as linkedin_router
    app.include_router(linkedin_router.router)
    print("✅ LinkedIn Automation router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: LinkedIn Automation router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Email Classification router (AI batch classification)
try:
    from routers import classification as classification_router
    app.include_router(classification_router.router)
    print("✅ Email Classification router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Email Classification router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Gemini router removed - using OpenAI for all AI tasks

# Audit Trail router
try:
    from routers import audit as audit_router
    app.include_router(audit_router.router)
    print("✅ Audit Trail router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Audit Trail router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# P1.6: AI Review Queue router
try:
    from routers import review_queue as review_queue_router
    app.include_router(review_queue_router.router)
    print("✅ AI Review Queue router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: AI Review Queue router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# CRM plan 3.1: shared platform (config, unified Review Queue, failed AI jobs)
try:
    from routers import platform_api as platform_api_router
    app.include_router(platform_api_router.router)
    print("✅ Platform router included")
    from routers import lead_export as lead_export_router
    app.include_router(lead_export_router.router)
    print("✅ Lead export router included")
    from routers import service_delivery as service_delivery_router
    app.include_router(service_delivery_router.router)
    print("✅ Service Delivery router included")
    from routers import web_tracking as web_tracking_router
    app.include_router(web_tracking_router.router)
    print("✅ Web tracking router included")
    from routers import kpi_dashboard as kpi_dashboard_router
    app.include_router(kpi_dashboard_router.router)
    print("✅ KPI dashboard router included")
except Exception as e:
    raise RuntimeError(
        f"Router mount failed: Platform router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# --- RBAC Routers ---
try:
    app.include_router(users_router.router)
    print("✅ Users router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Users router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

try:
    app.include_router(roles_router.router)
    print("✅ Roles router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Roles router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

try:
    app.include_router(approvals_router.router)
    print("✅ Approvals router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Approvals router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# --- CRM Spine Router (canonical /api/crm/* layer) ---
try:
    from routers import crm as crm_router
    app.include_router(crm_router.router)
    print("✅ CRM Spine router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: CRM Spine router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# --- AI Engine Router (decision engine, action queue, approvals) ---
try:
    from routers import ai as ai_router
    app.include_router(ai_router.router)
    print("✅ AI Engine router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: AI Engine router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# --- MCP Action Router ---
try:
    from routers import mcp as mcp_router
    app.include_router(mcp_router.router)
    print("✅ MCP Action Router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: MCP Action Router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# --- Projects Router ---
try:
    from routers import projects as projects_router
    app.include_router(projects_router.router)
    print("✅ Projects router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Projects router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# --- Ops: Project -> Survey -> Supplier layer ---
from routers import ops_surveys as ops_surveys_router
app.include_router(ops_surveys_router.router)
from routers import ops_research as ops_research_router
app.include_router(ops_research_router.router)
from routers import ops_dashboard as ops_dashboard_router  # Operations dashboard (2026-11-18)
app.include_router(ops_dashboard_router.router)
from routers import ad_traffic as ad_traffic_router  # Ad Traffic module: sources, vendor, entry links (2026-12-05)
app.include_router(ad_traffic_router.router)
# --- Knowledge Base: past research work + email threads via kb-search (2026-12-04) ---
from routers import knowledge_base as knowledge_base_router
app.include_router(knowledge_base_router.router)

# --- Marketing: websites, blog posts, media library ---
from routers import marketing_site as marketing_site_router
app.include_router(marketing_site_router.router)
from routers import marketing_integrations as marketing_integrations_router
app.include_router(marketing_integrations_router.router)
from routers import marketing_content as marketing_content_router
app.include_router(marketing_content_router.router)
from routers import marketing_inbox as marketing_inbox_router
app.include_router(marketing_inbox_router.router)
from routers import marketing_webhooks as marketing_webhooks_router
app.include_router(marketing_webhooks_router.router)
from routers import marketing_decisions as marketing_decisions_router
app.include_router(marketing_decisions_router.router)
from routers import marketing_seo as marketing_seo_router
app.include_router(marketing_seo_router.router)
from routers import marketing_growth as marketing_growth_router
app.include_router(marketing_growth_router.router)
from routers import marketing_newsletter as marketing_newsletter_router
app.include_router(marketing_newsletter_router.router)
app.include_router(marketing_newsletter_router.public_router)
print("✅ Marketing websites/media router included")

# --- Support/Tickets Router ---
try:
    from routers import support as support_router
    app.include_router(support_router.router)
    print("✅ Support router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Support router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# Panel Admin router (admin controls for survey panel module)
try:
    from routers import panel_admin as panel_admin_router
    # nginx only proxies the /api form; the bare mount was unreachable externally
    app.include_router(panel_admin_router.router, prefix="/api")
    print("✅ Panel Admin router included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Panel Admin router. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

try:
    from routers import panel_invitations as panel_invitations_router
    from routers import panel_ses_webhook as panel_ses_webhook_router
    from routers import panel_join as panel_join_router
    app.include_router(panel_invitations_router.router, prefix="/api")
    app.include_router(panel_ses_webhook_router.router)
    # invite links are always generated with the /api prefix (panel_email_service.PANEL_INVITE_JOIN_URL)
    app.include_router(panel_join_router.router, prefix="/api")
    print("✅ Panel mailing routers included")
except Exception as e:
    # FAIL THE BOOT (TOR-05). A router that cannot mount used to print a
    # warning and let the process come up "healthy" — /docs still returned
    # 200, the deploy health poll passed, and an entire module was simply
    # missing until a user hit a 404. systemd Restart=always plus the
    # previous release still serving is a strictly better outcome.
    raise RuntimeError(
        f"Router mount failed: Panel mailing routers. Refusing to start a partially "
        f"loaded application. Original error: {e}"
    ) from e

# ----------------------------
# APScheduler for CPX refresh job
# ----------------------------
# APScheduler's defaults (10 threads, misfire_grace_time=1s) dropped any run
# that started >1s late: with ~60 jobs sharing the pool, Skrapp re-find was
# skipped 18 hours in a row after the 2026-11-30 restart and Mail Segregation
# 164 times in 2 days ("was missed by 0:00:01"). A late run now still runs
# (up to 15 min late); coalesce folds a backlog into one run.
from apscheduler.executors.pool import ThreadPoolExecutor as _APThreadPool
scheduler = BackgroundScheduler(
    executors={"default": _APThreadPool(20)},
    job_defaults={"misfire_grace_time": 900, "coalesce": True},
)
try:
    from platform_core.job_runs import attach as _attach_job_runs
    _attach_job_runs(scheduler)
except Exception as _e:
    print(f"⚠️ job run log not attached: {_e}")
cpx_refresh_job: Optional[Any] = None

def refresh_cpx_inventory():
    """
    ⛔ DISABLED - CPX CANNOT BE REFRESHED IN BACKGROUND JOBS
    
    CPX Research binds survey hrefs to:
      - ext_user_id (stable vendor ID)
      - IP address (real client IP)  
      - User-Agent (real browser UA)
    
    Background jobs cannot provide real client IP/UA, so any surveys
    fetched here would produce UNUSABLE hrefs that fail on click.
    
    The ONLY valid way to get CPX surveys is via HTTP request:
      cpx_service.fetch_and_allocate_for_respondent(
          vendor_user_id=rid,
          internal_tracking_id=sfwid,
          user_ip=real_client_ip,
          user_agent=real_browser_ua
      )
    
    This job now only performs cleanup of old survey metadata.
    """
    if cpx_service is None:
        print("⚠️ CPX service not initialized, skipping cleanup")
        return
    
    try:
        print(f"🔄 [CPX] Starting scheduled cleanup at {datetime.utcnow().isoformat()}")
        
        # Get filter settings from database
        filter_settings = get_survey_filter_settings()
        deletion_days = filter_settings.get("deletion_period_days", 7)
        
        # Cleanup surveys older than configured days (metadata only)
        cpx_service.cleanup_old_surveys(days=deletion_days)
        
        # ⛔ DO NOT fetch new surveys - CPX requires real client IP/UA
        # surveys = cpx_service.fetch_cpx_surveys()  # DISABLED
        
        print(f"✅ [CPX] Cleanup complete. Note: Survey fetch disabled - use HTTP context.")
    except Exception as e:
        print(f"❌ [CPX] Cleanup failed: {str(e)}")
        traceback.print_exc()


def background_gmail_sync():
    """
    Background job to sync emails for all registered mailboxes.
    Runs every 5 minutes to pull new emails without human intervention.
    Also auto-classifies new emails using OpenAI and extracts leads.
    """
    try:
        print(f"🔄 [Gmail] Starting background sync at {datetime.utcnow().isoformat()}")
        
        # Try Gmail Workspace Service first (Service Account with Domain-Wide Delegation)
        try:
            from app.services.gmail_workspace_service import GmailWorkspaceService
            
            ws_service = GmailWorkspaceService(mongo_uri=MONGO_URI)
            ws_service.load_service_account()
            
            mailboxes = ws_service.list_mailboxes()
            total_synced = 0
            
            for mb in mailboxes:
                try:
                    # Use incremental sync (not full_sync) for background job
                    result = ws_service.sync_mailbox(mb["id"], max_results=1000, full_sync=False)
                    new_count = result.get("new_emails", 0)
                    total_synced += new_count
                    if new_count > 0:
                        print(f"   📧 {mb['email']}: +{new_count} new emails")
                except Exception as e:
                    print(f"   ⚠️ {mb['email']}: sync error - {e}")
            
            print(f"✅ [Gmail] Background sync complete: {total_synced} new emails across {len(mailboxes)} mailboxes")
            
            # Auto-classification using Gemini (via ai_governance module)
            if total_synced > 0:
                try:
                    from leads.email_classifier import classify_all_pending_emails
                    print(f"🤖 [AI] Starting AI auto-classification of {min(total_synced, 100)} emails...")
                    # Use 'background' source for higher rate limits
                    classify_result = classify_all_pending_emails(batch_size=20, max_batches=5, source="background")
                    success_count = classify_result.get('total_success', 0)
                    print(f"✅ [AI] Classified {success_count} emails using AI")
                except ImportError as ie:
                    print(f"⚠️ Could not import classifier: {ie}")
                except Exception as e:
                    print(f"⚠️ Auto-classification failed: {e}")
            #         print(f"⚠️ [AI] Email classifier not available: {ie}")
            #     except Exception as classify_err:
            #         print(f"⚠️ [AI] Classification error: {classify_err}")
                    
        except ImportError:
            print("⚠️ [Gmail] Gmail Workspace Service not available")
        except Exception as e:
            print(f"⚠️ [Gmail] Workspace sync error: {e}")
        
    except Exception as e:
        print(f"❌ [Gmail] Background sync failed: {str(e)}")
        traceback.print_exc()


def cint_health_check():
    """
    Background job to check Cint subscription health and auto-resubscribe if needed.
    Also runs click-based cleanup for unclicked surveys.
    Runs every 30 minutes to ensure webhook is active.
    """
    import asyncio
    
    async def _check_and_resubscribe():
        try:
            print(f"🔄 [Cint] Health check at {datetime.utcnow().isoformat()}")
            
            if not cint_integration or not cint_integration.cint_service:
                print("⚠️ [Cint] Integration not initialized")
                return
            
            # Run click-based cleanup for unclicked surveys (older than 3 days with 0 clicks)
            try:
                deleted_count = cint_integration.cint_service.cleanup_unclicked_surveys(days=3)
                if deleted_count > 0:
                    print(f"🗑️ [Cint] Cleaned up {deleted_count} unclicked surveys")
            except Exception as cleanup_error:
                print(f"⚠️ [Cint] Cleanup error: {cleanup_error}")
            
            # Check current subscription status
            status_result = await cint_integration.cint_service.get_opportunities_subscription()
            
            if status_result.get("success"):
                print("✅ [Cint] Webhook subscription is active")
            else:
                # Subscription not found or expired, re-subscribe
                print("⚠️ [Cint] Subscription inactive, attempting to resubscribe...")
                
                from app.models.cint import OpportunitiesSubscriptionConfig
                
                config = OpportunitiesSubscriptionConfig(
                    callback_url=CINT_WEBHOOK_CALLBACK_URL,
                    include_quotas=True,
                    payload_max_size_mb=10,
                    payload_max_survey_count=1000,
                    send_interval_seconds=30,
                    opportunities_filters=[],
                )
                
                result = await cint_integration.cint_service.create_opportunities_subscription(config)
                
                if result.get("success"):
                    print(f"✅ [Cint] Resubscribed successfully: {CINT_WEBHOOK_CALLBACK_URL}")
                else:
                    print(f"❌ [Cint] Resubscribe failed: {result.get('error')}")
                    
        except Exception as e:
            print(f"❌ [Cint] Health check failed: {str(e)}")
            traceback.print_exc()
    
    # Run the async function
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(_check_and_resubscribe())
        else:
            loop.run_until_complete(_check_and_resubscribe())
    except RuntimeError:
        # No event loop, create one
        asyncio.run(_check_and_resubscribe())


def refresh_cint_inventory():
    """
    Background job to refresh CINT survey inventory from offerwall API.
    
    This is a FALLBACK mechanism in case webhooks are not working.
    Polls the legacy Fulcrum AllOfferwall API and syncs surveys to MongoDB.
    
    Runs every 5 minutes (configurable) to ensure fresh survey inventory.
    """
    import asyncio
    
    async def _fetch_and_sync():
        try:
            print(f"🔄 [Cint] Starting survey inventory refresh at {datetime.utcnow().isoformat()}")
            
            if not cint_integration or not cint_integration.cint_service:
                print("⚠️ [Cint] Integration not initialized, skipping refresh")
                return
            
            # Fetch and sync surveys from offerwall API
            result = await cint_integration.cint_service.sync_surveys_from_offerwall(apply_filters=False)
            
            if result.get("success"):
                fetched = result.get("stats", {}).get("fetched", 0)
                stored = result.get("stats", {}).get("stored", 0)
                print(f"✅ [Cint] Refresh complete: {fetched} fetched, {stored} stored/updated")
            else:
                print(f"⚠️ [Cint] Refresh returned no success: {result}")
                
        except Exception as e:
            print(f"❌ [Cint] Inventory refresh failed: {str(e)}")
            traceback.print_exc()
    
    # Run the async function
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(_fetch_and_sync())
        else:
            loop.run_until_complete(_fetch_and_sync())
    except RuntimeError:
        # No event loop, create one
        asyncio.run(_fetch_and_sync())


def background_survey_sync():
    """
    Background job to sync and activate surveys from CPX/CINT pools.
    
    This job evaluates surveys against filter criteria and marks eligible
    surveys as is_active_in_pool=True, making them available for traffic allocation.
    
    Runs every 10 minutes to ensure surveys are properly activated.
    """
    try:
        print(f"🔄 [Survey Pool] Starting sync at {datetime.utcnow().isoformat()}")
        
        from app.services.activation_service import get_activation_service
        
        service = get_activation_service()
        stats = service.sync_and_activate_surveys()
        
        cpx_activated = stats.get("cpx_activated", 0)
        cint_activated = stats.get("cint_activated", 0)
        total_activated = cpx_activated + cint_activated
        
        if total_activated > 0:
            print(f"✅ [Survey Pool] Sync complete: {total_activated} surveys activated (CPX: {cpx_activated}, CINT: {cint_activated})")
        else:
            print(f"ℹ️ [Survey Pool] Sync complete: No new surveys to activate")
            
    except Exception as e:
        print(f"❌ [Survey Pool] Sync failed: {str(e)}")
        traceback.print_exc()


def background_historic_email_sync():
    """
    Background job to download historic emails for all mailboxes.
    Uses rate-limited backfill with exponential backoff.
    
    Features:
    - Configurable rate limiting (default: 500 emails/minute)
    - Exponential backoff on rate limit errors (30s → 60s → 120s → 300s)
    - Resumable with cursor persistence for crash recovery
    - Skip AI classification for historic emails (configurable)
    - Auto-starts on service boot
    
    Configuration stored in MongoDB (torpedo_gmail.gmail_config):
    - enabled: bool (default True)
    - max_emails_per_minute: int (default 500)
    - batch_size: int (default 50)
    - batch_delay_seconds: float (default 6.0)
    - skip_classification: bool (default True)
    """
    import threading
    
    def _run_historic_sync():
        try:
            # Import the Gmail Workspace Service
            try:
                import sys
                import os
                parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if parent_dir not in sys.path:
                    sys.path.insert(0, parent_dir)
                
                from gmail_workspace_service_vm import GmailWorkspaceService
            except ImportError:
                try:
                    from app.services.gmail_workspace_service import GmailWorkspaceService
                except ImportError:
                    print("⚠️ [Backfill] Gmail Workspace Service not available")
                    return
            
            # Initialize service
            ws_service = GmailWorkspaceService(mongo_uri=MONGO_URI)
            ws_service.load_service_account()
            
            if not ws_service.is_configured():
                return  # Silent skip if not configured
            
            # Check if backfill is enabled (method may not exist in all versions)
            is_enabled_fn = getattr(ws_service, 'is_backfill_enabled', None)
            if is_enabled_fn and not is_enabled_fn():
                return  # Silent skip if paused
            
            # Run backfill cycle with rate limiting
            run_backfill_fn = getattr(ws_service, 'run_backfill_cycle', None)
            if not run_backfill_fn:
                return  # Method not available in this version
            result = run_backfill_fn()
            
            if result.get("skipped"):
                return  # Backfill paused, skip silently
            
            processed = result.get("processed", 0)
            total_fetched = result.get("total_fetched", 0)
            duration = result.get("duration_seconds", 0)
            
            if total_fetched > 0:
                print(f"📥 [Backfill] Cycle complete: +{total_fetched} emails from {processed} mailbox(es) in {duration:.1f}s")
            
            # Log individual results if there were errors
            for r in result.get("results", []):
                if r.get("error"):
                    print(f"   ⚠️ [Backfill] {r.get('email')}: {r.get('error')}")
            
        except Exception as e:
            print(f"❌ [Backfill] Historic email sync failed: {str(e)}")
            traceback.print_exc()
    
    # Run in a separate thread to not block the scheduler
    thread = threading.Thread(target=_run_historic_sync, daemon=True)
    thread.start()


@app.on_event("startup")
async def startup_event():
    """Initialize scheduler and start background jobs"""
    global cpx_refresh_job

    # Prove the app came up whole BEFORE anything else runs (TOR-05). Mount
    # failures now raise at import, but two mount sites stay deliberately
    # tolerant because they also do DB setup, and a router can mount while
    # registering no routes. This is the check that catches both — and the
    # only one that does, since the deploy health poll hits /docs, which
    # answers 200 on a half-loaded app.
    try:
        from startup_checks import assert_routes_mounted, audit_indexes_async
    except ImportError:
        from .startup_checks import assert_routes_mounted, audit_indexes_async
    assert_routes_mounted(app)

    # Index visibility (TOR-09). setup_indexes() is still NOT called inline:
    # on MongoDB 4.2+ background=True is ignored, so 130+ foreground builds
    # would lock collections for minutes on every boot. Instead this reports
    # missing indexes on a background thread; creation is opt-in via
    # AUTO_CREATE_INDEXES=true. Run `python indexes.py` in a maintenance
    # window to actually build them.
    audit_indexes_async()

    # Initialize Clay-Level Features
    try:
        from leads.clay_init import initialize_clay_features
        
        await initialize_clay_features()
    except Exception as e:
        print(f"⚠️ Clay initialization error: {e}")
        import traceback
        traceback.print_exc()
    
    # Auto-subscribe to Cint webhook on startup
    try:
        from app.models.cint import OpportunitiesSubscriptionConfig, OpportunitiesSubscriptionFilter
        
        # Check if Cint integration is available
        if cint_integration and cint_integration.cint_service:
            # Check current subscription status
            status_result = await cint_integration.cint_service.get_opportunities_subscription()
            
            if status_result.get("success"):
                print("✅ Cint webhook already subscribed")
            else:
                # Create subscription if not already subscribed (404 means no subscription exists)
                print("📡 Subscribing to Cint opportunities webhook...")
                
                # Use public callback URL (CINT servers must be able to reach this)
                callback_url = CINT_WEBHOOK_CALLBACK_URL
                
                # Configure subscription to receive opportunities from major English locales
                config = OpportunitiesSubscriptionConfig(
                    callback_url=callback_url,
                    include_quotas=True,
                    payload_max_size_mb=10,
                    payload_max_survey_count=1000,  # Min required: 1000
                    send_interval_seconds=30,  # Max allowed: 30 seconds
                    opportunities_filters=[],  # Uses default: eng_us, eng_gb, eng_ca, eng_au
                )
                
                result = await cint_integration.cint_service.create_opportunities_subscription(config)
                
                if result.get("success"):
                    print(f"✅ Cint webhook subscription created: {callback_url}")
                else:
                    print(f"⚠️ Cint webhook subscription failed: {result.get('error')}")
    except ImportError:
        print("⚠️ Cint models not available for auto-subscription")
    except Exception as e:
        print(f"⚠️ Cint webhook subscription error: {e}")
        import traceback
        traceback.print_exc()

    # Initialize Cint yield management (seed thresholds + bootstrap metrics stubs)
    try:
        if cint_integration and cint_integration.cint_service:
            from app.services.yield_init import initialize_yield_management

            yield_summary = await initialize_yield_management()
            print(
                f"✅ Yield management initialized "
                f"(thresholds_seeded={yield_summary['thresholds_seeded']})"
            )
    except Exception as e:
        print(f"⚠️ Yield management initialization error: {e}")
        import traceback
        traceback.print_exc()

    # Start Email Sync workers (runs in background even when user navigates away)
    try:
        from email_sync.router import get_orchestrator
        
        orchestrator = get_orchestrator()
        if orchestrator and not orchestrator._started:
            orchestrator.start()
            print("✅ Email Sync workers started (background sync enabled)")
    except Exception as e:
        print(f"⚠️ Could not start Email Sync workers: {e}")
    
    # Initialize background job scheduler for continuous lead generation
    # This handles automatic resumption of paused web search jobs, daily limit resets, etc.
    try:
        from background_job_scheduler import initialize_scheduler
        
        initialize_scheduler()
        print("✅ Background job scheduler initialized (auto-resume web search jobs every 5 min)")
    except Exception as e:
        print(f"⚠️ Could not initialize background job scheduler: {e}")
        import traceback
        traceback.print_exc()
    
    # Resume incomplete web search jobs (if auto-resume is enabled)
    try:
        from leads.router import (
            get_incomplete_jobs, run_web_search_job, update_job, JobStatus,
            get_global_search_control
        )
        import asyncio
        
        # Check if auto-resume is disabled or global search is paused
        search_control = get_global_search_control()
        auto_resume_disabled = search_control.get("auto_resume_disabled", False)
        global_paused = search_control.get("paused", False)
        circuit_open = search_control.get("circuit_breaker_open", False)
        
        incomplete_jobs = get_incomplete_jobs()
        
        if auto_resume_disabled:
            print(f"⏸️ Web search auto-resume is DISABLED. {len(incomplete_jobs)} jobs not resumed.")
            print("   Enable with: POST /leads/import/web-search/control/enable-auto-resume")
        elif global_paused:
            print(f"⏸️ Global web search is PAUSED. {len(incomplete_jobs)} jobs not resumed.")
            print(f"   Reason: {search_control.get('paused_reason', 'Unknown')}")
            print("   Resume with: POST /leads/import/web-search/control/resume")
        elif circuit_open:
            print(f"🔴 Circuit breaker OPEN (too many API errors). {len(incomplete_jobs)} jobs not resumed.")
            print("   Reset with: POST /leads/import/web-search/control/resume")
        elif incomplete_jobs:
            print(f"🔄 Found {len(incomplete_jobs)} incomplete web search jobs to resume...")
            for job in incomplete_jobs:
                job_id = job["job_id"]
                print(f"   Resuming job {job_id} (status: {job['status']}, imported: {job['total_imported']}/{job['target_count']})")
                # Schedule the job to run
                asyncio.create_task(run_web_search_job(job_id))
            print(f"✅ Resumed {len(incomplete_jobs)} web search jobs")
        else:
            print("ℹ️ No incomplete web search jobs to resume")
    except Exception as e:
        print(f"⚠️ Could not check/resume web search jobs: {e}")
    
    if cpx_service is not None:
        try:
            # Get refresh settings from database
            filter_settings = get_survey_filter_settings()
            auto_refresh = filter_settings.get("auto_refresh_enabled", True)
            refresh_interval = filter_settings.get("refresh_interval_seconds", 60)
            
            if auto_refresh:
                # Start scheduler for periodic refreshes
                scheduler.start()
                cpx_refresh_job = scheduler.add_job(
                    refresh_cpx_inventory,
                    IntervalTrigger(seconds=refresh_interval),
                    id="cpx_refresh",
                    name="CPX Survey Inventory Refresh",
                    replace_existing=True
                )
                print(f"✅ CPX refresh job scheduled (every {refresh_interval} seconds)")
                # Schedule initial fetch as background task (non-blocking)
                import asyncio
                asyncio.create_task(asyncio.to_thread(refresh_cpx_inventory))
                print("🚀 Initial CPX survey fetch scheduled (running in background)")
            else:
                print("⚠️ CPX auto-refresh is disabled in settings")
        except Exception as e:
            print(f"❌ Failed to schedule CPX refresh job: {str(e)}")
            traceback.print_exc()

    # Ensure the APScheduler is running even when CPX auto-refresh is disabled,
    # so that Gmail sync, Cint health check, outreach send processor, etc. can register.
    try:
        if not scheduler.running:
            scheduler.start()
            print("✅ APScheduler started (CPX auto-refresh disabled, starting for other jobs)")
    except Exception as e:
        print(f"⚠️ Could not start APScheduler: {e}")

    # ----------------------------
    # Background Gmail Sync Job (every 5 minutes)
    # ----------------------------
    try:
        # Only add if scheduler is running
        if scheduler.running:
            scheduler.add_job(
                background_gmail_sync,
                IntervalTrigger(seconds=300),  # Every 5 minutes
                id="gmail_sync",
                name="Gmail Background Sync",
                replace_existing=True
            )
            print("✅ Gmail background sync job scheduled (every 5 minutes)")
        else:
            print("⚠️ Scheduler not running, Gmail sync job not scheduled")
    except Exception as e:
        print(f"⚠️ Could not schedule Gmail sync job: {e}")
    
    # ----------------------------
    # Cint Health Check & Auto-Resubscribe (every 30 minutes)
    # ----------------------------
    try:
        if scheduler.running and cint_integration and cint_integration.cint_service:
            scheduler.add_job(
                cint_health_check,
                IntervalTrigger(seconds=1800),  # Every 30 minutes
                id="cint_health_check",
                name="Cint Health Check & Auto-Resubscribe",
                replace_existing=True
            )
            print("✅ Cint health check job scheduled (every 30 minutes)")
    except Exception as e:
        print(f"⚠️ Could not schedule Cint health check job: {e}")
    
    # ----------------------------
    # Cint Survey Inventory Refresh (every 5 minutes - fallback for webhooks)
    # ----------------------------
    try:
        if scheduler.running and cint_integration and cint_integration.cint_service:
            scheduler.add_job(
                refresh_cint_inventory,
                IntervalTrigger(seconds=300),  # Every 5 minutes
                id="cint_inventory_refresh",
                name="Cint Survey Inventory Refresh",
                replace_existing=True
            )
            print("✅ Cint inventory refresh job scheduled (every 5 minutes)")
            
            # Schedule initial fetch as background task (non-blocking)
            import asyncio
            asyncio.create_task(asyncio.to_thread(refresh_cint_inventory))
            print("🚀 Initial Cint survey fetch scheduled (running in background)")
    except Exception as e:
        print(f"⚠️ Could not schedule Cint inventory refresh job: {e}")
    
    # ----------------------------
    # Survey Pool Sync & Activation (every 10 minutes)
    # ----------------------------
    try:
        if scheduler.running:
            scheduler.add_job(
                background_survey_sync,
                IntervalTrigger(seconds=600),  # Every 10 minutes
                id="survey_pool_sync",
                name="Survey Pool Sync & Activation",
                replace_existing=True
            )
            print("✅ Survey pool sync job scheduled (every 10 minutes)")
            
            # Run initial sync on startup (non-blocking)
            import threading
            threading.Thread(target=background_survey_sync, daemon=True).start()
            print("🚀 Initial survey pool sync scheduled (running in background)")
    except Exception as e:
        print(f"⚠️ Could not schedule survey pool sync job: {e}")
    
    # ----------------------------
    # Historic Email Backfill (every 30 seconds, rate-limited)
    # ----------------------------
    try:
        if scheduler.running:
            scheduler.add_job(
                background_historic_email_sync,
                IntervalTrigger(seconds=30),  # Every 30 seconds for responsive backfill
                id="historic_email_sync",
                name="Historic Email Backfill (Rate-Limited)",
                replace_existing=True
            )
            print("✅ Historic email backfill job scheduled (every 30 seconds, rate-limited)")
    except Exception as e:
        print(f"⚠️ Could not schedule historic email sync job: {e}")

    # ----------------------------
    # Cold Outreach Send Processor (every 60 seconds)
    # ----------------------------
    try:
        if scheduler.running:
            def _outreach_send_job():
                try:
                    from routers.cold_outreach_router import process_due_outreach_sends
                    process_due_outreach_sends()
                except Exception as e:
                    print(f"[OutreachSend] Error: {e}")

            scheduler.add_job(
                _outreach_send_job,
                IntervalTrigger(seconds=60),
                id="outreach_send_processor",
                name="Cold Outreach Send Processor",
                max_instances=1,
                replace_existing=True
            )
            print("✅ Cold outreach send processor scheduled (every 60 seconds)")
    except Exception as e:
        print(f"⚠️ Could not schedule outreach send processor: {e}")

    # ----------------------------
    # Cold Outreach Enrollment Sync (every 5 minutes)
    # Split out of the 60s send processor: the basket scan can run for minutes
    # and was starving sends, which APScheduler then dropped as overlapping
    # executions. Separate job means a slow enrollment delays only itself.
    # ----------------------------
    try:
        if scheduler.running:
            def _outreach_enrollment_job():
                try:
                    from routers.cold_outreach_router import run_enrollment_sync
                    run_enrollment_sync("scheduled")
                except Exception as e:
                    print(f"[OutreachEnroll] Error: {e}")

            scheduler.add_job(
                _outreach_enrollment_job,
                IntervalTrigger(seconds=300),
                id="outreach_enrollment_sync",
                name="Cold Outreach Enrollment Sync",
                max_instances=1,
                replace_existing=True
            )
            print("✅ Cold outreach enrollment sync scheduled (every 5 minutes)")
    except Exception as e:
        print(f"⚠️ Could not schedule outreach enrollment sync: {e}")

    # ----------------------------
    # Cold Outreach Bounce & Reply Scanner (every 5 minutes)
    # Also runs a backfill of all historical replied leads on each cycle.
    # ----------------------------
    try:
        if scheduler.running:
            def _outreach_bounce_reply_job():
                try:
                    from routers.cold_outreach_router import process_outreach_bounces_and_replies, sync_outreach_replies_to_leads
                    process_outreach_bounces_and_replies()
                    # Backfill any replied leads not yet in the leads collection
                    sync_outreach_replies_to_leads()
                except Exception as e:
                    print(f"[OutreachScanner] Error: {e}")

            scheduler.add_job(
                _outreach_bounce_reply_job,
                IntervalTrigger(seconds=300),
                id="outreach_bounce_reply_scanner",
                name="Cold Outreach Bounce & Reply Scanner",
                replace_existing=True
            )
            print("✅ Cold outreach bounce & reply scanner scheduled (every 5 minutes)")

            # Run backfill immediately at startup so existing replied leads appear right away
            try:
                from routers.cold_outreach_router import sync_outreach_replies_to_leads as _sync_now
                result = _sync_now()
                print(f"✅ Startup reply backfill: {result.get('promoted', 0)} promoted, {result.get('skipped', 0)} already present")
            except Exception as _e:
                print(f"⚠️ Startup reply backfill failed: {_e}")
    except Exception as e:
        print(f"⚠️ Could not schedule outreach bounce & reply scanner: {e}")

    # ----------------------------
    # Reply triage (every 5 min) + positive-lead nurture (every 15 min)
    # Labels each outreach reply Positive / Negative / Needs Human on the Sales
    # > Leads page and advances nurture drafts for positive leads.
    # ----------------------------
    try:
        if scheduler.running:
            def _reply_triage_job():
                try:
                    from sales.reply_triage import run_reply_triage_batch
                    run_reply_triage_batch(limit=10)
                except Exception as e:
                    print(f"[ReplyTriage] Error: {e}")

            def _nurture_job():
                try:
                    from sales.nurture import run_nurture_due_batch
                    run_nurture_due_batch(limit=20)
                except Exception as e:
                    print(f"[Nurture] Error: {e}")

            scheduler.add_job(_reply_triage_job, IntervalTrigger(seconds=300),
                              id="reply_triage", name="Outreach Reply Triage",
                              max_instances=1, coalesce=True, replace_existing=True)
            scheduler.add_job(_nurture_job, IntervalTrigger(seconds=900),
                              id="lead_nurture", name="Positive Lead Nurture",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _qualification_autofill_job():
                try:
                    from services.qualification_autofill import run_job
                    run_job()
                except Exception as e:
                    print(f"[Qualifications] Auto-fill error: {e}")

            # Project qualifications from RFQ emails that arrive after the project is set up
            scheduler.add_job(_qualification_autofill_job, IntervalTrigger(seconds=1800),
                              id="qualification_autofill", name="Project qualifications from RFQ emails",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Reply triage (5 min) and lead nurture (15 min) scheduled")

            def _finance_automation_job():
                try:
                    from app.services.finance_automation import run_daily_finance_automation
                    run_daily_finance_automation()
                except Exception as e:
                    print(f"[FinanceAutomation] Error: {e}")

            from apscheduler.triggers.cron import CronTrigger
            scheduler.add_job(_finance_automation_job, CronTrigger(hour=3, minute=30),  # 09:00 IST
                              id="finance_automation", name="Overdue invoices, reminders, reconcile, CA pack",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Daily finance automation scheduled (03:30 UTC)")

            def _deliverability_check_job():
                try:
                    from messaging.deliverability_monitor import run_daily_checks
                    run_daily_checks()
                except Exception as e:
                    print(f"[Deliverability] Error: {e}")

            scheduler.add_job(_deliverability_check_job, CronTrigger(hour=3, minute=15),  # 08:45 IST, after the DNS check
                              id="deliverability_check", name="Bounce rate per mailbox, DNS auth, auto-pause",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Daily deliverability check scheduled (03:15 UTC)")

            def _mail_pipeline_job():
                try:
                    from mail_pipeline.runner import run_batch
                    run_batch()
                except Exception as e:
                    print(f"[MailPipeline] Error: {e}")

            scheduler.add_job(_mail_pipeline_job, IntervalTrigger(minutes=5),
                              id="mail_pipeline", name="Inbound mail: link, sender type, category, actions (shadow by default)",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Mail pipeline scheduled (every 5 min, mode from config mail_pipeline.mode)")

            def _rfq_flow_job():
                try:
                    from rfq.runner import run_batch
                    run_batch()
                except Exception as e:
                    print(f"[RFQFlow] Error: {e}")

            scheduler.add_job(_rfq_flow_job, IntervalTrigger(minutes=10),
                              id="rfq_flow", name="RFQ: extract, client defaults, missing info, price (shadow by default)",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ RFQ flow scheduled (every 10 min, mode from config rfq.mode)")

            def _ops_rfq_link_job():
                try:
                    from scripts.ops_match_rfqs import auto_link
                    out = auto_link()
                    if out["matched"]:
                        print(f"[OpsRfqLink] linked {out['matched']} project(s) to RFQs")
                except Exception as e:
                    print(f"[OpsRfqLink] Error: {e}")

            scheduler.add_job(_ops_rfq_link_job, IntervalTrigger(minutes=15),
                              id="ops_rfq_link", name="Ops: link unlinked projects to their sales RFQ",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Ops project RFQ linking scheduled (every 15 min)")

            def _ops_daily_job():
                try:
                    from ops.runner import run
                    run()
                except Exception as e:
                    print(f"[Ops] Error: {e}")

            scheduler.add_job(_ops_daily_job, CronTrigger(hour=12, minute=30),  # 18:00 IST
                              id="ops_daily", name="Ops: field updates, paused digest, reconciliation (shadow by default)",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Ops daily run scheduled (12:30 UTC / 18:00 IST, mode from config ops.mode)")

            def _vendor_bids_job():
                try:
                    from vendors.runner import run
                    run()
                except Exception as e:
                    print(f"[Vendors] Error: {e}")

            scheduler.add_job(_vendor_bids_job, IntervalTrigger(minutes=15),
                              id="vendor_bids", name="Vendor bids: follow-up, no_bid, parse replies (shadow by default)",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Vendor bid run scheduled (every 15 min, mode from config vendors.mode)")

            def _reengagement_nightly_job():
                try:
                    from reengage.runner import run
                    run()
                except Exception as e:
                    print(f"[Reengagement] Error: {e}")

            scheduler.add_job(_reengagement_nightly_job, CronTrigger(hour=20, minute=30),  # 02:00 IST
                              id="reengagement_nightly", name="Accounts: engagement status + dormant sequence (shadow by default)",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Re-engagement nightly scheduled (20:30 UTC / 02:00 IST)")

            def _service_delivery_job():
                try:
                    from service_delivery.runner import run
                    run()
                except Exception as e:
                    print(f"[ServiceDelivery] Error: {e}")

            scheduler.add_job(_service_delivery_job, CronTrigger(hour=3, minute=30),  # 09:00 IST
                              id="service_delivery_daily", name="Service Delivery: milestone + review reminders (shadow by default)",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Service Delivery reminders scheduled (03:30 UTC / 09:00 IST)")

            def _web_scoring_job():
                try:
                    from web_tracking.runner import run
                    run()
                except Exception as e:
                    print(f"[WebScoring] Error: {e}")

            scheduler.add_job(_web_scoring_job, IntervalTrigger(minutes=30),
                              id="web_scoring", name="Landing visits: scoring + follow-ups (shadow by default)",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _web_audience_job():
                try:
                    from web_tracking.runner import audience_sync
                    audience_sync()
                except Exception as e:
                    print(f"[WebAudience] Error: {e}")

            scheduler.add_job(_web_audience_job, CronTrigger(hour=1, minute=0),  # 06:30 IST
                              id="web_audience_sync", name="Retargeting audiences per BU (sizes; sync needs ad IDs)",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Web scoring (30 min) + audience sync (daily) scheduled")

            def _web_site_check_job():
                try:
                    from web_tracking.site_check import run
                    run()
                except Exception as e:
                    print(f"[WebSiteCheck] Error: {e}")

            scheduler.add_job(_web_site_check_job, CronTrigger(hour=2, minute=30),  # 08:00 IST
                              id="web_site_check", name="Company sites: tracker receiving data from each",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _marketing_attribution_job():
                try:
                    from database import get_database, get_db_manager
                    from marketing import schema, touchpoints
                    schema.ensure_indexes(get_db_manager().client, apply=True)
                    print(f"[MarketingAttribution] {touchpoints.run(get_database, apply=True)}")
                except Exception as e:
                    print(f"[MarketingAttribution] Error: {e}")

            def _seo_weekly_job():
                try:
                    from marketing import seo_audit
                    print(f"[SEOAudit] {seo_audit.run()}")
                    print(f"[PageSpeed] {seo_audit.pagespeed_run()}")
                    from database import get_database as _gdb
                    from marketing import seo_plan
                    for _s in __import__("platform_core.config_store", fromlist=["get"]).get("web").get("sites") or []:
                        seo_plan.fix_plan(_gdb, _s["domain"])
                except Exception as e:
                    print(f"[SEOAudit] Error: {e}")

            def _google_data_job():
                try:
                    from datetime import datetime as _dt
                    from marketing import google_data
                    print(f"[GoogleData] {google_data.run(inspect=_dt.utcnow().weekday() == 0)}")
                    from database import get_database as _gdb
                    from marketing import seo_plan
                    print(f"[SEOPlan] {seo_plan.track_positions(_gdb)} {seo_plan.content_gaps(_gdb)}")
                except Exception as e:
                    print(f"[GoogleData] Error: {e}")

            scheduler.add_job(_google_data_job, CronTrigger(hour=1, minute=30),  # 07:00 IST
                              id="marketing_google_import", name="Marketing: Search Console + GA4 daily import",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _growth_job():
                try:
                    from database import get_database as _gdb
                    from marketing import growth
                    print(f"[Growth] {growth.run_all(_gdb)}")
                except Exception as e:
                    print(f"[Growth] Error: {e}")

            # Weekly growth proposals per site (Mondays 09:30 IST, after the Search Console import)
            scheduler.add_job(_growth_job, CronTrigger(day_of_week="mon", hour=4, minute=0),
                              id="marketing_growth_weekly", name="Marketing: weekly growth proposals (AI)",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _growth_pickup_job():
                try:
                    from database import get_database as _gdb
                    from marketing import growth
                    print(f"[GrowthPickup] {growth.pickup_queued(_gdb)}")
                except Exception as e:
                    print(f"[GrowthPickup] Error: {e}")

            # Hourly: runs waiting on the Claude Code queue get their answer as soon as the worker writes it
            scheduler.add_job(_growth_pickup_job, CronTrigger(minute=50),
                              id="marketing_growth_pickup", name="Marketing: growth proposals from the Claude Code queue",
                              max_instances=1, coalesce=True, replace_existing=True)

            try:      # registers the Review Queue resume handler for marketing decisions
                import marketing.engine  # noqa: F401
            except Exception as e:
                print(f"[MarketingEngine] import failed: {e}")
            for _mod in ("google_ads", "meta", "linkedin", "whatsapp"):
                try:      # executors / publishers / reply senders -- used only in live + that action live + autonomy
                    __import__(f"marketing.{_mod}", fromlist=["register"]).register()
                except Exception as e:
                    print(f"[MarketingIntegrations] {_mod}: {e}")

            def _paid_import(full):
                def job():
                    try:
                        from marketing import google_ads as gads, linkedin as mli, meta as mmeta, quora as mquora
                        tag = "daily" if full else "hourly"
                        print(f"[PaidImport {tag}] google {gads.import_daily(days=3) if full else gads.import_daily(today_only=True)}")
                        print(f"[PaidImport {tag}] meta {mmeta.import_daily(days=3) if full else mmeta.import_daily(today_only=True)}")
                        if full:
                            print(f"[PaidImport daily] linkedin {mli.import_daily(days=3)}")
                            print(f"[PaidImport daily] quora {mquora.run()}")
                    except Exception as e:
                        print(f"[PaidImport] Error: {e}")
                return job

            scheduler.add_job(_paid_import(False), CronTrigger(minute=5), id="marketing_paid_hourly",
                              name="Marketing: ad spend + pacing (hourly)", max_instances=1, coalesce=True, replace_existing=True)
            scheduler.add_job(_paid_import(True), CronTrigger(hour=0, minute=30), id="marketing_paid_daily",  # 06:00 IST
                              name="Marketing: ad platforms full daily import + Quora CSV", max_instances=1, coalesce=True, replace_existing=True)

            def _chatgpt_ads_job():    # Panel journey chart: ChatGPT ad results from OpenAI's Ads API
                try:
                    from services import chatgpt_ads
                    r = chatgpt_ads.run()
                    if not r.get("skipped"):
                        print(f"[ChatGPTAds] {r}")
                except Exception as e:
                    print(f"[ChatGPTAds] Error: {type(e).__name__}")

            scheduler.add_job(_chatgpt_ads_job, CronTrigger(minute="10,40"), id="chatgpt_ads",
                              name="Panel: ChatGPT ad results", max_instances=1, coalesce=True, replace_existing=True)

            def _panel_ads_job():      # Panel journey chart: ad results via Supermetrics, once a day
                try:
                    from services import panel_ads_sync
                    r = panel_ads_sync.run()
                    if not r.get("skipped"):
                        print(f"[PanelAds] {r}")
                except Exception as e:
                    print(f"[PanelAds] Error: {e}")

            # Hourly check, one refresh per ~day: a new key or a failed run is picked up within the hour.
            scheduler.add_job(_panel_ads_job, CronTrigger(minute=20), id="panel_ads_daily",
                              name="Panel: daily ad results (Supermetrics)", max_instances=1, coalesce=True, replace_existing=True)

            def _audience_job():
                try:
                    from marketing import audiences as maud
                    r = maud.sync()
                    print(f"[Audiences] lists {r['lists'].get('SFW')} synced {len(r['synced'])} errors {r['errors'][:3]}")
                except Exception as e:
                    print(f"[Audiences] Error: {e}")

            scheduler.add_job(_audience_job, CronTrigger(hour=1, minute=15), id="marketing_audiences",  # 06:45 IST
                              name="Marketing: customer-list audiences (exclusions, lookalike seeds; shadow until live)",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _newsletter_tick_job():
                try:
                    from marketing import newsletter as mnl
                    r = mnl.tick()
                    if r["started"] or r["sent"] or r["failed"] or r["finished"] or r.get("blocked"):
                        print(f"[Newsletter] {r}")
                except Exception as e:
                    print(f"[Newsletter] Error: {e}")

            def _newsletter_harvest_job():
                try:
                    from marketing import newsletter as mnl
                    print(f"[NewsletterContacts] {mnl.harvest()}")
                except Exception as e:
                    print(f"[NewsletterContacts] Error: {e}")

            def _newsletter_bounce_job():
                try:
                    from marketing import newsletter as mnl
                    r = mnl.scan_bounces()
                    if r["matched"] or r["paused"]:
                        print(f"[NewsletterBounces] {r}")
                except Exception as e:
                    print(f"[NewsletterBounces] Error: {e}")

            scheduler.add_job(_newsletter_bounce_job, IntervalTrigger(minutes=10), id="marketing_newsletter_bounces",
                              name="Marketing: newsletter bounces -> recipient rows + suppression list", max_instances=1,
                              coalesce=True, replace_existing=True)
            scheduler.add_job(_newsletter_tick_job, IntervalTrigger(minutes=1), id="marketing_newsletter_tick",
                              name="Marketing: newsletter sends (paced per mailbox, daily cap)", max_instances=1,
                              coalesce=True, replace_existing=True)
            scheduler.add_job(_newsletter_harvest_job, CronTrigger(hour=20, minute=45), id="marketing_newsletter_contacts",  # 02:15 IST
                              name="Marketing: newsletter contacts from the attached mailboxes", max_instances=1,
                              coalesce=True, replace_existing=True)

            def _offline_conv_job():
                try:
                    from marketing import google_ads as gads, linkedin as mli, meta as mmeta
                    for name, mod in (("google", gads), ("meta", mmeta), ("linkedin", mli)):
                        print(f"[OfflineConversions] {name} {mod.upload_conversions()}")
                except Exception as e:
                    print(f"[OfflineConversions] Error: {e}")

            def _lead_forms_job():
                try:
                    from marketing import linkedin as mli, meta as mmeta
                    r1, r2 = mmeta.fetch_lead_ads(), mli.fetch_lead_forms()
                    if r1.get("fetched") or r2.get("fetched") or r1.get("errors") or r2.get("errors"):
                        print(f"[LeadForms] meta {r1} linkedin {r2}")
                except Exception as e:
                    print(f"[LeadForms] Error: {e}")

            scheduler.add_job(_lead_forms_job, IntervalTrigger(minutes=5), id="marketing_lead_forms",
                              name="Marketing: Meta Lead Ads + LinkedIn lead forms -> CRM + inbox", max_instances=1, coalesce=True,
                              replace_existing=True)

            def _wa_templates_job():
                try:
                    from marketing import whatsapp as mwa
                    print(f"[WhatsAppTemplates] seeded {mwa.seed_templates()} submit {mwa.submit_templates()} sync {mwa.sync_templates()}")
                except Exception as e:
                    print(f"[WhatsAppTemplates] Error: {e}")

            scheduler.add_job(_wa_templates_job, CronTrigger(hour=4, minute=0), id="marketing_wa_templates",  # 09:30 IST
                              name="Marketing: WhatsApp templates submit (owner-approved) + status sync", max_instances=1,
                              coalesce=True, replace_existing=True)

            scheduler.add_job(_offline_conv_job, IntervalTrigger(hours=6), id="marketing_offline_conversions",
                              name="Marketing: offline conversions to ad platforms (shadow until live)", max_instances=1,
                              coalesce=True, replace_existing=True)

            def _marketing_lane(lane):
                def job():
                    try:
                        from marketing import rules as mrules
                        print(f"[MarketingDecisions {lane}] {mrules.run(lane)}")
                    except Exception as e:
                        print(f"[MarketingDecisions {lane}] Error: {e}")
                return job

            scheduler.add_job(_marketing_lane("P1"), IntervalTrigger(hours=1), id="marketing_decisions_p1",
                              name="Marketing decisions P1 (anomalies, shadow)", max_instances=1, coalesce=True, replace_existing=True)
            scheduler.add_job(_marketing_lane("P2"), CronTrigger(minute=20), id="marketing_decisions_p2",
                              name="Marketing decisions P2 (pause, negatives, leads; shadow)", max_instances=1, coalesce=True,
                              replace_existing=True)
            scheduler.add_job(_marketing_lane("P3"), CronTrigger(hour=17, minute=0),  # 22:30 IST, inside the P3 night window
                              id="marketing_decisions_p3", name="Marketing decisions P3 (budget, bids, SEO, content, weekly; shadow)",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _marketing_outcomes_job():
                try:
                    from database import get_database
                    from marketing import engine as meng, rules as mrules
                    print(f"[MarketingOutcomes] rejections synced {meng.sync_rejections()}; "
                          f"{meng.measure_due(metric=mrules.outcome_metric(get_database))}")
                except Exception as e:
                    print(f"[MarketingOutcomes] Error: {e}")

            def _marketing_eval_job():
                try:
                    from marketing import evaluation
                    evaluation.seed()
                    print(f"[MarketingEval] {evaluation.run_eval()}")
                except Exception as e:
                    print(f"[MarketingEval] Error: {e}")

            scheduler.add_job(_marketing_eval_job, CronTrigger(day_of_week="tue", hour=17, minute=30),  # Tue 23:00 IST
                              id="marketing_eval", name="Marketing: decision-engine evaluation (42 cases)",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _content_publish_job():
                try:
                    from marketing import content as mcontent
                    r = mcontent.publish_due()
                    if r["published"] or r["would_publish"] or r["errors"]:
                        print(f"[ContentPublish] {r}")
                except Exception as e:
                    print(f"[ContentPublish] Error: {e}")

            def _inbox_sync_job():
                try:
                    from marketing import inbox as minbox
                    r = minbox.sync_review_status()
                    if r["replied"] or r["closed"]:
                        print(f"[InboxSync] {r}")
                except Exception as e:
                    print(f"[InboxSync] Error: {e}")

            scheduler.add_job(_inbox_sync_job, IntervalTrigger(minutes=15), id="marketing_inbox_sync",
                              name="Marketing: inbox replies from Review Queue verdicts (SLA)", max_instances=1, coalesce=True,
                              replace_existing=True)

            scheduler.add_job(_content_publish_job, IntervalTrigger(minutes=15), id="marketing_content_publish",
                              name="Marketing: publish approved + scheduled content (shadow until live)",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _content_draft_job():
                try:
                    from database import get_database
                    from marketing import content as mcontent
                    col = get_database("email_automation")["content_items"]
                    n = 0
                    for it in col.find({"status": "idea", "draft_error": {"$exists": False}}).limit(5):
                        upd = mcontent.draft(it, get_database)
                        if upd.get("body"):
                            cur = {**it, **upd, "claim_problems": mcontent.claims_for(get_database, {**it, **upd})}
                            cur.update(mcontent.transition(cur, "draft", "qwen"))
                            if not cur["claim_problems"]:
                                cur.update(mcontent.transition(cur, "in_review", "qwen"))
                            upd.update({k: cur[k] for k in ("claim_problems", "status", "history")})
                            n += 1
                        col.update_one({"_id": it["_id"]}, {"$set": upd})
                    print(f"[ContentDraft] drafted {n}")
                except Exception as e:
                    print(f"[ContentDraft] Error: {e}")

            scheduler.add_job(_content_draft_job, CronTrigger(hour=18, minute=0),  # 23:30 IST, P3 window
                              id="marketing_content_draft", name="Marketing: AI drafts for content ideas (to review)",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _marketing_report_job():
                try:
                    from marketing import report as mreport
                    r = mreport.build()
                    print(f"[MarketingReport] {r['week']} built: {len(r['top_actions'])} actions")
                except Exception as e:
                    print(f"[MarketingReport] Error: {e}")

            scheduler.add_job(_marketing_report_job, CronTrigger(day_of_week="mon", hour=3, minute=30),  # Mon 09:00 IST
                              id="marketing_weekly_report", name="Marketing: weekly report (6.4)",
                              max_instances=1, coalesce=True, replace_existing=True)

            scheduler.add_job(_marketing_outcomes_job, CronTrigger(hour=0, minute=30),  # 06:00 IST
                              id="marketing_outcomes", name="Marketing: decision outcomes + stop-loss",
                              max_instances=1, coalesce=True, replace_existing=True)

            scheduler.add_job(_seo_weekly_job, CronTrigger(day_of_week="sun", hour=16, minute=30),  # Sun 22:00 IST
                              id="seo_weekly_audit", name="Marketing: weekly SEO crawl + PageSpeed per site",
                              max_instances=1, coalesce=True, replace_existing=True)

            scheduler.add_job(_marketing_attribution_job, CronTrigger(hour=23, minute=30),  # 05:00 IST
                              id="marketing_attribution", name="Marketing: touchpoints + attribution (4 models)",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _kpi_snapshot_job():
                try:
                    from database import get_database
                    from kpi.compute import snapshot
                    from kpi.definitions import all_definitions
                    col = get_database("email_automation")["kpi_definitions"]
                    for d in all_definitions():
                        col.update_one({"key": d["key"]}, {"$set": d}, upsert=True)
                    snapshot(get_database)
                except Exception as e:
                    print(f"[KPISnapshot] Error: {e}")

            scheduler.add_job(_kpi_snapshot_job, CronTrigger(hour=19, minute=0),  # 00:30 IST
                              id="kpi_snapshot", name="KPI snapshot (yesterday, per BU)",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ KPI snapshot scheduled (19:00 UTC / 00:30 IST)")

            def _receivables_job():
                try:
                    from accounting.runner import receivables
                    receivables()
                except Exception as e:
                    print(f"[Receivables] Error: {e}")

            scheduler.add_job(_receivables_job, CronTrigger(hour=4, minute=0),  # 09:30 IST
                              id="receivables_consolidated", name="Receivables: upcoming (Mon) / overdue (14 d) per contact, credit hold (shadow)",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _bank_import_job():
                try:
                    from accounting.runner import bank_import
                    bank_import()
                except Exception as e:
                    print(f"[BankImport] Error: {e}")

            scheduler.add_job(_bank_import_job, CronTrigger(hour=4, minute=30),  # 10:00 IST
                              id="bank_import", name="Bank statements: import + receipt match suggestions",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Receivables + bank import scheduled (09:30 / 10:00 IST)")

            def _reengagement_job():
                try:
                    from app.services.reengagement import run
                    run()
                except Exception as e:
                    print(f"[Reengagement] Error: {e}")

            scheduler.add_job(_reengagement_job, CronTrigger(hour=4, minute=0),  # 09:30 IST
                              id="reengagement", name="Clients and leads gone quiet: tasks + check-in drafts",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Daily gone-quiet sweep scheduled (04:00 UTC)")

            def _email_builder_job():
                try:
                    from leads.email_builder import run as build_emails
                    build_emails(limit=60)
                except Exception as e:
                    print(f"[EmailBuilder] Error: {e}")

            scheduler.add_job(_email_builder_job, IntervalTrigger(seconds=1200),
                              id="lead_email_builder", name="Lead emails from bounce-free structures + AI check",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Lead email builder scheduled (20 min)")

            def _company_role_ai_job():
                try:
                    from sales.company_role_ai import run as check_company_roles
                    check_company_roles(new_limit=60)
                except Exception as e:
                    print(f"[CompanyRoleAI] Error: {e}")

            scheduler.add_job(_company_role_ai_job, IntervalTrigger(seconds=1800),
                              id="company_role_ai", name="AI company check: client or vendor, from its mail",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ AI company check scheduled (30 min)")

            def _company_fit_job():
                try:
                    from leads.company_fit import run as type_companies
                    type_companies(limit=30)
                except Exception as e:
                    print(f"[CompanyFit] Error: {e}")

            scheduler.add_job(_company_fit_job, IntervalTrigger(seconds=300),
                              id="company_fit", name="Company industry: website, LinkedIn via Google, AI",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _company_queue_job():
                try:
                    from leads.company_fit import queue_all
                    print(f"[CompanyFit] queued {queue_all()}")
                except Exception as e:
                    print(f"[CompanyFit] queue error: {e}")

            scheduler.add_job(_company_queue_job, IntervalTrigger(hours=6), next_run_time=datetime.now(),
                              id="company_fit_queue", name="Queue every mailed/mailable company",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _structure_learn_job():
                try:
                    from db import get_client
                    from app.services.email_structure import learn_from_outreach
                    print(f"[EmailStructure] outreach-delivered: "
                          f"{learn_from_outreach(get_client())}")
                except Exception as e:
                    print(f"[EmailStructure] Error: {e}")

            scheduler.add_job(_structure_learn_job, IntervalTrigger(hours=24), next_run_time=datetime.now(),
                              id="structure_learn_outreach",
                              name="Email structures from every outreach address that never bounced",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _skrapp_refind_job():
                try:
                    from leads.skrapp_jobs import refind_bounced
                    print(f"[SkrappRefind] {refind_bounced(limit=20)}")
                except Exception as e:
                    print(f"[SkrappRefind] Error: {e}")

            scheduler.add_job(_skrapp_refind_job, IntervalTrigger(hours=1),
                              id="skrapp_refind", name="Bounced people: new verified address via Skrapp",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _skrapp_lists_job():
                try:
                    from leads.skrapp_jobs import import_lists
                    print(f"[SkrappLists] {import_lists()}")
                except Exception as e:
                    print(f"[SkrappLists] Error: {e}")

            scheduler.add_job(_skrapp_lists_job, IntervalTrigger(hours=24), next_run_time=datetime.now(),
                              id="skrapp_lists", name="Valid contacts from Skrapp lists -> fresh outreach",
                              max_instances=1, coalesce=True, replace_existing=True)

            def _icp_check_job():
                try:
                    from leads.icp_check import run as check_people
                    check_people(limit=2000)
                except Exception as e:
                    print(f"[ICPCheck] Error: {e}")

            scheduler.add_job(_icp_check_job, IntervalTrigger(seconds=600),
                              id="icp_check", name="AI check of each contact's campaign; move + resend",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Company industry (5 min), company queue (6 h), AI ICP check (10 min) scheduled")

            def _inhouse_verify_job():
                try:
                    from db import get_client
                    from leads.inhouse_verifier import score_outreach_leads
                    r = score_outreach_leads(get_client(), apply=True)
                    print(f"[InhouseVerify] {r['counts']}")
                except Exception as e:
                    print(f"[InhouseVerify] Error: {e}")

            scheduler.add_job(_inhouse_verify_job, CronTrigger(hour=3, minute=0),  # 08:30 IST
                              id="inhouse_verify", name="Outreach addresses: in-house verdict -> sendable",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ In-house address verification scheduled (03:00 UTC)")

            def _backlog_drain_job():
                try:
                    from leads.backlog_drain import drain
                    drain(limit=40)
                except Exception as e:
                    print(f"[BacklogDrain] Error: {e}")

            scheduler.add_job(_backlog_drain_job, IntervalTrigger(seconds=1800),
                              id="lead_backlog_drain", name="Search results the model never reached -> leads",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Search-result backlog drain scheduled (30 min)")

            def _mail_segregation_job():
                try:
                    from app.services.mail_categorizer import run_scheduled_cycle
                    run_scheduled_cycle()
                except Exception as e:
                    print(f"[MailSegregation] Error: {e}")
                # Then: client/vendor/promotional per message, Sales > Leads and
                # Vendor > Leads records, won conversions, triage (points 3, 4, 6).
                try:
                    from sales.mailpool_leads import run_scheduled_cycle as run_mailpool_leads
                    run_mailpool_leads()
                except Exception as e:
                    print(f"[MailPoolLeads] Error: {e}")

            scheduler.add_job(_mail_segregation_job, IntervalTrigger(seconds=600),
                              id="mail_pool_segregation", name="Mail Pool Segregation (rules + AI)",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Mail pool segregation scheduled (every 10 minutes)")

            def _zoho_mirror_job():
                try:
                    from app.services.zoho_mirror import run_mirror
                    run_mirror()
                except Exception as e:
                    print(f"[ZohoMirror] Error: {e}")

            scheduler.add_job(_zoho_mirror_job, IntervalTrigger(hours=6),
                              id="zoho_books_mirror", name="Zoho Books read-only mirror",
                              max_instances=1, coalesce=True, replace_existing=True)
            print("✅ Zoho Books mirror scheduled (every 6 hours; idle until connected)")
    except Exception as e:
        print(f"⚠️ Could not schedule reply triage / nurture / finance automation: {e}")

    # ----------------------------
    # Email Classification Job (every 2 minutes, batch of 10)
    # Feature flag: EMAIL_CLASSIFICATION_ENABLED=true (default: false for safety)
    # ----------------------------
    try:
        email_classify_enabled = os.getenv("EMAIL_CLASSIFICATION_ENABLED", "false").lower() == "true"
        if scheduler.running and email_classify_enabled:
            def background_email_classification():
                """Classify a batch of unclassified emails using existing classify_batch."""
                try:
                    from leads.email_classifier import classify_batch
                    result = classify_batch(batch_size=50, source="apscheduler")
                    processed = result.get("processed", 0)
                    success = result.get("success", 0)
                    errors = result.get("errors", 0)
                    if processed > 0:
                        print(f"[EmailClassify] Batch complete: {success}/{processed} classified, {errors} errors")
                except Exception as e:
                    print(f"[EmailClassify] Error: {e}")
            
            scheduler.add_job(
                background_email_classification,
                IntervalTrigger(seconds=120),  # Every 2 minutes = 30 batches/hour = 1500 emails/hour max
                id="email_classification",
                name="Email Classification (Rate-Limited)",
                replace_existing=True
            )
            print("✅ Email classification job scheduled (every 2 min, batch=50, ~1500/hour)")
        elif not email_classify_enabled:
            print("ℹ️ Email classification disabled (set EMAIL_CLASSIFICATION_ENABLED=true to enable)")
    except Exception as e:
        print(f"⚠️ Could not schedule email classification job: {e}")

    # ----------------------------
    # Mail Segregation Job (every 10 minutes)
    # ----------------------------
    try:
        if scheduler.running:
            def background_mail_segregation_wrapper():
                """Run rule-based mail segregation (sync, no AI)"""
                from agents.mail_segregation_agent import get_mail_segregation_agent, SegmentationStrategy
                try:
                    agent = get_mail_segregation_agent()
                    result = agent.segregate_all_emails(
                        strategy=SegmentationStrategy.CATEGORY,
                        batch_size=50,
                        force_rescan=False
                    )
                    if result.get("processed", 0) > 0:
                        print(f"[MailSegregation] Processed {result.get('processed')} emails")
                except Exception as e:
                    print(f"[MailSegregation] Error: {e}")

            scheduler.add_job(
                background_mail_segregation_wrapper,
                IntervalTrigger(seconds=600),
                id="mail_segregation",
                name="Mail Segregation (Auto)",
                replace_existing=True
            )
            print("✅ Mail segregation job scheduled (every 10 minutes)")
    except Exception as e:
        print(f"⚠️ Could not schedule mail segregation job: {e}")

    # Pre-warm mail pool stats cache after a 90s delay (lets server stabilize before heavy MongoDB I/O)
    try:
        import threading
        from routers.gmail import _compute_and_persist_mail_pool_stats
        def _delayed_prewarm():
            import time as _t
            _t.sleep(90)
            _compute_and_persist_mail_pool_stats()
        threading.Thread(target=_delayed_prewarm, daemon=True).start()
        print("🔄 Mail pool stats pre-warm scheduled (90s delay)")
    except Exception as e:
        print(f"⚠️ Could not pre-warm mail pool stats: {e}")

    # ============== STARTUP SUMMARY BANNER ==============
    print("\n" + "=" * 60)
    print(f"🚀 {APP_NAME} v{APP_VERSION} STARTED SUCCESSFULLY")
    print("=" * 60)
    print("📋 REGISTERED ROUTERS:")
    print("   • /leads         - Lead management & AI classification")
    print("   • /finance       - Finance module (invoices, vendors)")
    print("   • /settings      - Application settings")
    print("   • /gmail         - Gmail API integration")
    print("   • /cpx           - CPX Research surveys")
    print("   • /survey-allocation - Survey allocation engine")
    print("   • /              - Traffic flow (root level)")
    print("   • /api/v1/email-sync - Email sync (background workers)")
    print("")
    print("🔄 BACKGROUND JOBS:")
    if scheduler.running:
        print(f"   • CPX Survey Refresh: Active (every {filter_settings.get('refresh_interval_seconds', 60)}s)")
        print("   • Cint Survey Refresh: Active (every 5 minutes)")
        print("   • Gmail Background Sync: Active (every 5 minutes)")
        print("   • Historic Email Backfill: Active (every 30 seconds, rate-limited)")
        if email_classify_enabled:
            print("   • Email Classification: Active (every 2 min, batch=10)")
        else:
            print("   • Email Classification: Disabled (EMAIL_CLASSIFICATION_ENABLED=false)")
    else:
        print("   • CPX Survey Refresh: Inactive")
        print("   • Cint Survey Refresh: Inactive")
    # Check email sync workers status
    try:
        from email_sync.router import get_orchestrator
        orchestrator = get_orchestrator()
        if orchestrator and orchestrator._started:
            print("   • Email Sync Workers: Active (runs in background)")
        else:
            print("   • Email Sync Workers: Inactive")
    except Exception:
        print("   • Email Sync Workers: Not available")
    print("")
    print("🌐 ENDPOINTS:")
    print("   • Health: GET /health")
    print("   • API Docs: GET /docs")
    print("   • OpenAPI: GET /openapi.json")
    print("=" * 60 + "\n")

@app.on_event("shutdown")
async def shutdown_event():
    """Shutdown scheduler and email sync workers"""
    # Shutdown background job scheduler (handles web search job resumption)
    try:
        from background_job_scheduler import shutdown_scheduler
        
        shutdown_scheduler()
        print("✅ Background job scheduler shutdown complete")
    except Exception as e:
        print(f"⚠️ Could not shutdown background job scheduler: {e}")
    
    # Shutdown Clay features
    try:
        from leads.clay_init import shutdown_clay_features
        
        await shutdown_clay_features()
    except Exception as e:
        print(f"⚠️ Clay shutdown error: {e}")
    
    if scheduler.running:
        scheduler.shutdown()
        print("✅ Scheduler shutdown complete")
    
    # Stop Email Sync workers
    try:
        from email_sync.router import get_orchestrator
        
        orchestrator = get_orchestrator()
        if orchestrator and orchestrator._started:
            orchestrator.stop()
            print("✅ Email Sync workers shutdown complete")
    except Exception as e:
        print(f"⚠️ Could not stop Email Sync workers: {e}")




# ----------------------------
# Users - Default Admin Configuration
# ----------------------------
users_collection = db["users"]

# Create index for faster login queries
users_collection.create_index("username", unique=True, background=True)

# Get default admin credentials from environment variables
# This allows customization without hardcoding credentials in source code
DEFAULT_ADMIN_USERNAME = os.getenv("DEFAULT_ADMIN_USERNAME", "admin")
DEFAULT_ADMIN_PASSWORD = os.getenv("DEFAULT_ADMIN_PASSWORD", "password123")

# Insert one default user if not exists (with hashed password)
# Only creates the default admin if no admin user exists in the database
if not users_collection.find_one({"username": DEFAULT_ADMIN_USERNAME}):
    users_collection.insert_one({
        "username": DEFAULT_ADMIN_USERNAME,
        "password": hash_password(DEFAULT_ADMIN_PASSWORD),  # ✅ Securely hashed
        "createdAt": datetime.utcnow()
    })
    print(f"✅ Default admin user '{DEFAULT_ADMIN_USERNAME}' created with hashed password")
    
    # Use ERROR level for security-critical warnings to ensure visibility
    logger.error(
        "SECURITY CRITICAL: Default admin credentials are being used! "
        "This is a security risk in production environments. "
        "Action required: "
        "1. Change password immediately via Profile > Change Password, or "
        "2. Configure DEFAULT_ADMIN_USERNAME and DEFAULT_ADMIN_PASSWORD in .env file"
    )


# Auth endpoints (login/logout/profile) moved to `routers/auth_handler.py`.
# This avoids duplicate inline handlers in `main.py` and centralizes
# authentication logic within the `auth_handler` APIRouter which is
# included under the `/api` prefix by `router_registry.py`.




@app.post("/logout/")
@app.post("/api/logout/")
async def logout(request: Request):
    session_id = request.headers.get("Authorization")
    if session_id:
        # Delete from Redis store
        store = await get_session_store_instance()
        await store.delete(session_id)
        
        # Also delete from in-memory cache
        sessions.pop(session_id, None)
    return {"message": "Logged out successfully"}


# ----------------------------
# User Profile Endpoints
# ----------------------------
@app.get("/profile/", dependencies=[Depends(verify_session)])
async def get_profile(request: Request):
    """Get current user's profile information (audit-safe fields only)"""
    try:
        username = await verify_session(request)
        
        user = users_collection.find_one({"username": username})
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Return only audit-safe fields - no passwords or system secrets
        return {
            "username": user.get("username", ""),
            "email": user.get("email", ""),
            "displayName": user.get("displayName", user.get("username", "")),
            "role": user.get("role", "admin"),
            "createdAt": user.get("createdAt", "").isoformat() if user.get("createdAt") else "",
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Profile fetch error: {str(e)}")


@app.put("/profile/update", dependencies=[Depends(verify_session)])
async def update_profile(request: Request, profile_data: Dict[str, Any] = Body(...)):
    """Update user's profile (audit-safe fields only - email and display_name)"""
    try:
        username = await verify_session(request)
        
        # Only allow updating audit-safe fields
        # Accept both snake_case (from frontend) and camelCase for compatibility
        update_data = {}
        
        # Handle display_name field with priority: snake_case takes precedence
        # This ensures consistency and prevents ambiguity
        if "display_name" in profile_data:
            update_data["displayName"] = profile_data["display_name"]
        elif "displayName" in profile_data:
            update_data["displayName"] = profile_data["displayName"]
        
        # Handle email field
        if "email" in profile_data:
            update_data["email"] = profile_data["email"]
        
        if not update_data:
            raise HTTPException(status_code=400, detail="No valid fields to update")
        
        update_data["updatedAt"] = datetime.utcnow()
        
        result = users_collection.update_one(
            {"username": username},
            {"$set": update_data}
        )
        
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="User not found")
        
        return {"message": "Profile updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Profile update error: {str(e)}")


@app.put("/profile/change-password", dependencies=[Depends(verify_session)])
async def change_password(request: Request, password_data: Dict[str, str] = Body(...)):
    """Change user's password (requires current password verification)"""
    try:
        username = await verify_session(request)
        
        current_password = password_data.get("current_password")
        new_password = password_data.get("new_password")
        
        if not current_password or not new_password:
            raise HTTPException(status_code=400, detail="Current and new password are required")
        
        if len(new_password) < 8:
            raise HTTPException(status_code=400, detail="New password must be at least 8 characters")
        
        # Verify current password using secure comparison
        user = users_collection.find_one({"username": username})
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        stored_password = user.get("password", "")
        if not verify_password(current_password, stored_password):
            raise HTTPException(status_code=401, detail="Current password is incorrect")
        
        # Update password with secure hash
        hashed_password = hash_password(new_password)
        result = users_collection.update_one(
            {"username": username},
            {"$set": {
                "password": hashed_password,
                "password_updated_at": datetime.utcnow(),
                "updatedAt": datetime.utcnow()
            }}
        )
        
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="User not found")
        
        return {"message": "Password changed successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Password change error: {str(e)}")


# ----------------------------
# User Management Endpoints (Admin Only)
# ----------------------------

# Available roles with their permissions
AVAILABLE_ROLES = {
    "admin": {
        "name": "Administrator",
        "description": "Full system access",
        "permissions": ["*"]  # All permissions
    },
    "manager": {
        "name": "Manager",
        "description": "Can manage campaigns, leads, and view reports",
        "permissions": ["campaigns.*", "leads.*", "reports.view", "analytics.view"]
    },
    "user": {
        "name": "Standard User",
        "description": "Can view and edit campaigns and leads",
        "permissions": ["campaigns.view", "campaigns.edit", "leads.view", "leads.edit"]
    },
    "viewer": {
        "name": "Viewer",
        "description": "Read-only access to campaigns and leads",
        "permissions": ["campaigns.view", "leads.view", "reports.view"]
    }
}


async def check_admin_role(request: Request) -> str:
    """Verify user has admin role. Returns username if authorized."""
    session_id = request.headers.get("Authorization")
    if not session_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    
    try:
        username = await verify_session(request)
        user = users_collection.find_one({"username": username})
        if not user:
            raise HTTPException(status_code=401, detail="User not found")
        
        user_role = user.get("role", "user")
        if user_role != "admin":
            raise HTTPException(status_code=403, detail="Admin access required")
        
        return username
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=401, detail="Invalid session")


@app.get("/admin/users/", dependencies=[Depends(verify_session)])
async def list_all_users(request: Request):
    """List all users (admin only)"""
    await check_admin_role(request)
    
    try:
        all_users = list(users_collection.find({}, {"password": 0}))  # Exclude password
        users_list = []
        
        for user in all_users:
            users_list.append({
                "id": str(user.get("_id", "")),
                "username": user.get("username", ""),
                "email": user.get("email", ""),
                "name": user.get("displayName", user.get("username", "")),
                "role": user.get("role", "user"),
                "roles": [user.get("role", "user")],  # For compatibility with frontend
                "status": user.get("status", "active"),
                "createdAt": user.get("createdAt", "").isoformat() if user.get("createdAt") else "",
                "lastLogin": user.get("lastLogin", "").isoformat() if user.get("lastLogin") else "",
            })
        
        return {"users": users_list, "total": len(users_list)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch users: {str(e)}")


@app.get("/admin/users/{user_id}", dependencies=[Depends(verify_session)])
async def get_user_by_id(request: Request, user_id: str):
    """Get a specific user by ID (admin only)"""
    await check_admin_role(request)
    
    try:
        user = users_collection.find_one({"_id": ObjectId(user_id)}, {"password": 0})
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        return {
            "id": str(user.get("_id", "")),
            "username": user.get("username", ""),
            "email": user.get("email", ""),
            "name": user.get("displayName", user.get("username", "")),
            "role": user.get("role", "user"),
            "roles": [user.get("role", "user")],
            "status": user.get("status", "active"),
            "createdAt": user.get("createdAt", "").isoformat() if user.get("createdAt") else "",
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch user: {str(e)}")


@app.post("/admin/users/", dependencies=[Depends(verify_session)])
async def create_new_user(request: Request, user_data: Dict[str, Any] = Body(...)):
    """Create a new user (admin only)"""
    admin_username = await check_admin_role(request)
    
    try:
        username = user_data.get("username") or user_data.get("email")
        email = user_data.get("email", "")
        password = user_data.get("password")
        name = user_data.get("name", username)
        role = user_data.get("role", "user")
        
        # Validation
        if not username:
            raise HTTPException(status_code=400, detail="Username or email is required")
        if not password:
            raise HTTPException(status_code=400, detail="Password is required")
        if len(password) < 6:
            raise HTTPException(status_code=400, detail="Password must be at least 6 characters")
        if role not in AVAILABLE_ROLES:
            raise HTTPException(status_code=400, detail=f"Invalid role. Available roles: {list(AVAILABLE_ROLES.keys())}")
        
        # Check if user already exists
        existing = users_collection.find_one({"username": username})
        if existing:
            raise HTTPException(status_code=400, detail="Username already exists")
        
        # Create user
        new_user = {
            "username": username,
            "email": email,
            "displayName": name,
            "password": hash_password(password),
            "role": role,
            "status": "active",
            "createdAt": datetime.utcnow(),
            "createdBy": admin_username,
        }
        
        result = users_collection.insert_one(new_user)
        
        logger.info(f"User '{username}' created by admin '{admin_username}' with role '{role}'")
        
        return {
            "success": True,
            "message": f"User '{username}' created successfully",
            "user": {
                "id": str(result.inserted_id),
                "username": username,
                "email": email,
                "name": name,
                "role": role,
                "roles": [role],
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create user: {str(e)}")


@app.put("/admin/users/{user_id}", dependencies=[Depends(verify_session)])
async def update_user_by_id(request: Request, user_id: str, user_data: Dict[str, Any] = Body(...)):
    """Update an existing user (admin only)"""
    admin_username = await check_admin_role(request)
    
    try:
        # Find user
        user = users_collection.find_one({"_id": ObjectId(user_id)})
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Build update document
        update_doc = {"updatedAt": datetime.utcnow(), "updatedBy": admin_username}
        
        if "name" in user_data:
            update_doc["displayName"] = user_data["name"]
        if "email" in user_data:
            update_doc["email"] = user_data["email"]
        if "role" in user_data:
            role = user_data["role"]
            if role not in AVAILABLE_ROLES:
                raise HTTPException(status_code=400, detail=f"Invalid role. Available roles: {list(AVAILABLE_ROLES.keys())}")
            update_doc["role"] = role
        if "roles" in user_data and isinstance(user_data["roles"], list) and len(user_data["roles"]) > 0:
            # Take first role from the list
            role = user_data["roles"][0]
            if role in AVAILABLE_ROLES:
                update_doc["role"] = role
        if "status" in user_data:
            if user_data["status"] not in ["active", "inactive", "pending", "locked"]:
                raise HTTPException(status_code=400, detail="Invalid status")
            update_doc["status"] = user_data["status"]
        if "password" in user_data and user_data["password"]:
            if len(user_data["password"]) < 6:
                raise HTTPException(status_code=400, detail="Password must be at least 6 characters")
            update_doc["password"] = hash_password(user_data["password"])
        
        result = users_collection.update_one(
            {"_id": ObjectId(user_id)},
            {"$set": update_doc}
        )
        
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="User not found")
        
        logger.info(f"User '{user.get('username')}' updated by admin '{admin_username}'")
        
        return {
            "success": True,
            "message": "User updated successfully",
            "user": {
                "id": user_id,
                "username": user.get("username"),
                "role": update_doc.get("role", user.get("role")),
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to update user: {str(e)}")


@app.delete("/admin/users/{user_id}", dependencies=[Depends(verify_session)])
async def delete_user_by_id(request: Request, user_id: str):
    """Delete a user (admin only)"""
    admin_username = await check_admin_role(request)
    
    try:
        # Find user first
        user = users_collection.find_one({"_id": ObjectId(user_id)})
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Prevent self-deletion
        if user.get("username") == admin_username:
            raise HTTPException(status_code=400, detail="Cannot delete your own account")
        
        # Soft delete: set status to inactive
        result = users_collection.update_one(
            {"_id": ObjectId(user_id)},
            {"$set": {
                "status": "inactive",
                "deletedAt": datetime.utcnow(),
                "deletedBy": admin_username
            }}
        )
        
        logger.info(f"User '{user.get('username')}' deactivated by admin '{admin_username}'")
        
        return {"success": True, "message": "User deactivated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete user: {str(e)}")


@app.get("/admin/roles/", dependencies=[Depends(verify_session)])
async def list_available_roles(request: Request):
    """List all available roles and their permissions"""
    await check_admin_role(request)
    
    roles_list = []
    for code, role_info in AVAILABLE_ROLES.items():
        roles_list.append({
            "code": code,
            "name": role_info["name"],
            "description": role_info["description"],
            "permissions": role_info["permissions"]
        })
    
    return {"roles": roles_list}


@app.put("/admin/users/{user_id}/role", dependencies=[Depends(verify_session)])
async def change_user_role(request: Request, user_id: str, role_data: Dict[str, str] = Body(...)):
    """Change a user's role (admin only)"""
    admin_username = await check_admin_role(request)
    
    try:
        role = role_data.get("role")
        if not role or role not in AVAILABLE_ROLES:
            raise HTTPException(status_code=400, detail=f"Invalid role. Available roles: {list(AVAILABLE_ROLES.keys())}")
        
        user = users_collection.find_one({"_id": ObjectId(user_id)})
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        result = users_collection.update_one(
            {"_id": ObjectId(user_id)},
            {"$set": {
                "role": role,
                "updatedAt": datetime.utcnow(),
                "roleChangedBy": admin_username
            }}
        )
        
        logger.info(f"User '{user.get('username')}' role changed to '{role}' by admin '{admin_username}'")
        
        return {
            "success": True,
            "message": f"User role changed to '{role}'",
            "role": role
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to change role: {str(e)}")


@app.put("/admin/users/{user_id}/reset-password", dependencies=[Depends(verify_session)])
async def admin_reset_password(request: Request, user_id: str, password_data: Dict[str, str] = Body(...)):
    """Admin reset user password (no current password required)"""
    admin_username = await check_admin_role(request)
    
    try:
        new_password = password_data.get("new_password")
        if not new_password:
            raise HTTPException(status_code=400, detail="New password is required")
        if len(new_password) < 6:
            raise HTTPException(status_code=400, detail="Password must be at least 6 characters")
        
        user = users_collection.find_one({"_id": ObjectId(user_id)})
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        result = users_collection.update_one(
            {"_id": ObjectId(user_id)},
            {"$set": {
                "password": hash_password(new_password),
                "password_updated_at": datetime.utcnow(),
                "passwordResetBy": admin_username
            }}
        )
        
        logger.info(f"Password reset for user '{user.get('username')}' by admin '{admin_username}'")
        
        return {"success": True, "message": "Password reset successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to reset password: {str(e)}")


# ----------------------------
# Helper: rewrite links with tracking
# ----------------------------
def rewrite_links_with_tracking(html_body: str, campaign_id: str, email: str):
    return re.sub(
        r'href="(http[s]?://[^"]+)"',
        lambda m: f'href=\"{API_BASE}/track/click?c={campaign_id}&e={email}&url={m.group(1)}\"',
        html_body
    )
#changes 5
# def rewrite_links_with_tracking(html_body: str, campaign_id: str, email: str):
#     return re.sub(
#         r'href="(http[s]?://[^"]+)"',
#         lambda m: f'href=\"http://localhost:8000/track/click?c={campaign_id}&e={email}&url={m.group(1)}\"',
#         html_body
#     )

# ----------------------------
# Helper: inject open tracking pixel
# ----------------------------
def inject_open_tracking(html_body: str, campaign_id: str, email: str):
    pixel = f'<img src="{API_BASE}/track/open?c={campaign_id}&e={email}" width="1" height="1" style="display:none;" />'
    return html_body + pixel
#changes 6
# def inject_open_tracking(html_body: str, campaign_id: str, email: str):
#     pixel = f'<img src="http://localhost:8000/track/open?c={campaign_id}&e={email}" width="1" height="1" style="display:none;" />'
#     return html_body + pixel

# ----------------------------
# List Endpoints
# ----------------------------
@app.post("/create-list/",)
async def create_list(list_data: Dict[str, Any] = Body(...)):
    try:
        result = lists_collection.insert_one(list_data)
        list_data["_id"] = str(result.inserted_id)
        return {"message": "List created successfully", "list": list_data}
    except Exception as e:
        print(f"❌ List creation failed: {e}")
        raise HTTPException(status_code=500, detail=f"List creation error: {str(e)}")

@app.get("/lists/",dependencies=[Depends(verify_session)])
async def get_lists(
    skip: int = Query(0, ge=0, description="Number of records to skip"),
    limit: int = Query(50, ge=1, le=1000, description="Maximum records to return")
):
    try:
        # Get total count
        total = lists_collection.count_documents({})
        
        # Get paginated lists
        lists = list(lists_collection.find().skip(skip).limit(limit))
        for list_item in lists:
            list_item["_id"] = str(list_item["_id"])
        
        return {
            "lists": lists,
            "total": total,
            "skip": skip,
            "limit": limit,
            "has_more": (skip + len(lists)) < total
        }
    except Exception as e:
        print(f"❌ Failed to fetch lists: {e}")
        raise HTTPException(status_code=500, detail=f"Fetch lists error: {str(e)}")

@app.delete("/delete-list/{list_id}")
async def delete_list(list_id: str):
    try:
        result = lists_collection.delete_one({"_id": ObjectId(list_id)})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="List not found")
        contacts_collection.delete_many({"listId": list_id})
        return {"message": "List deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Delete failed: {str(e)}")

# ----------------------------
# Upload Contacts
# ----------------------------
@app.post("/upload-csv/")
async def upload_csv(data: Dict[str, List[Dict[str, Any]]] = Body(...)):
    contacts = data.get("contacts", [])
    if not contacts:
        return {"message": "No contacts uploaded.", "inserted": 0, "contacts": []}

    CHUNK = 5000

    # Memoize list resolution — typically 1-2 unique lists per batch
    _list_cache: Dict[str, Any] = {}

    def resolve_list(incoming_list_id, list_name):
        cache_key = f"{incoming_list_id}|{list_name}"
        if cache_key in _list_cache:
            return _list_cache[cache_key]
        resolved = None
        try:
            if incoming_list_id and ObjectId.is_valid(str(incoming_list_id)):
                resolved = str(incoming_list_id)
            elif incoming_list_id:
                found = lists_collection.find_one({"name": incoming_list_id})
                resolved = str(found["_id"]) if found else str(incoming_list_id)
            elif list_name:
                found = lists_collection.find_one({"name": list_name})
                resolved = str(found["_id"]) if found else None
        except Exception as e:
            print(f"[upload-csv] list resolve error: {e}")
        _list_cache[cache_key] = resolved
        return resolved

    # Enrich all contacts and collect emails for batch dedup
    enriched = []
    all_emails = []
    for contact in contacts:
        email = (contact.get("email") or "").strip()
        if not email:
            continue
        list_name = contact.get("listName")
        incoming_list_id = contact.get("listId")
        resolved_list_id = resolve_list(incoming_list_id, list_name)
        doc = dict(contact)
        if resolved_list_id:
            doc["listId"] = resolved_list_id
        if list_name:
            doc["listName"] = list_name
        all_emails.append(email)
        enriched.append((email, resolved_list_id, list_name, doc))

    # Batch-fetch existing (email, list_key) pairs — replaces per-row find_one
    existing = set()
    for i in range(0, len(all_emails), CHUNK):
        chunk = all_emails[i:i + CHUNK]
        for rec in contacts_collection.find(
            {"email": {"$in": chunk}},
            {"email": 1, "listId": 1, "listName": 1}
        ):
            e = rec.get("email", "")
            existing.add((e, rec.get("listId") or rec.get("listName") or ""))

    # Deduplicate against DB and within the batch
    to_insert = []
    seen = set()
    for email, resolved_list_id, list_name, doc in enriched:
        list_key = resolved_list_id or list_name or ""
        key = (email, list_key)
        if key in existing or key in seen:
            continue
        seen.add(key)
        to_insert.append(doc)

    inserted = 0
    if to_insert:
        try:
            result = contacts_collection.insert_many(to_insert, ordered=False)
            inserted = len(result.inserted_ids)
        except Exception as e:
            print(f"[upload-csv] insert_many error: {e}")
            if hasattr(e, "details"):
                inserted = e.details.get("nInserted", 0)

    return {"message": f"Uploaded {inserted} contacts!", "inserted": inserted, "contacts": []}

# ----------------------------
# Fetch Contacts
# ----------------------------
@app.get("/contacts/{list_identifier}")
async def get_contacts(
    list_identifier: str = Path(...),
    skip: int = Query(0, ge=0, description="Number of records to skip"),
    limit: int = Query(50, ge=1, le=1000, description="Maximum records to return")
):
    try:
        or_clauses = [
            {"listId": list_identifier},
            {"listName": list_identifier},
            {"listName": {"$regex": f"^{re.escape(list_identifier)}$", "$options": "i"}}
        ]
        query = {"$or": or_clauses}
        
        # Get total count
        total = contacts_collection.count_documents(query)
        
        # Get paginated contacts
        contacts = list(contacts_collection.find(query, {"_id": 0}).skip(skip).limit(limit))
        
        return {
            "contacts": contacts,
            "total": total,
            "skip": skip,
            "limit": limit,
            "has_more": (skip + len(contacts)) < total
        }
    except Exception as e:
        print(f"❌ Failed to fetch contacts: {e}")
        raise HTTPException(status_code=500, detail=f"Fetch contacts error: {str(e)}")

# ----------------------------
# Templates
# ----------------------------
@app.post("/templates/")
async def save_template(template: Dict[str, Any] = Body(...)):
    try:
        # strip client-sent _id to avoid string _id pollution
        data = dict(template)
        data.pop("_id", None)

        result = templates_collection.insert_one(data)
        saved = templates_collection.find_one({"_id": result.inserted_id})
        saved["_id"] = str(saved["_id"])
        return {"message": "Template saved successfully", "template": saved}
    except Exception as e:
        print(f"❌ Template save failed: {e}")
        raise HTTPException(status_code=500, detail=f"Template save error: {str(e)}")


@app.get("/templates/",dependencies=[Depends(verify_session)])
async def get_templates(
    skip: int = Query(0, ge=0, description="Number of records to skip"),
    limit: int = Query(50, ge=1, le=1000, description="Maximum records to return")
):
    try:
        # Get total count
        total = templates_collection.count_documents({})
        
        # Get paginated templates
        templates = list(templates_collection.find().skip(skip).limit(limit))
        for t in templates:
            t["_id"] = str(t["_id"])
        
        return {
            "templates": templates,
            "total": total,
            "skip": skip,
            "limit": limit,
            "has_more": (skip + len(templates)) < total
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Template fetch error: {str(e)}")

# Alias endpoints without trailing slashes for frontend compatibility
@app.get("/templates", dependencies=[Depends(verify_session)])
async def get_templates_no_slash(
    skip: int = Query(0, ge=0, description="Number of records to skip"),
    limit: int = Query(50, ge=1, le=1000, description="Maximum records to return")
):
    """Alias for /templates/ - GET templates without auth redirect"""
    return await get_templates(skip=skip, limit=limit)

@app.post("/templates")
async def save_template_no_slash(template: Dict[str, Any] = Body(...)):
    """Alias for /templates/ - POST template save"""
    return await save_template(template=template)

# ----------------------------
# Send Emails
# ----------------------------
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

# SMTP Configuration (can be overridden via environment variables)
SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM_NAME = os.getenv("SMTP_FROM_NAME", "Cogentix Research")


def send_email_html(to_email: str, subject: str, html_content: str) -> bool:
    """
    Send an HTML email via SMTP.
    
    Args:
        to_email: Recipient email address
        subject: Email subject
        html_content: HTML body of the email
        
    Returns:
        True if email was sent successfully, False otherwise
        
    Raises:
        Exception if SMTP is not configured or sending fails
    """
    from messaging import facade as _facade
    blocked = _facade.gate((to_email or "").strip().lower(), identity=SMTP_USER or "legacy_smtp",
                           channel="campaign", raw=to_email, subject=subject)
    if blocked:
        raise _facade.SendBlocked(*blocked)

    if not SMTP_USER or not SMTP_PASSWORD:
        raise Exception("SMTP credentials not configured. Set SMTP_USER and SMTP_PASSWORD environment variables.")

    # Create the email message
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"{SMTP_FROM_NAME} <{SMTP_USER}>"
    msg["To"] = to_email
    
    # Attach HTML content
    msg.attach(MIMEText(html_content, "html"))
    
    # Send the email
    with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.sendmail(SMTP_USER, [to_email], msg.as_string())
    
    return True


@app.post("/send-emails/")
async def send_emails(data: Dict[str, Any] = Body(...)):
    contacts = data.get("contacts", [])
    template = data.get("template")
    if not contacts or not template:
        raise HTTPException(status_code=400, detail="Missing contacts or template")

    subject = template.get("subject", "No Subject")
    html_content = template.get("htmlContent", "")
    campaign_id = str(ObjectId())

    reports_collection.insert_one({
        "campaignId": campaign_id,
        "subject": subject,
        "sent": [],
        "opens": [],
        "clicks": [],
        "createdAt": datetime.utcnow()
    })

    sent_emails, failed_emails = [], []

    for contact in contacts:
        email = (contact.get("email") or "").strip()
        if not email:
            continue
        try:
            personalized_html = re.sub(r"{{\s*contact.name\s*}}", contact.get("name") or "there", html_content)
            personalized_html = re.sub(r"{{\s*sender.companyName\s*}}", "Cogentix Research", personalized_html)

            personalized_html = rewrite_links_with_tracking(personalized_html, campaign_id, email)
            personalized_html = inject_open_tracking(personalized_html, campaign_id, email)

            send_email_html(email, subject, personalized_html)
            sent_emails.append(email)

            reports_collection.update_one(
                {"campaignId": campaign_id},
                {"$push": {"sent": {"email": email, "time": datetime.utcnow()}}}
            )
        except Exception as e:
            failed_emails.append({"email": email, "error": str(e)})

    return {"message": f"Sent {len(sent_emails)} emails!", "sent": sent_emails, "failed": failed_emails}

# ----------------------------
# Tracking Endpoints
# ----------------------------
@app.get("/track/open")
async def track_open(c: str, e: str):
    reports_collection.update_one(
        {"campaignId": c},
        {"$push": {"opens": {"email": e, "time": datetime.utcnow()}}},
        upsert=True
    )
    transparent_pixel = (
        b"\x47\x49\x46\x38\x39\x61\x01\x00\x01\x00\x80"
        b"\xff\x00\xff\xff\xff\x00\x00\x00\x21\xf9\x04"
        b"\x01\x00\x00\x00\x00\x2c\x00\x00\x00\x00\x01"
        b"\x00\x01\x00\x00\x02\x02\x4c\x01\x00\x3b"
    )
    return Response(content=transparent_pixel, media_type="image/gif")

@app.get("/track/click")
async def track_click(c: str, e: str, url: str):
    reports_collection.update_one(
        {"campaignId": c},
        {"$push": {"clicks": {"email": e, "url": url, "time": datetime.utcnow()}}},
        upsert=True
    )
    return RedirectResponse(url)

# ----------------------------
# Reports
# ----------------------------
@app.get("/reports/",dependencies=[Depends(verify_session)])
async def get_reports():
    try:
        campaigns = list(reports_collection.find({}, {"_id": 0}))
        return {"campaigns": campaigns}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Reports fetch error: {str(e)}")
# ----------------------------
# Update Template
# ----------------------------
@app.put("/templates/{template_id}")
async def update_template(template_id: str, template_data: Dict[str, Any] = Body(...)):
    try:
        # Never allow _id to be updated
        template_data = {k: v for k, v in template_data.items() if k != "_id"}

        matched = 0
        if ObjectId.is_valid(template_id):
            result = templates_collection.update_one(
                {"_id": ObjectId(template_id)}, {"$set": template_data}
            )
            matched = result.matched_count

        if matched == 0:
            result = templates_collection.update_one(
                {"_id": template_id}, {"$set": template_data}
            )
            matched = result.matched_count

        if matched == 0:
            raise HTTPException(status_code=404, detail="Template not found")

        return {"message": "Template updated successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Template update error: {str(e)}")



# ----------------------------
# Delete Template
# ----------------------------
@app.delete("/templates/{template_id}")
async def delete_template(template_id: str = Path(...)):
    try:
        # Try ObjectId FIRST if the string looks like one
        if ObjectId.is_valid(template_id):
            result = templates_collection.delete_one({"_id": ObjectId(template_id)})
            if result.deleted_count == 0:
                # Then try as plain string
                result = templates_collection.delete_one({"_id": template_id})
        else:
            result = templates_collection.delete_one({"_id": template_id})

        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail=f"Template not found")

        return {"message": "Template deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Template delete error: {str(e)}")


# ----------------------------
# Leads Collection
# ----------------------------
leads_collection = db["leads"]

# Create indexes for faster queries
try:
    leads_collection.create_index("createdAt", background=True)
    leads_collection.create_index("email", unique=True, sparse=True, background=True)
except Exception as e:
    print(f"Warning: Could not create leads indexes: {e}")

# Create a lead
@app.post("/leads/")
async def create_lead(lead_data: Dict[str, Any] = Body(...)):
    try:
        # Validate required fields
        if not lead_data.get("email") or not lead_data["email"].strip():
            raise HTTPException(status_code=400, detail="Email is required")

        lead_data["addedOn"] = datetime.utcnow()
        lead_data["createdAt"] = datetime.utcnow()
        lead_data["updatedAt"] = datetime.utcnow()
        result = leads_collection.insert_one(lead_data)
        lead_data["_id"] = str(result.inserted_id)
        return {"message": "Lead created successfully", "lead": lead_data}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Lead creation error: {str(e)}")

# NOTE: /leads GET endpoint is handled by leads/router.py with full filtering support including source filter
# Do not add competing /leads/ routes here as it will conflict with the router's implementation

# Get a single lead by ID
@app.get("/leads/{lead_id}", dependencies=[Depends(verify_session)])
async def get_lead(lead_id: str):
    try:
        lead = leads_collection.find_one({"_id": ObjectId(lead_id)})
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        
        lead["_id"] = str(lead["_id"])
        # Convert datetime to string for JSON serialization
        for date_field in ["createdAt", "updatedAt", "addedOn"]:
            if date_field in lead:
                lead[date_field] = lead[date_field].isoformat() if isinstance(lead[date_field], datetime) else str(lead[date_field])
        return {"lead": lead}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Fetch lead error: {str(e)}")

# Update a lead
@app.put("/leads/{lead_id}")
async def update_lead(lead_id: str, lead_data: Dict[str, Any] = Body(...)):
    try:
        # Exclude _id from updates
        lead_data = {k: v for k, v in lead_data.items() if k not in ["_id", "createdAt", "addedOn"]}

        # Validate required fields if they are being updated
        if "email" in lead_data and (not lead_data["email"] or not lead_data["email"].strip()):
            raise HTTPException(status_code=400, detail="Email cannot be empty")

        lead_data["updatedAt"] = datetime.utcnow()
        result = leads_collection.update_one(
            {"_id": ObjectId(lead_id)}, {"$set": lead_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Lead not found")
        return {"message": "Lead updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Lead update error: {str(e)}")

# Delete a lead
@app.delete("/leads/{lead_id}")
async def delete_lead(lead_id: str):
    try:
        result = leads_collection.delete_one({"_id": ObjectId(lead_id)})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Lead not found")
        return {"message": "Lead deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Lead delete error: {str(e)}")

# Bulk delete leads
@app.post("/leads/bulk-delete")
async def bulk_delete_leads(data: Dict[str, Any] = Body(...)):
    """Delete multiple leads by their IDs"""
    try:
        ids = data.get("ids", [])
        if not ids:
            raise HTTPException(status_code=400, detail="No IDs provided")
        
        object_ids = [ObjectId(id) for id in ids]
        result = leads_collection.delete_many({"_id": {"$in": object_ids}})
        
        return {
            "message": f"Successfully deleted {result.deleted_count} leads",
            "deleted_count": result.deleted_count
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Bulk delete error: {str(e)}")

# Move lead to contacts (RFQ stage)
@app.post("/leads/{lead_id}/move-to-contacts")
async def move_lead_to_contacts(lead_id: str, stage_data: Dict[str, Any] = Body(...)):
    try:
        # Find the lead
        lead = leads_collection.find_one({"_id": ObjectId(lead_id)})
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        
        # Create contact from lead data
        contact_data = {k: v for k, v in lead.items() if k != "_id"}
        contact_data["stage"] = stage_data.get("stage", "RFQ")
        contact_data["movedFromLeadAt"] = datetime.utcnow()
        contact_data["createdAt"] = lead.get("createdAt", datetime.utcnow())
        contact_data["updatedAt"] = datetime.utcnow()
        
        # Insert into contacts
        result = contacts_collection.insert_one(contact_data)
        contact_data["_id"] = str(result.inserted_id)
        
        # Delete from leads
        leads_collection.delete_one({"_id": ObjectId(lead_id)})
        
        return {"message": "Lead moved to contacts successfully", "contact": contact_data}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Move lead error: {str(e)}")


# Import leads from CSV - USES CANONICAL INGESTION PIPELINE
@app.post("/leads/import/csv")
async def import_leads_csv(file: UploadFile = File(...)):
    """
    Import leads from a CSV file using CANONICAL INGESTION PIPELINE.
    All leads go through the same pipeline as Gmail and Web Search.
    
    Expected columns: name, firstName, lastName, email, title, linkedin, location,
    companyName, companyDomain, companyWebsite, companyIndustry, companyType, etc.
    """
    import csv
    import io
    from leads.canonical_ingestion import ingest_lead
    
    try:
        content = await file.read()
        decoded = content.decode("utf-8-sig")  # Handle BOM
        reader = csv.DictReader(io.StringIO(decoded))
        
        results = {
            'inserted': 0,
            'updated': 0,
            'skipped': 0,
            'errors': []
        }
        
        for row_num, row in enumerate(reader, start=2):  # Start at 2 (header is row 1)
            try:
                # Skip empty rows
                if not any(row.values()):
                    results['skipped'] += 1
                    continue
                
                # Build canonical payload from CSV row
                payload = {
                    'email': row.get('email', '').strip(),
                    'name': row.get('name', '').strip() or f"{row.get('firstName', '')} {row.get('lastName', '')}".strip(),
                    'first_name': row.get('firstName', '').strip(),
                    'last_name': row.get('lastName', '').strip(),
                    'title': row.get('title', '').strip(),
                    'linkedin_url': row.get('linkedin', '').strip(),
                    'location': row.get('location', '').strip(),
                    'company': row.get('companyName', '').strip(),
                    'company_domain': row.get('companyDomain', '').strip(),
                    'phone': row.get('phone', '').strip(),
                }
                
                # Use CANONICAL ingestion (same as Gmail and Web Search)
                result = ingest_lead(
                    payload=payload,
                    source='csv',
                    source_detail=f'csv_import:{file.filename}',
                    skip_classification=True  # Batch classify after import
                )
                
                if result['success']:
                    if result['action'] == 'inserted':
                        results['inserted'] += 1
                    elif result['action'] == 'updated':
                        results['updated'] += 1
                    else:
                        results['skipped'] += 1
                else:
                    results['skipped'] += 1
                    if result['error']:
                        results['errors'].append(f"Row {row_num}: {result['error']}")
                
            except Exception as e:
                results['skipped'] += 1
                results['errors'].append(f"Row {row_num}: {str(e)}")
        
        return {
            "message": f"Import completed: {results['inserted']} inserted, {results['updated']} updated, {results['skipped']} skipped",
            "inserted": results['inserted'],
            "updated": results['updated'],
            "skipped": results['skipped'],
            "errors": results['errors'][:20],  # Limit error list
        }
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"CSV import error: {str(e)}")


# ----------------------------
# Contacts Collection (Qualified Leads with Stages)
# ----------------------------

# Finance DB for customers (canonical entity for accounts/clients/customers)
finance_db = client["finance_db"]
finance_customers_collection = finance_db["customers"]

# Create a contact
@app.post("/contacts/")
async def create_contact(contact_data: Dict[str, Any] = Body(...)):
    try:
        # Validate required fields
        if not contact_data.get("email") or not contact_data["email"].strip():
            raise HTTPException(status_code=400, detail="Email is required")
        
        contact_data["stage"] = contact_data.get("stage", "RFQ")
        contact_data["createdAt"] = datetime.utcnow()
        contact_data["updatedAt"] = datetime.utcnow()
        
        # Link to an existing Customer (finance_db) when the company already is a
        # client. A contact is a sales lead, NOT a client, so we never mint a new
        # customer here — that flooded Operations > Clients with lead companies.
        # If there's no client yet we keep the company name as a placeholder, so the
        # sales module can still show/promote the relationship later.
        linked_customer_id = None
        if contact_data.get("companyName"):
            existing_customer = finance_customers_collection.find_one({"company_name": contact_data["companyName"]})

            if existing_customer:
                # Update existing customer with latest company info
                linked_customer_id = str(existing_customer["_id"])
                update_fields = {"updated_at": datetime.utcnow()}
                if contact_data.get("companyEmail"):
                    update_fields["email"] = contact_data["companyEmail"]
                if contact_data.get("companyHeadquarters"):
                    update_fields["billing_address.line1"] = contact_data["companyHeadquarters"]
                    update_fields["shipping_address.line1"] = contact_data["companyHeadquarters"]

                finance_customers_collection.update_one(
                    {"_id": existing_customer["_id"]},
                    {"$set": update_fields}
                )

        # Store the linked customer ID in the contact (None = not a client yet)
        contact_data["linked_customer_id"] = linked_customer_id
        if not linked_customer_id and contact_data.get("companyName"):
            contact_data["pending_customer_company"] = contact_data["companyName"]
        result = contacts_collection.insert_one(contact_data)
        contact_data["_id"] = str(result.inserted_id)
        
        return {"message": "Contact created successfully", "contact": contact_data}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Contact creation error: {str(e)}")

# Get all contacts
@app.get("/contacts/", dependencies=[Depends(verify_session)])
async def get_contacts():
    try:
        contacts = list(contacts_collection.find())
        
        # Build a map of all customers for quick lookup
        all_customers = {str(c["_id"]): c for c in finance_customers_collection.find()}
        
        for contact in contacts:
            contact["_id"] = str(contact["_id"])
            # Convert datetime to string for JSON serialization
            for date_field in ["createdAt", "updatedAt", "movedFromLeadAt", "addedOn"]:
                if date_field in contact:
                    contact[date_field] = contact[date_field].isoformat() if isinstance(contact[date_field], datetime) else str(contact[date_field])
            
            # Include linked customer info if available
            linked_customer_id = contact.get("linked_customer_id")
            if linked_customer_id and linked_customer_id in all_customers:
                customer = all_customers[linked_customer_id]
                contact["linked_customer"] = {
                    "_id": str(customer["_id"]),
                    "name": customer.get("name", ""),
                    "company_name": customer.get("company_name", ""),
                    "email": customer.get("email", ""),
                    "status": customer.get("status", "active")
                }
            elif contact.get("companyName"):
                # Try to find by company name if linked_customer_id not set
                for cid, customer in all_customers.items():
                    if customer.get("company_name") == contact["companyName"]:
                        contact["linked_customer_id"] = cid
                        contact["linked_customer"] = {
                            "_id": cid,
                            "name": customer.get("name", ""),
                            "company_name": customer.get("company_name", ""),
                            "email": customer.get("email", ""),
                            "status": customer.get("status", "active")
                        }
                        # Update the contact with the linked_customer_id
                        contacts_collection.update_one(
                            {"_id": ObjectId(contact["_id"])},
                            {"$set": {"linked_customer_id": cid}}
                        )
                        break
        
        return {"contacts": contacts}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Fetch contacts error: {str(e)}")

# Update a contact
@app.put("/contacts/{contact_id}")
async def update_contact(contact_id: str, contact_data: Dict[str, Any] = Body(...)):
    try:
        # Exclude _id from updates
        contact_data = {k: v for k, v in contact_data.items() if k not in ["_id", "createdAt", "movedFromLeadAt"]}
        
        # Validate required fields if they are being updated
        if "email" in contact_data and (not contact_data["email"] or not contact_data["email"].strip()):
            raise HTTPException(status_code=400, detail="Email cannot be empty")
        
        contact_data["updatedAt"] = datetime.utcnow()
        result = contacts_collection.update_one(
            {"_id": ObjectId(contact_id)}, {"$set": contact_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Contact not found")
        
        # Auto-sync to Customers (finance_db): update customer with company info
        if contact_data.get("companyName"):
            # Check if customer exists for this company
            existing_customer = finance_customers_collection.find_one({"company_name": contact_data["companyName"]})
            
            if existing_customer:
                # Update existing customer and store the link
                linked_customer_id = str(existing_customer["_id"])
                update_fields = {"updated_at": datetime.utcnow()}
                if contact_data.get("companyEmail"):
                    update_fields["email"] = contact_data["companyEmail"]
                if contact_data.get("companyHeadquarters"):
                    update_fields["billing_address.line1"] = contact_data["companyHeadquarters"]
                    update_fields["shipping_address.line1"] = contact_data["companyHeadquarters"]
                
                finance_customers_collection.update_one(
                    {"_id": existing_customer["_id"]},
                    {"$set": update_fields}
                )
                
                # Update the contact with the linked_customer_id
                contacts_collection.update_one(
                    {"_id": ObjectId(contact_id)},
                    {"$set": {"linked_customer_id": linked_customer_id},
                     "$unset": {"pending_customer_company": ""}}
                )
            else:
                # No client for this company yet — keep the placeholder only.
                contacts_collection.update_one(
                    {"_id": ObjectId(contact_id)},
                    {"$set": {"pending_customer_company": contact_data["companyName"]}}
                )

        return {"message": "Contact updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Contact update error: {str(e)}")

# Delete a contact
@app.delete("/contacts/{contact_id}")
async def delete_contact(contact_id: str):
    try:
        result = contacts_collection.delete_one({"_id": ObjectId(contact_id)})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Contact not found")
        return {"message": "Contact deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Contact delete error: {str(e)}")

# Bulk delete contacts
@app.post("/contacts/bulk-delete")
async def bulk_delete_contacts(data: Dict[str, Any] = Body(...)):
    """Delete multiple contacts by their IDs"""
    try:
        ids = data.get("ids", [])
        if not ids:
            raise HTTPException(status_code=400, detail="No IDs provided")
        
        object_ids = [ObjectId(id) for id in ids]
        result = contacts_collection.delete_many({"_id": {"$in": object_ids}})
        
        return {
            "message": f"Successfully deleted {result.deleted_count} contacts",
            "deleted_count": result.deleted_count
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Bulk delete error: {str(e)}")

def generate_vid():
    while True:
        vid = str(datetime.utcnow().microsecond % 10000).zfill(4)
        if not vendors_collection.find_one({"vid": vid}):
            return vid

@app.post("/vendors/")
async def create_vendor(vendor_data: Dict[str, Any] = Body(...)):
    try:
        # Validate required fields
        if not vendor_data.get("vendorName") or not vendor_data["vendorName"].strip():
            raise HTTPException(status_code=400, detail="Vendor name is required")
        if not vendor_data.get("vendorVariable") or not vendor_data["vendorVariable"].strip():
            raise HTTPException(status_code=400, detail="Vendor Variable is required")
        if not vendor_data.get("vendorType") or not vendor_data["vendorType"].strip():
            raise HTTPException(status_code=400, detail="Vendor Type is required")
        if not vendor_data.get("status") or not vendor_data["status"].strip():
            raise HTTPException(status_code=400, detail="Status is required")

        # Validate redirect URLs if provided
        for url_field in ["completeRD", "terminateRD", "quotaRD"]:
            urls = vendor_data.get(url_field, [])
            if urls:
                # Handle both array and string format
                url_list = urls if isinstance(urls, list) else [urls]
                for url in url_list:
                    if url and url.strip():
                        is_valid, error_msg = validate_redirect_url(url.strip(), require_https=False)
                        if not is_valid:
                            raise HTTPException(
                                status_code=400,
                                detail=f"Invalid {url_field} URL: {error_msg}"
                            )

        from vendor_activation import activation_problem
        problem = activation_problem(vendor_data)
        if problem:
            raise HTTPException(status_code=400, detail=problem)

        vendor_data["vid"] = generate_vid()
        result = vendors_collection.insert_one(vendor_data)
        vendor_data["_id"] = str(result.inserted_id)
        return {"message": "Vendor created successfully", "vendor": vendor_data}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Vendor creation error: {str(e)}")

@app.get("/vendors/",dependencies=[Depends(verify_session)])
async def get_vendors():
    try:
        vendors = list(vendors_collection.find())
        for v in vendors:
            v["_id"] = str(v["_id"])
        return {"vendors": vendors}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Fetch vendors error: {str(e)}")

@app.put("/vendors/{vendor_id}")
async def update_vendor(vendor_id: str, vendor_data: Dict[str, Any] = Body(...)):
    try:
        vendor_data = {k: v for k, v in vendor_data.items() if k != "_id" and k != "vid"}
        
        # Validate redirect URLs if provided
        for url_field in ["completeRD", "terminateRD", "quotaRD"]:
            urls = vendor_data.get(url_field, [])
            if urls:
                # Handle both array and string format
                url_list = urls if isinstance(urls, list) else [urls]
                for url in url_list:
                    if url and url.strip():
                        is_valid, error_msg = validate_redirect_url(url.strip(), require_https=False)
                        if not is_valid:
                            raise HTTPException(
                                status_code=400,
                                detail=f"Invalid {url_field} URL: {error_msg}"
                            )
        
        from vendor_activation import activation_problem
        existing = vendors_collection.find_one({"_id": ObjectId(vendor_id)}) or {}
        problem = activation_problem({**existing, **vendor_data})
        if problem:
            raise HTTPException(status_code=400, detail=problem)
        result = vendors_collection.update_one({"_id": ObjectId(vendor_id)}, {"$set": vendor_data})
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Vendor not found")
        return {"message": "Vendor updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Vendor update error: {str(e)}")

@app.delete("/vendors/{vendor_id}")
async def delete_vendor(vendor_id: str):
    """
    Soft delete a panel vendor with safety checks.
    - Blocks if vendor has traffic records
    - Blocks if vendor is linked to a billing vendor
    """
    try:
        # First check if the vendor exists
        vendor = vendors_collection.find_one({"_id": ObjectId(vendor_id)})
        if not vendor:
            raise HTTPException(status_code=404, detail="Vendor not found")
        
        # Safety Check 1: Check for traffic records linked to this vendor
        if url_parameters_collection is not None:
            vid = vendor.get("vid")
            if vid:
                traffic_count = url_parameters_collection.count_documents({"vendorId": vid})
                if traffic_count > 0:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Cannot delete vendor with {traffic_count} traffic records. Archive instead."
                    )
        
        # Safety Check 2: Check if linked to a billing vendor
        linked_billing_id = vendor.get("linked_billing_vendor_id")
        if linked_billing_id:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete vendor linked to billing vendor (ID: {linked_billing_id}). Unlink first."
            )
        
        # Soft delete instead of hard delete
        result = vendors_collection.update_one(
            {"_id": ObjectId(vendor_id)},
            {
                "$set": {
                    "is_deleted": True,
                    "deleted_at": datetime.utcnow(),
                    "status": "deleted"
                }
            }
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Vendor not found")
        return {"message": "Vendor deleted successfully (soft delete)"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Vendor delete error: {str(e)}")
    

def generate_survey_no():
    while True:
        survey_no = str(datetime.utcnow().microsecond % 100000).zfill(5)
        if not projects_collection.find_one({"surveyNo": survey_no}):
            return survey_no
        
# Project link fields that become an HTTP redirect target for a respondent.
# /cpx/redirect reads liveLink and falls back to clientLink, so both are checked:
# a bad scheme in either one 400s the respondent instead of reaching the survey.
_PROJECT_LINK_FIELDS = (("liveLink", "Live Link"), ("clientLink", "Client Link"))


def _validate_project_links(project_data: Dict[str, Any]) -> None:
    """
    Reject a project link whose scheme is not exactly http or https.

    A project was saved with "ttps://vseinfotech.com/..." - a typo for https -
    and every respondent routed to it got a 400 from /cpx/redirect instead of
    the survey, because urlparse reads "ttps" as a valid-looking scheme.

    Deliberately NO auto-repair. These values are redirect targets; silently
    rewriting one hides bad data rather than fixing it, and a guessed scheme on
    a redirect is exactly the kind of thing that should stay explicit.

    An empty value is allowed - projects are routinely created before the link
    exists, and /cpx/redirect reports a missing link as its own distinct error.
    """
    for field, label in _PROJECT_LINK_FIELDS:
        raw = project_data.get(field)
        if raw is None:
            continue
        raw = str(raw)
        if not raw.strip():
            continue

        if raw != raw.strip():
            raise HTTPException(
                status_code=400,
                detail=f"{label} ({field}): remove the whitespace around the URL.",
            )

        scheme = urlparse(raw).scheme
        if scheme not in ("http", "https"):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"{label} ({field}): must start with http:// or https:// - "
                    f"got '{scheme or 'no scheme'}'."
                ),
            )


@app.post("/projects/", dependencies=[Depends(verify_session)])  # login required (2026-10-02)
async def create_project(project_data: Dict[str, Any] = Body(...)):
    try:
        # Validate required fields
        if not project_data.get("projectName") or not project_data["projectName"].strip():
            raise HTTPException(status_code=400, detail="Project name is required")
        if not project_data.get("salesPerson") or not project_data["salesPerson"].strip():
            raise HTTPException(status_code=400, detail="Sales person is required")
        if not project_data.get("client") or not project_data["client"].strip():
            raise HTTPException(status_code=400, detail="Client is required")

        _validate_project_links(project_data)

        # Adding a vendor to an existing project POSTs a copy of that project's
        # form. Its _id used to be inserted verbatim as a *string* _id (a phantom
        # twin that edits never reach, and the next copy 500s on duplicate key),
        # and its entryLink kept the old project's pid. Server owns these fields.
        for server_field in ("_id", "id", "surveyNo", "createdAt", "updatedAt",
                             "is_deleted", "deleted_at", "merged_into"):
            project_data.pop(server_field, None)

        project_data["surveyNo"] = generate_survey_no()
        project_data["createdAt"] = datetime.utcnow()
        entry_link = project_data.get("entryLink")
        if isinstance(entry_link, str) and "pid=" in entry_link:
            project_data["entryLink"] = re.sub(r"pid=[^&]*", f"pid={project_data['surveyNo']}", entry_link)
        result = projects_collection.insert_one(project_data)
        project_data["_id"] = str(result.inserted_id)
        # Qualifications from the RFQ email when it has a target group (never blocks the save)
        import asyncio as _asyncio
        from services import qualification_autofill
        _asyncio.create_task(qualification_autofill.fill_by_id(project_data["_id"]))
        return {"message": "Project created successfully", "project": project_data}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Project creation error: {str(e)}")

@app.get("/projects/",dependencies=[Depends(verify_session)])
async def get_projects():
    import asyncio as _asyncio
    try:
        def _fetch():
            docs = list(projects_collection.find({"is_deleted": {"$ne": True}}))
            for p in docs:
                p["_id"] = str(p["_id"])
            return docs
        projects = await _asyncio.to_thread(_fetch)
        return {"projects": projects}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Fetch projects error: {str(e)}")

# Alias for /projects (without trailing slash)
@app.get("/projects", dependencies=[Depends(verify_session)])
async def get_projects_no_slash():
    """Alias for /projects/ - GET projects"""
    return await get_projects()

@app.post("/projects", dependencies=[Depends(verify_session)])  # login required (2026-10-02)
async def create_project_no_slash(project_data: Dict[str, Any] = Body(...)):
    """Alias for /projects/ - POST project"""
    return await create_project(project_data=project_data)

@app.get("/projects/{project_id}", dependencies=[Depends(verify_session)])
async def get_project_by_id(project_id: str):
    """One project. The project detail page used to download every project
    just to pick one out."""
    try:
        oid = ObjectId(project_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Project not found")
    import asyncio as _asyncio
    doc = await _asyncio.to_thread(projects_collection.find_one, {"_id": oid, "is_deleted": {"$ne": True}})
    if not doc:
        raise HTTPException(status_code=404, detail="Project not found")
    doc["_id"] = str(doc["_id"])
    return {"project": doc}

@app.put("/projects/{project_id}", dependencies=[Depends(verify_session)])  # login required (2026-10-02)
async def update_project(project_id: str, project_data: Dict[str, Any] = Body(...)):
    try:
        project_data = {k: v for k, v in project_data.items() if k not in ["_id", "surveyNo"]}
        _validate_project_links(project_data)
        result = projects_collection.update_one({"_id": ObjectId(project_id)}, {"$set": project_data})
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Project not found")
        # A classic link set live makes the survey and project it belongs to live.
        if "projectStatus" in project_data:
            from routers import ops_surveys as _ops
            _ops.on_legacy_status_change(project_id, project_data.get("projectStatus"), "classic")
        # Saved from the Qualifications page (qualificationManual) = the team's own;
        # otherwise fill whatever the RFQ email has that is still empty.
        if not project_data.get("qualificationManual"):
            import asyncio as _asyncio
            from services import qualification_autofill
            _asyncio.create_task(qualification_autofill.fill_by_id(project_id))
        return {"message": "Project updated successfully"}
    except HTTPException:
        # Without this the bare handler below swallowed every deliberate status:
        # the 404 above, and now the link-validation 400, both surfaced as 500s.
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Project update error: {str(e)}")

@app.delete("/projects/{project_id}", dependencies=[Depends(verify_session)])  # login required (2026-10-02)
async def delete_project(project_id: str):
    """
    Soft delete a project with cascade validation.
    Checks for linked invoices, bills, and expenses before deletion.
    P0.13: Project Soft Delete with Cascade Validation
    """
    try:
        # First check if project exists
        project = projects_collection.find_one({"_id": ObjectId(project_id)})
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        
        # Import finance collections for cascade validation
        finance_db = client["finance_db"]
        invoices_collection = finance_db["invoices"]
        bills_collection = finance_db["bills"]
        expenses_collection = finance_db["expenses"]
        
        # Check for linked invoices (excluding soft-deleted)
        linked_invoices = invoices_collection.count_documents({
            "project_id": project_id,
            "is_deleted": {"$ne": True}
        })
        if linked_invoices > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete project with {linked_invoices} linked invoice(s). Delete or unlink invoices first."
            )
        
        # Check for linked bills (excluding soft-deleted)
        linked_bills = bills_collection.count_documents({
            "project_id": project_id,
            "is_deleted": {"$ne": True}
        })
        if linked_bills > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete project with {linked_bills} linked bill(s). Delete or unlink bills first."
            )
        
        # Check for linked expenses (excluding soft-deleted)
        linked_expenses = expenses_collection.count_documents({
            "project_id": project_id,
            "is_deleted": {"$ne": True}
        })
        if linked_expenses > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete project with {linked_expenses} linked expense(s). Delete or unlink expenses first."
            )
        
        # Soft delete - set is_deleted flag instead of removing
        result = projects_collection.update_one(
            {"_id": ObjectId(project_id)},
            {
                "$set": {
                    "is_deleted": True,
                    "deleted_at": datetime.utcnow(),
                    "projectStatus": "Deleted"
                }
            }
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Project not found")
        
        return {"message": "Project deleted successfully (soft delete)"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Project delete error: {str(e)}")
