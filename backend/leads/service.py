"""What Sales > Leads, Sales > Contacts and the lead page read: lists, one lead, its mail and timeline."""

import logging
import os
from datetime import datetime
from typing import List, Optional, Tuple

from bson import ObjectId
from dotenv import load_dotenv
from pymongo import ASCENDING, DESCENDING

from .models import LeadFilterParams


def _get_pooled_client():
    """The process-wide pooled MongoClient (backend/database.py)."""
    from database import get_client
    return get_client()


load_dotenv()

logger = logging.getLogger(__name__)

# ============== DATABASE CONNECTION ==============

# Shared pooled client (TOR-12): this module built its own
# MongoClient at import time. 101 modules did, each with a pool of
# up to 100 connections on a 2 GB box shared with mongod.
client = _get_pooled_client()
db = client['email_automation']
torpedo_gmail_db = client['torpedo_gmail']  # Gmail Workspace emails database

# Collections
leads_raw_collection = db['leads_raw']
leads_enriched_collection = db['leads_enriched']
leads_collection = db['leads']  # Legacy leads collection (used by main.py)
email_metadata_collection = torpedo_gmail_db['email_metadata']  # Synced emails

# ============== ENSURE INDEXES ==============

def ensure_indexes():
    """Create necessary indexes for performance"""
    # leads_raw indexes — sparse=True so NULL values don't violate uniqueness
    # (email-only leads have linkedin_url=None; linkedin-only leads have email=None)
    leads_raw_collection.create_index("linkedin_url", unique=True, sparse=True)
    leads_raw_collection.create_index("created_at")
    leads_raw_collection.create_index("classification_status")
    leads_raw_collection.create_index([("classification_status", ASCENDING), ("classification_attempts", ASCENDING)])

    # leads_enriched indexes — sparse=True on linkedin_url for same reason
    leads_enriched_collection.create_index("raw_lead_id")
    leads_enriched_collection.create_index("linkedin_url", unique=True, sparse=True)
    leads_enriched_collection.create_index("seniority_level")
    leads_enriched_collection.create_index("department")
    leads_enriched_collection.create_index("persona")
    leads_enriched_collection.create_index("industry")
    leads_enriched_collection.create_index("region")
    leads_enriched_collection.create_index("confidence_score")
    leads_enriched_collection.create_index("campaign_ids")
    leads_enriched_collection.create_index("stage")  # For lead_stage filtering

# Run on module load
try:
    ensure_indexes()
except Exception as e:
    print(f"Warning: Could not create indexes: {e}")


# ============== IMPORT SERVICE ==============


# ============== CLASSIFICATION SERVICE ==============


# ============== QUERY SERVICE ==============

# Stage mappings matching frontend salesPipeline.js
# Leads section: Early-stage leads not yet in active sales process
LEAD_STAGES = ["lead_generation", "outreach"]
# Contacts section: Active deals from discovery call onwards (moved from Leads)
CONTACT_STAGES = ["discovery_call", "presentation", "rfq_pricing", "negotiation", "won", "lost", "onboarding", "project_execution", "payment", "retention"]

# Table column key -> field it sorts on. A whitelist, so a request can never
# sort on an arbitrary path.
SORT_FIELDS = {
    "lead": "name", "email": "email", "company": "company_name",
    "icp": "classification_basket", "fit": "fit_tier", "persona": "persona_label",
    "reply": "mail_pool.last_contact_at", "status": "lead_status", "stage": "stage",
    "title": "title", "seniority": "seniority_level", "department": "department",
    "industry": "company_industry", "source": "source", "email_status": "email_status",
    "location": "location", "country": "country", "phone": "phone",
    "domain": "company_domain", "website": "company_website", "linkedin": "linkedin_url",
    "created": "created_at", "updated": "updated_at", "classified": "classified_at",
}


