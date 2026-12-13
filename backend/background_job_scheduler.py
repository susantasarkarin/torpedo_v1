"""
Background jobs that run inside the backend: Cint survey clean-up, mail
classification and backfill, website posts, vendor sync, new records into the
record list, and the mail pool figures.
"""

import asyncio
import logging
from dotenv import load_dotenv
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ============== GLOBAL SCHEDULER ==============

_scheduler = None
_scheduler_initialized = False


def get_scheduler() -> AsyncIOScheduler:
    """Get or create the global scheduler instance"""
    global _scheduler
    if _scheduler is None:
        # misfire_grace_time defaulted to 1s, so any run that started a second
        # late was dropped (Mail Segregation 164x, Email Classification 156x in
        # two days, 2026-11-30). Late runs now still run, up to 15 min late.
        _scheduler = AsyncIOScheduler(job_defaults={"misfire_grace_time": 900, "coalesce": True})
    return _scheduler


def is_scheduler_running() -> bool:
    """Check if scheduler is running"""
    global _scheduler
    return _scheduler is not None and _scheduler.running


# ============== SCHEDULER INITIALIZATION ==============

def initialize_scheduler(loop=None):
    """
    Initialize and start the background scheduler
    
    Call this once when the FastAPI app starts
    """
    global _scheduler_initialized
    
    if _scheduler_initialized:
        logger.info("[Scheduler] Already initialized")
        return
    
    try:
        scheduler = get_scheduler()
        
        # CINT survey pool cleanup every 5 minutes
        # Refreshes offerwall cache + marks stale surveys inactive in DB
        try:
            from tasks.cint_survey_cleanup import async_cint_survey_cleanup
            
            scheduler.add_job(
                async_cint_survey_cleanup,
                CronTrigger(minute="*/5"),
                id="cint_survey_cleanup",
                name="CINT Survey Pool Cleanup",
                max_instances=1
            )
            logger.info("[Scheduler] Added CINT survey pool cleanup (every 5 min)")
        except Exception as e:
            logger.warning(f"[Scheduler] Could not add CINT cleanup job: {e}")
        
        # Email metadata classification — classify inbound Gmail Workspace emails
        # via AI and auto-move CLIENT/VENDOR leads to sales leads every 2 hours.
        # Supersedes the old mail_pool_extraction (regex-only) job.
        try:
            from leads.email_processor import EmailProcessor

            async def _run_email_metadata_classification():
                try:
                    processor = EmailProcessor()
                    result = processor.process_batch_from_metadata(limit=100, since_hours=2)
                    logger.info(
                        f"[Scheduler/EmailClassifier] processed={result.get('total_processed', 0)} "
                        f"auto_moved={result.get('auto_moved_to_leads', 0)} "
                        f"errors={len(result.get('errors', []))}"
                    )
                except Exception as _e:
                    logger.error(f"[Scheduler/EmailClassifier] Error: {_e}")

            scheduler.add_job(
                _run_email_metadata_classification,
                "interval",
                hours=2,
                id="email_metadata_classification",
                name="Gmail Email Classification & Lead Extraction",
                max_instances=1,
            )
            logger.info("[Scheduler] Added Gmail email classification job (every 2h)")
        except Exception as e:
            logger.warning(f"[Scheduler] Could not add email classification job: {e}")

        # Company-site blog posts -> Marketing > Websites, with visits; new posts to search engines.
        try:
            def _run_site_posts_sync():
                try:
                    from marketing import site_posts
                    rep = site_posts.sync()
                    if rep.get("new"):
                        logger.info(f"[Scheduler/SitePosts] new posts: {rep['new']}")
                except Exception as _e:
                    logger.error(f"[Scheduler/SitePosts] Error: {_e}")

            scheduler.add_job(_run_site_posts_sync, "interval", minutes=30, id="site_posts_sync",
                              name="Website blog posts + visits sync", max_instances=1)
            logger.info("[Scheduler] Added website blog posts sync (every 30 min)")
        except Exception as e:
            logger.warning(f"[Scheduler] Could not add website blog posts sync: {e}")

        # Sales leads marked vendor -> Vendor > Leads (owner 2026-12-04).
        try:
            def _run_vendor_marked_sync():
                try:
                    from database import get_client
                    from leads.vendor_module import sync_owner_clients_back, sync_vendor_marked
                    db = get_client()["email_automation"]
                    rep = sync_vendor_marked(db)
                    if rep.get("moved"):
                        logger.info(f"[Scheduler/VendorSync] {rep}")
                    # owner-reviewed clients never stay in Vendor > Leads (2026-12-05)
                    back = sync_owner_clients_back(db)
                    if back.get("returned") or back.get("created"):
                        logger.info(f"[Scheduler/VendorSync] clients back to Sales: {back}")
                except Exception as _e:
                    logger.error(f"[Scheduler/VendorSync] Error: {_e}")

            scheduler.add_job(_run_vendor_marked_sync, "interval", minutes=30, id="vendor_marked_sync",
                              name="Vendor-marked sales leads -> Vendor Leads", max_instances=1)
            logger.info("[Scheduler] Added vendor-marked leads sync (every 30 min)")
        except Exception as e:
            logger.warning(f"[Scheduler] Could not add vendor-marked leads sync: {e}")

        # Mail pool backfill — drain unprocessed inbound emails via rule-based extraction.
        # Runs every 15 minutes, processes 1000 records per run.
        # Uses ai_is_sales_lead pre-filter (no new AI calls) to skip non-leads cheaply.
        try:
            import threading as _threading

            def _run_mailpool_backfill_sync():
                try:
                    from sales.mail_pool_extractor import extract_leads_from_existing_pool
                    result = extract_leads_from_existing_pool(limit=1000)
                    logger.info(
                        f"[Scheduler/MailPool] inserted={result.get('inserted', 0)} "
                        f"skipped_excluded={result.get('skipped_excluded', 0)} "
                        f"skipped_duplicate={result.get('skipped_duplicate', 0)} "
                        f"errors={result.get('errors', 0)}"
                    )
                except Exception as _e:
                    logger.error(f"[Scheduler/MailPool] Error: {_e}")

            async def _run_mailpool_backfill():
                _threading.Thread(target=_run_mailpool_backfill_sync, daemon=True).start()

            scheduler.add_job(
                _run_mailpool_backfill,
                CronTrigger(minute="*/15"),
                id="mailpool_backfill",
                name="Mail Pool Lead Backfill (rule-based)",
                max_instances=1,
            )
            logger.info("[Scheduler] Added mail pool backfill job (every 15 min)")
        except Exception as e:
            logger.warning(f"[Scheduler] Could not add mail pool backfill job: {e}")

        # Records that arrived as leads_raw (Gmail, forms) -> the record list, every 5 minutes
        try:
            from leads.canonical_ingestion import sync_to_enriched, compute_icp_basket
            from database import get_async_collection

            def _classify_leads_sync():
                try:
                    import datetime as _dt
                    from db import legacy as _legacy_db
                    _col_raw = _legacy_db()["leads_raw"]
                    _col_enriched = _legacy_db()["leads_enriched"]

                    query = {"classification_status": {"$in": ["Pending", "pending"]}}
                    total = _col_raw.count_documents(query)
                    if total == 0:
                        return

                    classified = 0
                    failed = 0
                    BATCH = 500
                    skip = 0
                    while True:
                        batch = list(_col_raw.find(query).skip(skip).limit(BATCH))
                        if not batch:
                            break
                        for doc in batch:
                            lead_id = str(doc["_id"])
                            try:
                                sync_to_enriched(doc, lead_id)
                                _col_raw.update_one(
                                    {"_id": doc["_id"]},
                                    {"$set": {
                                        "classification_status": "Classified",
                                        "classified_at": _dt.datetime.utcnow(),
                                        "classification_attempts": doc.get("classification_attempts", 0) + 1,
                                        "last_error": None,
                                    }}
                                )
                                classified += 1
                            except Exception as _le:
                                attempts = doc.get("classification_attempts", 0) + 1
                                _col_raw.update_one(
                                    {"_id": doc["_id"]},
                                    {"$set": {
                                        "classification_status": "Failed" if attempts >= 3 else "Pending",
                                        "classification_attempts": attempts,
                                        "last_error": str(_le),
                                        "last_attempt_at": _dt.datetime.utcnow(),
                                    }}
                                )
                                failed += 1
                        skip += BATCH

                    logger.info(
                        f"[Scheduler/LeadClassifier] classified={classified} failed={failed} "
                        f"(of {total} pending)"
                    )

                    # After classifying, immediately sync new leads into active cold outreach
                    # campaigns. Goes through run_enrollment_sync so it shares the lock with
                    # the scheduled sync — this fires every 5 min when leads are flowing and
                    # would otherwise run a second concurrent scan on top of that job's.
                    if classified > 0:
                        try:
                            from routers.cold_outreach_router import run_enrollment_sync
                            _res = run_enrollment_sync("lead-classifier")
                            logger.info(
                                f"[Scheduler/LeadClassifier] Cold outreach enrollment sync after "
                                f"{classified} new classifications: {_res}"
                            )
                        except Exception as _enroll_err:
                            logger.warning(f"[Scheduler/LeadClassifier] Enrollment sync skipped: {_enroll_err}")
                except Exception as _e:
                    logger.error(f"[Scheduler/LeadClassifier] Error: {_e}")

            async def _run_lead_classification():
                # Blocking pymongo work must stay off the event loop,
                # otherwise HTTP requests starve while leads are processed.
                await asyncio.to_thread(_classify_leads_sync)

            scheduler.add_job(
                _run_lead_classification,
                "interval",
                minutes=5,
                id="rule_based_lead_classification",
                name="New records into the record list",
                max_instances=1,
            )
            logger.info("[Scheduler] Added rule-based lead classification job (every 5 min)")
        except Exception as e:
            logger.warning(f"[Scheduler] Could not add lead classification job: {e}")

        # Mail pool stats cache — pre-compute stats every 15 minutes (lightweight background job)
        try:
            from routers.gmail import _compute_and_persist_mail_pool_stats

            async def _run_mail_pool_stats():
                try:
                    import threading
                    threading.Thread(target=_compute_and_persist_mail_pool_stats, daemon=True).start()
                except Exception as _e:
                    logger.error(f"[Scheduler/MailPoolStats] Error: {_e}")

            scheduler.add_job(
                _run_mail_pool_stats,
                "interval",
                minutes=15,
                id="mail_pool_stats_cache",
                name="Mail Pool Stats Cache Refresh",
                max_instances=1,
            )
            logger.info("[Scheduler] Added mail pool stats cache refresh (every 15 min)")
        except Exception as e:
            logger.warning(f"[Scheduler] Could not add mail pool stats job: {e}")

        # Panel invitation jobs are NOT registered here. They are owned by
        # Celery beat (see celery_app.py: 'panel-daily-invitations' at 03:30
        # UTC and 'panel-daily-login-invitations' at 04:30 UTC, i.e. 9/10 AM
        # in the panel's Asia/Kolkata send timezone).
        #
        # This module used to register a second copy of both at 9/10 AM *UTC*.
        # Two schedulers ran the same batches ~5.5h apart each day; only the
        # same-day dedupe in send_bulk_invitations kept it from double-sending,
        # and the redundant afternoon run was doing the full eligibility scan
        # again for nothing. Removed 2026-08-02 — Celery beat is the single
        # owner, and it is timezone-anchored correctly.

        # Start scheduler
        if not scheduler.running:
            # scheduler.start() is synchronous in APScheduler
            scheduler.start()
            
            logger.info("[Scheduler] ✅ Background scheduler started successfully")
            logger.info("[Scheduler] Jobs scheduled:")
            for job in scheduler.get_jobs():
                logger.info(f"  - {job.name} ({job.id})")
        
        _scheduler_initialized = True
        
    except Exception as e:
        logger.error(f"[Scheduler] Error initializing scheduler: {e}")
        raise


def shutdown_scheduler():
    """Shutdown the scheduler gracefully"""
    global _scheduler
    
    if _scheduler and _scheduler.running:
        try:
            _scheduler.shutdown()
            logger.info("[Scheduler] ✅ Scheduler shutdown complete")
        except Exception as e:
            logger.error(f"[Scheduler] Error shutting down: {e}")


# ============== ERROR TRACKING ==============


if __name__ == "__main__":
    # For testing
    print("Background Job Scheduler Module")
    print("================================")
    print("\nThis module is meant to be imported and used by the FastAPI app.")
    print("It provides automatic job recovery, monitoring, and cleanup.")
    print("\nUsage:")
    print("  from background_job_scheduler import initialize_scheduler, shutdown_scheduler")
    print("  ")
    print("  # In FastAPI startup event:")
    print("  initialize_scheduler()")
    print("  ")
    print("  # In FastAPI shutdown event:")
    print("  shutdown_scheduler()")
