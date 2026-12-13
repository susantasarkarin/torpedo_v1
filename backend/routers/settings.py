"""
Settings Router - Handles application settings management
"""
from fastapi import APIRouter, Body, HTTPException, Request
from typing import Dict, Any
from datetime import datetime
import os
import time
from pathlib import Path
from dotenv import load_dotenv
# Import email safety module for kill switch status
from campaigns.email_safety import get_email_status
# Load env
load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)

# Simple in-memory settings cache (TTL: 60 seconds)
_settings_cache: Dict[str, Any] = {}
_settings_cache_ts: Dict[str, float] = {}
_SETTINGS_CACHE_TTL = 60  # seconds

router = APIRouter(
    prefix="/settings",
    tags=["settings"]
)

# MongoDB connection
# Shared pooled client (TOR-12). This module built its own MongoClient at
# import time with socketTimeoutMS=8000; the shared pool uses 20000, which is
# more forgiving, not less. Everything else (serverSelection/connect timeouts)
# matches, and the pool is capped at maxPoolSize=30 instead of pymongo's
# default 100 — which is the whole point on a 2 GB box shared with mongod.
from database import get_client
mongo_client = get_client()
settings_db = mongo_client["torpedo_settings"]
app_settings_collection = settings_db["app_settings"]
survey_filter_collection = settings_db["survey_filters"]



def get_settings_by_key(key: str) -> Dict[str, Any]:
    """Get settings by key from MongoDB, with in-memory cache (TTL 60s)"""
    now = time.time()
    if key in _settings_cache and now - _settings_cache_ts.get(key, 0) < _SETTINGS_CACHE_TTL:
        return _settings_cache[key]
    try:
        settings = app_settings_collection.find_one({"_id": key}, max_time_ms=5000)
        if settings:
            settings.pop("_id", None)
            _settings_cache[key] = settings
            _settings_cache_ts[key] = now
            return settings
        _settings_cache[key] = {}
        _settings_cache_ts[key] = now
        return {}
    except Exception as e:
        print(f"Error fetching settings for {key}: {e}")
        return {}


def save_settings_by_key(key: str, data: Dict[str, Any]) -> bool:
    """Save settings by key to MongoDB"""
    try:
        app_settings_collection.update_one(
            {"_id": key},
            {"$set": {**data, "last_updated": datetime.utcnow()}},
            upsert=True
        )
        # Invalidate cache on save
        _settings_cache.pop(key, None)
        _settings_cache_ts.pop(key, None)
        return True
    except Exception as e:
        print(f"Error saving settings for {key}: {e}")
        return False


# ============================================
# Application Settings (Env-like variables)
# ============================================