def lead_view_clause(view: str) -> dict:
    """Which records belong on a page. The three are disjoint:

      contacts    — pipeline stage discovery_call onwards
      leads       — not a contact, and two-way mail: Gmail-sourced or replied
      ai_database — everything else (prospects we have not heard from)
    """
    two_way_sources = GMAIL_SOURCES + ["gmail_contact", "gmail_calendar", "gmail_reply", "outreach_reply", "website_form"]
    # mail_two_way: they wrote to us and we to them in the synced mailbox
    # (set by the mail-pool pass; 250 such people sat in the AI Database
    # because their record came from a CSV or search, audit 2026-12-03).
    qualified = {"$or": [{"source": {"$in": two_way_sources}},
                         {"outreach_replied_at": {"$exists": True}},
                         {"mail_two_way": True}]}
    not_contact = {"stage": {"$nin": CONTACT_STAGES}}
    if view == "contacts":
        return {"stage": {"$in": CONTACT_STAGES}}
    if view == "leads":
        return {"$and": [qualified, not_contact]}
    return {"$and": [{"$nor": [qualified]}, not_contact]}


STALE_DAYS = 60


def lead_active_clause(now: Optional[datetime] = None) -> dict:
    """Sales Leads worth showing by default (2026-12-01: of 1,062 leads only 59
    had mail in 60 days; 714 had none in 180). Active = mail either way, a
    reply, or a new record within STALE_DAYS -- or a Positive reply, which
    stays visible however old so it gets followed up. Computed per query, so
    a stale lead that writes again is back on the page without any flag."""
    from datetime import timedelta
    cut = (now or datetime.utcnow()) - timedelta(days=STALE_DAYS)
    return {"$or": [{f: {"$gte": cut}} for f in (
        "mail_pool.last_contact_at", "outreach_replied_at", "last_email_at", "last_contact_at",
        "email_threads.date", "created_at")] + [
        {"lead_status": "Positive"},
        # owner 2026-12-04: people at companies we work for (ICICI Lombard,
        # Schlesinger ...) were missing from Leads because their last mail was
        # old; a client stays visible however quiet.
        {"party_type": "client"},
        {"company_relationship": {"$in": ["client", "both"]}}]}


