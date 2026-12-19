#!/usr/bin/env python3
"""
UNIFIED WATCHDOG SCRIPT
=======================

This script runs as a cron job to ensure all background services are running:
1. Gmail sync - Syncs all mailboxes for new emails
(CPX and Cint checks removed 2026-12-19: that business ended.)

Run via cron every 5-10 minutes:
    */5 * * * * cd /var/www/campaign_platform/backend && ./venv/bin/python scripts/watchdog.py >> /var/log/campaign_watchdog.log 2>&1
"""
import sys
import os
import asyncio
from datetime import datetime

# Set up path for imports - use venv
BACKEND_PATH = "/var/www/campaign_platform/backend"
sys.path.insert(0, BACKEND_PATH)
os.chdir(BACKEND_PATH)

# Load environment variables (try with dotenv if available, otherwise from .env file manually)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    # Manually load .env if dotenv not available
    env_file = os.path.join(BACKEND_PATH, ".env")
    if os.path.exists(env_file):
        with open(env_file) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ[key.strip()] = value.strip()

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017/")


def log(level: str, component: str, message: str):
    """Structured logging"""
    timestamp = datetime.utcnow().isoformat()
    print(f"[{timestamp}] [{level}] [{component}] {message}")


def sync_gmail():
    """Sync all Gmail mailboxes for new emails"""
    log("INFO", "Gmail", "Starting sync for all mailboxes...")
    
    try:
        from app.services.gmail_workspace_service import GmailWorkspaceService
        
        service = GmailWorkspaceService(mongo_uri=MONGO_URI)
        service.load_service_account()
        
        mailboxes = service.list_mailboxes()
        log("INFO", "Gmail", f"Found {len(mailboxes)} mailboxes")
        
        total_synced = 0
        for mb in mailboxes:
            try:
                # Incremental sync, fetch up to 1000 new messages
                result = service.sync_mailbox(mb["id"], max_results=1000, full_sync=False)
                new_count = result.get("new_emails", 0)
                total_synced += new_count
                if new_count > 0:
                    log("INFO", "Gmail", f"  {mb['email']}: +{new_count} new emails")
            except Exception as e:
                log("ERROR", "Gmail", f"  {mb['email']}: {e}")
        
        log("INFO", "Gmail", f"Sync complete: {total_synced} new emails")
        return total_synced
        
    except ImportError:
        log("WARN", "Gmail", "Gmail Workspace Service not available")
        return 0
    except Exception as e:
        log("ERROR", "Gmail", f"Sync failed: {e}")
        return 0


def main():
    """Run all watchdog checks"""
    log("INFO", "Watchdog", "=" * 50)
    log("INFO", "Watchdog", "Starting watchdog checks...")
    log("INFO", "Watchdog", "=" * 50)
    
    # 1. Gmail sync
    gmail_count = sync_gmail()
    
    
    # Summary
    log("INFO", "Watchdog", "=" * 50)
    log("INFO", "Watchdog", f"SUMMARY: Gmail={gmail_count} new")
    log("INFO", "Watchdog", "=" * 50)


if __name__ == "__main__":
    main()