@router.get("/app")
async def get_app_settings(request: Request = None) -> Dict[str, Any]:
    """
    Get all application settings (equivalent to env variables)
    Returns configured values from database, with fallback to env vars
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        # Get stored settings
        stored = get_settings_by_key("app_config")
        
        # Define all configurable settings with their defaults from env
        # Note: SESSION_SECRET is server-side only for signing session tokens.
        # It is loaded from environment variables and not user-editable.
        settings = {
            "mongo_uri": stored.get("mongo_uri", os.getenv("MONGO_URI", "")),
            "cpx_app_id": stored.get("cpx_app_id", os.getenv("CPX_APP_ID", "")),
            "cpx_ext_user_id": stored.get("cpx_ext_user_id", os.getenv("CPX_EXT_USER_ID", "")),
            "cpx_secure_hash_key": stored.get("cpx_secure_hash_key", os.getenv("CPX_SECURE_HASH_KEY", "")),
            "cpx_api_timeout": stored.get("cpx_api_timeout", int(os.getenv("CPX_API_TIMEOUT", "30"))),
            "anthropic_api_key": stored.get("anthropic_api_key", os.getenv("ANTHROPIC_API_KEY", "")),
            "google_sheets_service_account": stored.get("google_sheets_service_account", os.getenv("GOOGLE_SHEETS_SERVICE_ACCOUNT", "")),
            # Skrapp.io API keys (3 accounts, 150 searches/month each)
            "skrapp_api_key_1": stored.get("skrapp_api_key_1", os.getenv("SKRAPP_API_KEY_1", "")),
            "skrapp_api_key_2": stored.get("skrapp_api_key_2", os.getenv("SKRAPP_API_KEY_2", "")),
            "skrapp_api_key_3": stored.get("skrapp_api_key_3", os.getenv("SKRAPP_API_KEY_3", "")),
        }
        
        # Mask sensitive fields for display
        masked_settings = {**settings}
        sensitive_fields = [
            "cpx_secure_hash_key",
            "anthropic_api_key",
            "google_sheets_service_account",
            "skrapp_api_key_1", "skrapp_api_key_2", "skrapp_api_key_3"
        ]
        for field in sensitive_fields:
            if masked_settings.get(field):
                value = str(masked_settings[field])
                if len(value) > 8:
                    masked_settings[field + "_masked"] = value[:4] + "*" * (len(value) - 8) + value[-4:]
                else:
                    masked_settings[field + "_masked"] = "*" * len(value)
        
        return {
            "settings": masked_settings,
            "last_updated": stored.get("last_updated")
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching app settings: {str(e)}")


@router.post("/app")
async def save_app_settings(
    settings: Dict[str, Any] = Body(...),
    request: Request = None
) -> Dict[str, Any]:
    """
    Save application settings to database
    
    Body:
    {
        "mongo_uri": "...",
        "cpx_app_id": "...",
        ...
    }
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        # Validate and sanitize settings
        # Note: session_secret is intentionally excluded - it's server-side only
        allowed_keys = [
            "mongo_uri",
            "cpx_app_id", "cpx_ext_user_id", "cpx_secure_hash_key", "cpx_api_timeout",
            "anthropic_api_key",
            # Legacy Gemini keys (kept for backward compat)
            "gemini_api_key_1", "gemini_api_key_2", "gemini_api_key_3", "gemini_api_key_4",
            "gemini_api_key_5", "gemini_api_key_6", "gemini_api_key_7",
            "google_sheets_service_account",
            "skrapp_api_key_1", "skrapp_api_key_2", "skrapp_api_key_3"
        ]
        
        filtered_settings = {k: v for k, v in settings.items() if k in allowed_keys and v is not None}
        
        if not filtered_settings:
            raise HTTPException(status_code=400, detail="No valid settings provided")
        
        # Get existing settings and merge
        existing = get_settings_by_key("app_config")
        merged = {**existing, **filtered_settings}
        
        success = save_settings_by_key("app_config", merged)
        
        if not success:
            raise HTTPException(status_code=500, detail="Failed to save settings")
        
        return {"message": "Settings saved successfully", "updated_keys": list(filtered_settings.keys())}
    
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error saving app settings: {str(e)}")


# ============================================
# Survey Filter Settings
# ============================================

@router.get("/survey-filters")
async def get_survey_filter_settings(request: Request = None) -> Dict[str, Any]:
    """
    Get survey filter settings (Min CPI, Deletion Period)
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        stored = get_settings_by_key("survey_filters")
        
        # Default filter values
        filters = {
            "min_cpi": stored.get("min_cpi", 1.0),  # Minimum Cost Per Interview in dollars
            "deletion_period_days": stored.get("deletion_period_days", 7),  # Days before surveys are deleted
            "auto_refresh_enabled": stored.get("auto_refresh_enabled", True),
            "refresh_interval_seconds": stored.get("refresh_interval_seconds", 60),
        }
        
        return {
            "filters": filters,
            "last_updated": stored.get("last_updated")
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching survey filters: {str(e)}")


@router.post("/survey-filters")
async def save_survey_filter_settings(
    filters: Dict[str, Any] = Body(...),
    request: Request = None
) -> Dict[str, Any]:
    """
    Save survey filter settings
    
    Body:
    {
        "min_cpi": 1.0,
        "deletion_period_days": 7,
        "auto_refresh_enabled": true,
        "refresh_interval_seconds": 60
    }
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        allowed_keys = ["min_cpi", "deletion_period_days", "auto_refresh_enabled", "refresh_interval_seconds"]
        filtered = {k: v for k, v in filters.items() if k in allowed_keys and v is not None}
        
        # Validation
        if "min_cpi" in filtered:
            filtered["min_cpi"] = max(0.01, min(100, float(filtered["min_cpi"])))
        if "deletion_period_days" in filtered:
            filtered["deletion_period_days"] = max(1, min(30, int(filtered["deletion_period_days"])))
        if "refresh_interval_seconds" in filtered:
            filtered["refresh_interval_seconds"] = max(30, min(3600, int(filtered["refresh_interval_seconds"])))
        
        if not filtered:
            raise HTTPException(status_code=400, detail="No valid filter settings provided")
        
        # Merge with existing
        existing = get_settings_by_key("survey_filters")
        merged = {**existing, **filtered}
        
        success = save_settings_by_key("survey_filters", merged)
        
        if not success:
            raise HTTPException(status_code=500, detail="Failed to save filter settings")
        
        return {"message": "Filter settings saved successfully", "filters": merged}
    
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error saving survey filters: {str(e)}")