def get_leads(filters: LeadFilterParams) -> Tuple[List[dict], int]:
    """
    Get enriched leads with filtering and pagination.
    Returns: (leads, total_count)
    """
    # A lead moved to Vendor > Leads (scripts/move_vendor_leads.py or the
    # transfer endpoints) is a company selling to us, not a prospect.
    # A record superseded by the same person's newer one
    # (scripts/merge_moved_people.py) is not shown either.
    # Junk (scripts/junk_cleanup.py: bounced, never replied, never staged) is not shown either.
    query = {"transferred_to_vendor_leads": {"$ne": True}, "superseded_by": {"$exists": False},
             "junk": {"$exists": False}}

    view = getattr(filters, "view", None) or ("leads" if filters.qualified_only else None)
    if view in ("leads", "contacts", "ai_database"):
        # The three record lists partition leads_enriched — every record is
        # in exactly one (see lead_view_clause). The AI Database used to
        # include Gmail-sourced records (and a "mailpool ID's" tab with no
        # restriction at all), and Leads did not exclude pipeline stages, so
        # one record could sit on all three pages.
        query["$and"] = [lead_view_clause(view)]
        # a search is a look-up for someone specific: find them however old
        if view == "leads" and not getattr(filters, "include_stale", False) \
                and not (getattr(filters, "search", None) or "").strip():
            query["$and"].append(lead_active_clause())

    # Filter by lead_stage if provided
    # Maps 'leads' -> early-stage leads, 'contacts' -> active deals (discovery_call onwards)
    if view:
        if filters.lead_stage and filters.lead_stage not in ("leads", "contacts"):
            query["stage"] = filters.lead_stage
    elif filters.lead_stage:
        if filters.lead_stage == "leads":
            # Show leads in early stages OR have no stage (default to leads)
            query["$or"] = [
                {"stage": {"$in": LEAD_STAGES}},
                {"stage": {"$exists": False}},
                {"stage": None},
                {"stage": ""}
            ]
        elif filters.lead_stage == "contacts":
            # Show leads that have been moved to contacts (discovery_call onwards)
            query["stage"] = {"$in": CONTACT_STAGES}
        else:
            # Allow filtering by specific stage
            query["stage"] = filters.lead_stage
    else:
        # Default: exclude 'already_contacted' (gmail/Leads-tab leads) from the
        # main AI Database view. qualified_only is exempted — its entire
        # purpose is to surface "Gmail contacts + outreach-replied leads" (see
        # above), and canonical_ingestion.ingest_lead() stamps every
        # gmail-sourced lead stage='already_contacted' on creation, so this
        # exclusion previously made the Sales > Leads page (which always
        # calls with qualified_only=true) show zero Gmail contacts — 100% of
        # them were filtered out by this default before qualified_only even
        # got a chance to matter.
        query["stage"] = {"$ne": "already_contacted"}
    
    if filters.seniority_level:
        query["seniority_level"] = filters.seniority_level.value
    
    if filters.lead_bracket:
        if filters.lead_bracket in ('lead', 'contact', 'account'):
            query["lead_bracket"] = filters.lead_bracket
    
    if filters.department:
        query["department"] = filters.department.value
    
    if filters.persona:
        query["persona"] = filters.persona.value
    
    if filters.company_size:
        query["company_size"] = filters.company_size.value
    
    if filters.industry:
        query["industry"] = {"$regex": filters.industry, "$options": "i"}
    
    if filters.region:
        query["region"] = filters.region.value
    
    if filters.min_confidence:
        query["confidence_score"] = {"$gte": filters.min_confidence}

    if filters.fit_tier:
        query["fit_tier"] = filters.fit_tier

    if getattr(filters, 'bounce_recovery_status', None):
        query["bounce_recovery_status"] = filters.bounce_recovery_status

    if filters.basket == "vendor":
        query["company_relationship"] = "vendor"
    elif filters.basket:
        query["classification_basket"] = filters.basket

    if filters.source:
        # Support comma-separated sources for multi-source filtering
        sources = [s.strip() for s in filters.source.split(",")]
        
        # Expand known source groups (defined later in file, but available at runtime)
        expanded_sources = []
        for s in sources:
            if s.lower() == 'gmail':
                expanded_sources.extend(GMAIL_SOURCES)
            elif s.lower() == 'csv':
                expanded_sources.extend(CSV_SOURCES)
            elif s.lower() in ('websearch', 'web_search'):
                expanded_sources.extend(WEBSEARCH_SOURCES)
            else:
                expanded_sources.append(s)
        
        query["source"] = {"$in": expanded_sources}
    
    if filters.search:
        query.setdefault("$and", []).append({"$or": [
            {"name": {"$regex": filters.search, "$options": "i"}},
            {"title": {"$regex": filters.search, "$options": "i"}},
            {"industry": {"$regex": filters.search, "$options": "i"}},
            {"company_name": {"$regex": filters.search, "$options": "i"}},
            {"company_domain": {"$regex": filters.search, "$options": "i"}},
            {"email": {"$regex": filters.search, "$options": "i"}},
        ]})

    # Match what the Sales > Leads badge shows: a lead nobody has set a status
    # on reads as "Nurture" when it sits in basket E, otherwise "Neutral".
    if getattr(filters, "lead_status", None):
        unset = {"lead_status": {"$in": [None, ""]}}
        if filters.lead_status == "Nurture":
            query.setdefault("$and", []).extend([unset, {"classification_basket": "E"},
                                                  {"company_relationship": {"$ne": "vendor"}}])
        elif filters.lead_status == "Neutral":
            query.setdefault("$and", []).append({"$or": [
                {"lead_status": "Neutral"},
                {"$and": [unset, {"classification_basket": {"$ne": "E"}}]},
                {"$and": [unset, {"company_relationship": "vendor"}]},
            ]})
        else:
            query["lead_status"] = filters.lead_status

    total = leads_enriched_collection.count_documents(query)

    skip = (filters.page - 1) * filters.limit
    sort_field = SORT_FIELDS.get(getattr(filters, "sort_by", None) or "")
    if sort_field:
        # Blank values ("", null, missing, "Unknown") sort last in both
        # directions — otherwise A→Z on Company opens on a page of blanks.
        direction = ASCENDING if filters.sort_order == "asc" else DESCENDING
        leads = list(leads_enriched_collection.aggregate([
            {"$match": query},
            {"$addFields": {"_blank": {"$cond": [
                {"$in": [{"$ifNull": [f"${sort_field}", ""]}, ["", "Unknown"]]}, 1, 0]}}},
            {"$sort": {"_blank": ASCENDING, sort_field: direction, "_id": direction}},
            {"$skip": skip},
            {"$limit": filters.limit},
            {"$project": {"_blank": 0}},
        ], allowDiskUse=True, collation={"locale": "en", "strength": 1}))
    else:
        leads = list(leads_enriched_collection.find(query)
                     .sort("classified_at", DESCENDING)
                     .skip(skip)
                     .limit(filters.limit))
    
    # Convert ObjectId to string
    for lead in leads:
        lead["_id"] = str(lead["_id"])
    
    return leads, total


# ============== CAMPAIGN ATTACHMENT SERVICE ==============


# ============== STATISTICS SERVICE ==============

# Source groupings for statistics
CSV_SOURCES = ["csv", "csv_import", "google_sheets", "json_import"]
WEBSEARCH_SOURCES = ["web_search", "websearch", "google_search", "linkedin"]
GMAIL_SOURCES = ["gmail", "gmail_workspace", "email_sync", "email_import", "email_classification", "gmail_api", "gmail_archive", "classified_gmail"]


# ============== DELETE LEADS ==============


# ============== GET SINGLE ENRICHED LEAD ==============

def get_emails_for_lead(email_address: str, limit: int = 50) -> List[dict]:
    """
    Fetch emails from email_metadata collection for a specific lead email address.
    Returns emails where the lead's email appears in from_email or to_emails.
    """
    if not email_address:
        return []

    try:
        # mail_counterparty is the lowercased outside party of every synced
        # message, set by the mail-pool pass and indexed with timestamp. The
        # old unanchored case-insensitive regex over from_email and to_emails
        # scanned all ~380k messages on every lead open. Bodies are left out
        # here — the viewer fetches one at a time via get_lead_email_body.
        emails = list(email_metadata_collection.find(
            {"mail_counterparty": email_address.strip().lower()},
            {"body_html": 0, "body_plain": 0},
        ).sort("timestamp", -1).limit(limit))

        formatted_emails = []
        for e in emails:
            from_email = e.get("from_email", "")
            to_emails = e.get("to_emails", [])

            # "inbox" = the lead wrote to us, "outbox" = we wrote to them.
            is_from_lead = email_address.lower() == (from_email or "").strip().lower()
            direction = "inbox" if is_from_lead else "outbox"

            timestamp = e.get("timestamp")
            analysis = e.get("ai_analysis") if isinstance(e.get("ai_analysis"), dict) else {}

            formatted_emails.append({
                "id": str(e["_id"]),
                "subject": e.get("subject", "(no subject)"),
                "from": from_email,
                "from_name": e.get("from_name", ""),
                "to": to_emails if isinstance(to_emails, list) else [to_emails] if to_emails else [],
                "recipients": ", ".join(to_emails) if isinstance(to_emails, list) else to_emails,
                "snippet": e.get("snippet", ""),
                "date": timestamp.isoformat() if timestamp else "",
                "timestamp": timestamp,
                "direction": direction,
                "status": "Received" if direction == "inbox" else "Sent",
                "source": "IMAP",
                "sent_by": from_email,
                "has_reply": "RE:" in str(e.get("subject", "")).upper() or "FWD:" in str(e.get("subject", "")).upper(),
                "has_attachment": e.get("has_attachments", False),
                "ai_category": e.get("ai_category"),
                "ai_summary": e.get("ai_summary") or analysis.get("summary") or e.get("mail_summary"),
                "thread_id": e.get("gmail_thread_id"),
                "message_id": e.get("gmail_message_id"),
            })

        return formatted_emails
    except Exception as e:
        print(f"Error fetching emails for lead {email_address}: {e}")
        return []


def get_lead_email_body(lead_email: str, email_id: str) -> Optional[dict]:
    """One message's body, only if it belongs to this lead's conversation."""
    try:
        doc = email_metadata_collection.find_one(
            {"_id": ObjectId(email_id), "mail_counterparty": (lead_email or "").strip().lower()},
            {"body_html": 1, "body_plain": 1, "snippet": 1, "cc_emails": 1},
        )
    except Exception:
        return None
    if not doc:
        return None
    return {
        "id": str(doc["_id"]),
        "body_html": doc.get("body_html") or "",
        "body_plain": doc.get("body_plain") or doc.get("snippet") or "",
        "cc": doc.get("cc_emails") or [],
    }