# ============================================
# Test Connection Endpoints
# ============================================

@router.post("/test-mongo")
async def test_mongo_connection(
    data: Dict[str, Any] = Body(...),
    request: Request = None
) -> Dict[str, Any]:
    """Test MongoDB connection with given URI"""
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        uri = data.get("mongo_uri", "")
        if not uri:
            raise HTTPException(status_code=400, detail="MongoDB URI is required")
        
        # Try to connect. Deliberate throwaway client: this endpoint tests a
        # caller-supplied URI, so the shared pool cannot be used.
        from pymongo import MongoClient
        test_client = MongoClient(uri, serverSelectionTimeoutMS=5000)
        test_client.admin.command('ping')
        test_client.close()
        
        return {"success": True, "message": "Successfully connected to MongoDB"}
    except HTTPException:
        raise
    except Exception as e:
        return {"success": False, "message": f"Connection failed: {str(e)}"}


@router.post("/test-cpx")
async def test_cpx_credentials(
    data: Dict[str, Any] = Body(...),
    request: Request = None
) -> Dict[str, Any]:
    """Test CPX API credentials"""
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        import requests
        import hashlib
        
        app_id = data.get("cpx_app_id", "")
        ext_user_id = data.get("cpx_ext_user_id", "")
        secure_hash_key = data.get("cpx_secure_hash_key", "")
        
        if not all([app_id, ext_user_id, secure_hash_key]):
            raise HTTPException(status_code=400, detail="All CPX credentials are required")
        
        # Generate request hash
        request_id = f"test_{datetime.utcnow().timestamp()}"
        secure_hash = hashlib.md5(f"{ext_user_id}-{secure_hash_key}".encode()).hexdigest()
        
        # Test API call - Using live-api per CPX documentation
        url = "https://live-api.cpx-research.com/api/get-surveys.php"
        params = {
            "app_id": app_id,
            "ext_user_id": ext_user_id,
            "secure_hash": secure_hash,
            "request_id": request_id,
            "output_method": "api"
        }
        
        response = requests.get(url, params=params, timeout=10)
        
        if response.status_code == 200:
            return {"success": True, "message": "CPX credentials are valid"}
        else:
            return {"success": False, "message": f"CPX API returned status {response.status_code}"}
    
    except HTTPException:
        raise
    except Exception as e:
        return {"success": False, "message": f"Test failed: {str(e)}"}


# ============================================
# Logs Endpoint
# ============================================