def build_ai_summary(lead: dict, emails: List[dict]) -> Tuple[str, str]:
    """The best model-written summary we hold for this lead, and where it came from.

    `conversation_summary` on mail-pool leads is the first lines of their
    latest email copied verbatim, not a summary, so it is the last resort.
    """
    mail_pool = lead.get("mail_pool") if isinstance(lead.get("mail_pool"), dict) else {}
    if mail_pool.get("model_summary"):
        return mail_pool["model_summary"], "conversation"
    triage = lead.get("reply_triage") if isinstance(lead.get("reply_triage"), dict) else {}
    if triage.get("reason"):
        return triage["reason"], "reply_triage"
    seen, parts = set(), []
    # Only what the lead wrote: summaries of our own outbound pitches describe
    # us, not them.
    for e in (m for m in emails if m.get("direction") == "inbox"):  # newest first
        s = (e.get("ai_summary") or "").strip()
        if s and s not in seen:
            seen.add(s)
            parts.append(s)
        if len(parts) == 3:
            break
    if parts:
        return " ".join(parts), "emails"
    return (lead.get("conversation_summary") or "").strip(), "latest_email"


def generate_conversation_summary(emails: List[dict]) -> str:
    """
    Generate a summary of the email conversation for the lead.
    This provides a high-level overview of the communication history.
    """
    if not emails:
        return ""
    
    # Group by thread
    threads = {}
    for email in emails:
        thread_id = email.get("thread_id") or email.get("id")
        if thread_id not in threads:
            threads[thread_id] = []
        threads[thread_id].append(email)
    
    # Build summary
    sent_count = sum(1 for e in emails if e.get("direction") == "outbox")
    received_count = sum(1 for e in emails if e.get("direction") == "inbox")
    
    # Get date range
    dates = [e.get("timestamp") for e in emails if e.get("timestamp")]
    if dates:
        dates.sort()
        first_date = dates[0].strftime("%b %d, %Y") if hasattr(dates[0], 'strftime') else str(dates[0])[:10]
        last_date = dates[-1].strftime("%b %d, %Y") if hasattr(dates[-1], 'strftime') else str(dates[-1])[:10]
        date_range = f" from {first_date} to {last_date}" if first_date != last_date else f" on {first_date}"
    else:
        date_range = ""
    
    # Get unique subjects
    subjects = list(set(e.get("subject", "") for e in emails if e.get("subject")))
    subject_summary = subjects[0] if len(subjects) == 1 else f"{len(subjects)} different conversations"
    
    summary = f"Total {len(emails)} emails ({received_count} received, {sent_count} sent){date_range}. "
    summary += f"Topics: {subject_summary}. "
    
    # Check for RFQ-related emails
    rfq_emails = [e for e in emails if "RFQ" in str(e.get("subject", "")).upper() or "QUOTE" in str(e.get("subject", "")).upper()]
    if rfq_emails:
        summary += f"Contains {len(rfq_emails)} RFQ/quote related emails. "
    
    return summary.strip()


def build_timeline(lead: dict, emails: List[dict]) -> List[dict]:
    """
    Build a timeline of all activities for the lead.
    Includes: email dates, creation date, updates, etc.
    """
    timeline = []
    
    # Add lead creation event
    if lead.get("created_at"):
        created_at = lead["created_at"]
        timeline.append({
            "type": "lead_created",
            "icon": "🎯",
            "title": "Lead Created",
            "description": f"Lead was added to the system from {lead.get('source', 'unknown source')}",
            "date": created_at.isoformat() if hasattr(created_at, 'isoformat') else str(created_at),
            "timestamp": created_at
        })
    
    # Add classification event
    if lead.get("classified_at"):
        classified_at = lead["classified_at"]
        timeline.append({
            "type": "ai_classified",
            "icon": "🤖",
            "title": "AI Classification",
            "description": f"Classified as {lead.get('persona', 'Unknown')} with {int((lead.get('confidence_score', 0) or 0) * 100)}% confidence",
            "date": classified_at.isoformat() if hasattr(classified_at, 'isoformat') else str(classified_at),
            "timestamp": classified_at
        })
    
    # Add email events
    for email in emails:
        timestamp = email.get("timestamp")
        direction = email.get("direction", "inbox")
        
        if direction == "inbox":
            icon = "📩"
            title = "Email Received"
            desc = f"From: {email.get('from', 'Unknown')}"
        else:
            icon = "📤"
            title = "Email Sent"
            desc = f"To: {email.get('recipients', 'Unknown')}"
        
        timeline.append({
            "type": "email",
            "icon": icon,
            "title": title,
            "description": f"{desc}\nSubject: {email.get('subject', 'No subject')}",
            "subject": email.get("subject"),
            "date": timestamp.isoformat() if hasattr(timestamp, 'isoformat') else str(timestamp),
            "timestamp": timestamp,
            "email_id": email.get("id"),
            "direction": direction
        })
    
    # Add lead stage change if exists
    if lead.get("lead_stage") and lead.get("updated_at") != lead.get("created_at"):
        updated_at = lead.get("updated_at")
        if updated_at:
            timeline.append({
                "type": "stage_change",
                "icon": "📊",
                "title": "Stage Updated",
                "description": f"Lead moved to {lead.get('lead_stage', 'unknown')} stage",
                "date": updated_at.isoformat() if hasattr(updated_at, 'isoformat') else str(updated_at),
                "timestamp": updated_at
            })
    
    # Sort timeline by date (most recent first)
    timeline.sort(key=lambda x: x.get("timestamp") or datetime.min, reverse=True)
    
    return timeline


def get_enriched_lead_by_id(lead_id: str, include_emails: bool = True) -> Optional[dict]:
    """
    Get a single lead by ID with emails, timeline, and conversation summary.
    Searches in multiple collections with fallback:
    1. leads_enriched (primary for AI-classified leads)
    2. leads (legacy collection from main.py)
    3. leads_raw (raw imported leads)
    
    Args:
        lead_id: The lead's ObjectId as string
        include_emails: Whether to fetch emails and build timeline (default True)
    """
    try:
        # Validate ObjectId format first
        try:
            obj_id = ObjectId(lead_id)
        except Exception as e:
            print(f"Invalid ObjectId format '{lead_id}': {e}")
            return None
        
        lead = None
        source_collection = None
        
        # 1. Try leads_enriched first (primary collection for AI Database)
        lead = leads_enriched_collection.find_one({"_id": obj_id})
        if not lead:  # a duplicate that was merged into another record: open that one
            lead = leads_enriched_collection.find_one({"merged_ids": lead_id})
        if lead:
            source_collection = "leads_enriched"
        
        # 2. Fallback to legacy leads collection (used by main.py)
        if not lead:
            lead = leads_collection.find_one({"_id": obj_id})
            if lead:
                source_collection = "leads"
        
        # 3. Fallback to leads_raw collection
        if not lead:
            lead = leads_raw_collection.find_one({"_id": obj_id})
            if lead:
                source_collection = "leads_raw"
        
        if not lead:
            print(f"Lead not found in any collection: {lead_id}")
            return None
        
        # Convert ObjectId to string
        lead["_id"] = str(lead["_id"])
        if "raw_lead_id" in lead:
            lead["raw_lead_id"] = str(lead["raw_lead_id"])
        lead["_source_collection"] = source_collection
        
        # Fetch emails from email_metadata if lead has an email address
        if include_emails and lead.get("email"):
            emails = get_emails_for_lead(lead["email"])
            lead["emails"] = emails
            lead["email_count"] = len(emails)
            
            # Generate conversation summary if not already present or if we have new emails
            if emails and not lead.get("conversation_summary"):
                lead["conversation_summary"] = generate_conversation_summary(emails)
                lead["summary_updated_at"] = datetime.utcnow().isoformat()
            
            # Build timeline
            lead["timeline"] = build_timeline(lead, emails)
        else:
            if "emails" not in lead:
                lead["emails"] = []
            if "timeline" not in lead:
                lead["timeline"] = []

        lead["ai_summary"], lead["ai_summary_source"] = build_ai_summary(lead, lead.get("emails") or [])

        return lead
    except Exception as e:
        print(f"Error getting lead {lead_id}: {e}")
        return None


# ============== DUPLICATE EMAIL HANDLING ==============