@router.get("/logs")
async def get_deployment_logs(
    request: Request = None,
    lines: int = 1000
) -> Dict[str, Any]:
    """
    Get deployment logs from cron-deploy.log file
    
    Query params:
    - lines: Number of lines to return (default: 1000, max: 10000)
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        # Limit lines to prevent memory issues
        lines = min(max(1, int(lines)), 10000)
        
        # Log file path - adjust based on your server setup
        log_file_path = "/var/www/campaign_platform/cron-deploy.log"
        
        # Fallback to relative path if absolute doesn't exist
        if not os.path.exists(log_file_path):
            # Try relative path from backend directory
            backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            log_file_path = os.path.join(backend_dir, "..", "cron-deploy.log")
            log_file_path = os.path.abspath(log_file_path)
        
        if not os.path.exists(log_file_path):
            return {
                "success": False,
                "message": f"Log file not found at {log_file_path}",
                "logs": [],
                "file_path": log_file_path
            }
        
        # Read last N lines from file
        try:
            with open(log_file_path, 'r', encoding='utf-8', errors='ignore') as f:
                all_lines = f.readlines()
                # Get last N lines
                log_lines = all_lines[-lines:] if len(all_lines) > lines else all_lines
                
                # Get file stats
                file_stats = os.stat(log_file_path)
                
                return {
                    "success": True,
                    "logs": log_lines,
                    "total_lines": len(all_lines),
                    "returned_lines": len(log_lines),
                    "file_path": log_file_path,
                    "file_size": file_stats.st_size,
                    "last_modified": datetime.fromtimestamp(file_stats.st_mtime).isoformat()
                }
        except Exception as e:
            return {
                "success": False,
                "message": f"Error reading log file: {str(e)}",
                "logs": [],
                "file_path": log_file_path
            }
    
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching logs: {str(e)}")


# ============================================
# OpenAI Usage Monitoring - COST CONTROL
# ============================================

def _claude_usage_summary(hours: int = 24) -> Dict[str, Any]:
    """Usage summary over ai_governance.ladder_jobs (the ladder's per-attempt log).
    Same {"breakdown": [...]} shape the retired openai_wrapper.token_logger returned."""
    try:
        from datetime import timedelta
        from platform_core import ladder
        gdb = ladder._gov_db()
        since = datetime.utcnow() - timedelta(hours=hours)
        breakdown = []
        for row in gdb["ladder_jobs"].aggregate([
            {"$match": {"at": {"$gte": since}}},
            {"$group": {"_id": {"tier": "$tier", "task": "$task"},
                        "total_input_tokens": {"$sum": {"$ifNull": ["$tokens_in", 0]}},
                        "total_output_tokens": {"$sum": {"$ifNull": ["$tokens_out", 0]}},
                        "total_requests": {"$sum": 1},
                        "total_cost": {"$sum": {"$ifNull": ["$usd", 0]}}}}]):
            breakdown.append({
                "model": row["_id"].get("tier") or "unknown",
                "source": row["_id"].get("task") or "unknown",
                "total_input_tokens": row["total_input_tokens"],
                "total_output_tokens": row["total_output_tokens"],
                "total_requests": row["total_requests"],
                "total_cost": round(float(row["total_cost"] or 0), 6),
            })
        return {"breakdown": breakdown, "period_hours": hours, "provider": "anthropic"}
    except Exception as e:
        return {"breakdown": [], "error": str(e)}


@router.get("/openai/usage")
async def get_openai_usage(request: Request = None, hours: int = 24) -> Dict[str, Any]:
    """
    Get OpenAI API usage statistics for cost monitoring.
    COST CONTROL: Provides visibility into token usage and costs.
    
    Args:
        hours: Number of hours to look back (default 24)
    
    Returns:
        Usage breakdown by model and source with total costs
    """
    try:
        # Verify session
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        summary = _claude_usage_summary(hours=hours)
        
        # Calculate totals
        total_cost = 0.0
        total_input_tokens = 0
        total_output_tokens = 0
        total_requests = 0
        
        breakdown = summary.get("breakdown", [])
        for item in breakdown:
            total_cost += item.get("total_cost", 0)
            total_input_tokens += item.get("total_input_tokens", 0)
            total_output_tokens += item.get("total_output_tokens", 0)
            total_requests += item.get("total_requests", 0)
        
        return {
            "success": True,
            "period_hours": hours,
            "totals": {
                "total_requests": total_requests,
                "total_input_tokens": total_input_tokens,
                "total_output_tokens": total_output_tokens,
                "total_cost_usd": round(total_cost, 4),
                "avg_cost_per_request": round(total_cost / max(total_requests, 1), 6)
            },
            "by_model_and_source": breakdown,
            "cost_control_settings": {
                "kill_switch": os.getenv("DISABLE_AI_CALLS", "false"),
                "default_model": "claude-haiku-5-5",
                "max_output_tokens_default": 300,
                "max_output_tokens_background": 150
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching OpenAI usage: {str(e)}")


@router.get("/openai/usage/daily")
async def get_openai_daily_usage(request: Request = None) -> Dict[str, Any]:
    """Get daily OpenAI usage for the past 7 days."""
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        # Get usage for last 7 days
        usage_db = mongo_client['email_automation']
        usage_collection = usage_db['openai_usage_logs']
        
        from datetime import timedelta
        
        daily_usage = []
        for days_ago in range(7):
            day_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days_ago)
            day_end = day_start + timedelta(days=1)
            
            pipeline = [
                {"$match": {"timestamp": {"$gte": day_start, "$lt": day_end}}},
                {"$group": {
                    "_id": None,
                    "requests": {"$sum": 1},
                    "input_tokens": {"$sum": "$input_tokens"},
                    "output_tokens": {"$sum": "$output_tokens"},
                    "cost": {"$sum": "$cost_usd"}
                }}
            ]
            
            result = list(usage_collection.aggregate(pipeline))
            if result:
                daily_usage.append({
                    "date": day_start.strftime("%Y-%m-%d"),
                    "requests": result[0]["requests"],
                    "input_tokens": result[0]["input_tokens"],
                    "output_tokens": result[0]["output_tokens"],
                    "cost_usd": round(result[0]["cost"], 4)
                })
            else:
                daily_usage.append({
                    "date": day_start.strftime("%Y-%m-%d"),
                    "requests": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cost_usd": 0
                })
        
        return {
            "success": True,
            "daily_usage": daily_usage
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching daily usage: {str(e)}")


# ============================================
# Email Safety Status
# ============================================

@router.get("/email-status")
async def get_email_sending_status() -> Dict[str, Any]:
    """
    Get current email sending status (kill switch and dry-run mode)
    
    Returns:
        - email_sending_enabled: Whether emails can be sent
        - dry_run_mode: If true, emails are simulated only
        - can_send_real_emails: Combined check for actual sending
        - blocked_reason: Reason if sending is blocked
        - environment: Current env var values
    """
    return get_email_status()


# ============================================
# Email Signature Settings
# ============================================

# Collection for email signatures
email_signatures_collection = settings_db["email_signatures"]


@router.get("/email-signatures")
async def get_all_email_signatures(request: Request) -> Dict[str, Any]:
    """Get all email signatures for all configured email accounts"""
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        signatures = list(email_signatures_collection.find({}))
        for sig in signatures:
            sig["_id"] = str(sig["_id"])
        
        return {
            "success": True,
            "signatures": signatures
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching signatures: {str(e)}")


@router.get("/email-signature/{email}")
async def get_email_signature(email: str, request: Request) -> Dict[str, Any]:
    """Get email signature for a specific email address"""
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        signature = email_signatures_collection.find_one({"email": email})
        if signature:
            signature["_id"] = str(signature["_id"])
            return {
                "success": True,
                "email": email,
                "signature": signature.get("signature_html", ""),
                "signature_text": signature.get("signature_text", ""),
                "is_default": signature.get("is_default", False)
            }
        
        return {
            "success": True,
            "email": email,
            "signature": "",
            "signature_text": "",
            "is_default": False
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching signature: {str(e)}")


@router.put("/email-signature/{email}")
async def update_email_signature(
    email: str,
    request: Request,
    data: Dict[str, Any] = Body(...)
) -> Dict[str, Any]:
    """Update or create email signature for a specific email address"""
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        signature_html = data.get("signature_html", data.get("signature", ""))
        signature_text = data.get("signature_text", "")
        is_default = data.get("is_default", False)
        
        # If setting as default, unset other defaults
        if is_default:
            email_signatures_collection.update_many(
                {"email": {"$ne": email}},
                {"$set": {"is_default": False}}
            )
        
        email_signatures_collection.update_one(
            {"email": email},
            {
                "$set": {
                    "email": email,
                    "signature_html": signature_html,
                    "signature_text": signature_text,
                    "is_default": is_default,
                    "updated_at": datetime.utcnow()
                }
            },
            upsert=True
        )
        
        return {
            "success": True,
            "message": f"Signature updated for {email}"
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating signature: {str(e)}")


@router.delete("/email-signature/{email}")
async def delete_email_signature(email: str, request: Request) -> Dict[str, Any]:
    """Delete email signature for a specific email address"""
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        result = email_signatures_collection.delete_one({"email": email})
        
        if result.deleted_count > 0:
            return {
                "success": True,
                "message": f"Signature deleted for {email}"
            }
        else:
            return {
                "success": False,
                "message": f"No signature found for {email}"
            }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting signature: {str(e)}")


# ============================================
# Cost Analytics - API Usage Monitoring
# ============================================


# ============================================
# AI Prompts Management
# ============================================


# ============================================
# API Prompt Documentation
# ============================================


# ============================================
# CPX Diagnostic Endpoints
# ============================================

@router.get("/cpx-filters")
async def get_cpx_filter_settings(request: Request = None) -> Dict[str, Any]:
    """
    Get CPX survey filter settings for diagnostic purposes.
    
    Shows current filter values (max_loi, min_cpi, min_ir) that affect
    which CPX surveys are available to users. Over-restrictive filters
    may cause high screenout rates in lower-CPI markets like India.
    """
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        # Get filter settings from survey_filters document
        filters = app_settings_collection.find_one({"_id": "survey_filters"})
        
        # Default values
        defaults = {
            "max_loi": 20,
            "min_cpi": 1.0,
            "min_ir": 0,
            "deletion_period_days": 7,
            "auto_refresh_enabled": True,
            "refresh_interval_seconds": 60
        }
        
        if filters:
            current_settings = {
                "max_loi": filters.get("max_loi", defaults["max_loi"]),
                "min_cpi": filters.get("min_cpi", defaults["min_cpi"]),
                "min_ir": filters.get("min_ir", defaults["min_ir"]),
                "deletion_period_days": filters.get("deletion_period_days", defaults["deletion_period_days"]),
                "auto_refresh_enabled": filters.get("auto_refresh_enabled", defaults["auto_refresh_enabled"]),
                "refresh_interval_seconds": filters.get("refresh_interval_seconds", defaults["refresh_interval_seconds"]),
                "last_updated": filters.get("last_updated", "never").isoformat() if hasattr(filters.get("last_updated", "never"), 'isoformat') else str(filters.get("last_updated", "never"))
            }
        else:
            current_settings = defaults.copy()
            current_settings["last_updated"] = "never (using defaults)"
        
        # Market analysis
        analysis = {
            "india_market_analysis": {
                "typical_cpi_range": "$0.10 - $0.50",
                "current_min_cpi": current_settings["min_cpi"],
                "impact": "HIGH - Most India surveys filtered out" if current_settings["min_cpi"] > 0.3 else "LOW - India surveys should pass filter",
                "recommendation": "Set min_cpi to 0.10 or lower for India traffic" if current_settings["min_cpi"] > 0.3 else "Filter settings OK for India"
            },
            "us_market_analysis": {
                "typical_cpi_range": "$0.50 - $2.00",
                "current_min_cpi": current_settings["min_cpi"],
                "impact": "LOW" if current_settings["min_cpi"] <= 1.0 else "MEDIUM - Some US surveys filtered out",
                "recommendation": "Current settings acceptable for US market"
            },
            "loi_analysis": {
                "current_max_loi": current_settings["max_loi"],
                "impact": "LOW" if current_settings["max_loi"] >= 15 else "HIGH - Many surveys filtered out",
                "recommendation": "Max LOI of 15-20 minutes is reasonable" if current_settings["max_loi"] >= 15 else "Consider increasing max_loi to 15-20 minutes"
            }
        }
        
        return {
            "success": True,
            "current_settings": current_settings,
            "defaults": defaults,
            "market_analysis": analysis,
            "diagnosis": (
                "POTENTIAL ISSUE: min_cpi filter is too restrictive for India market. "
                "India surveys typically pay $0.10-$0.50. Consider lowering min_cpi to 0.10."
            ) if current_settings["min_cpi"] > 0.3 else (
                "Filter settings appear reasonable for multi-region traffic."
            )
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching CPX filter settings: {str(e)}")


@router.post("/cpx-filters")
async def update_cpx_filter_settings(
    request: Request,
    data: Dict[str, Any] = Body(...)
) -> Dict[str, Any]:
    """
    Update CPX survey filter settings.
    
    Adjusts max_loi, min_cpi, min_ir values that control which
    CPX surveys are available to users.
    """
    try:
        session_id = request.headers.get("Authorization")
        if not session_id:
            raise HTTPException(status_code=401, detail="Missing session token")
        
        # Validate inputs
        allowed_fields = ["max_loi", "min_cpi", "min_ir", "deletion_period_days", "auto_refresh_enabled", "refresh_interval_seconds"]
        update_data = {k: v for k, v in data.items() if k in allowed_fields}
        
        if not update_data:
            raise HTTPException(status_code=400, detail="No valid fields to update. Allowed: " + ", ".join(allowed_fields))
        
        # Add timestamp
        update_data["last_updated"] = datetime.utcnow()
        
        # Update in MongoDB
        result = app_settings_collection.update_one(
            {"_id": "survey_filters"},
            {"$set": update_data},
            upsert=True
        )
        
        # Get updated settings
        updated = app_settings_collection.find_one({"_id": "survey_filters"})
        
        return {
            "success": True,
            "message": "CPX filter settings updated",
            "updated_fields": list(update_data.keys()),
            "current_settings": {
                "max_loi": updated.get("max_loi"),
                "min_cpi": updated.get("min_cpi"),
                "min_ir": updated.get("min_ir"),
                "deletion_period_days": updated.get("deletion_period_days"),
                "auto_refresh_enabled": updated.get("auto_refresh_enabled"),
                "refresh_interval_seconds": updated.get("refresh_interval_seconds"),
            }
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating CPX filter settings: {str(e)}")
