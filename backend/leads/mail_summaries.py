"""Short AI summaries of one email or of a person's whole conversation, for the mail screens."""

import os
from datetime import datetime
from typing import Any, Dict, List

from ai_governance.claude_gateway import chat_completion


def _db():
    from database import get_client
    return get_client()["email_automation"]


SINGLE_EMAIL_SUMMARY_PROMPT = """Summarize email:
Subject:{subject} From:{from_email} Date:{date}
Body:{body}

Include: purpose, key details (amounts/dates/specs), action items, urgency. Max 100 words."""


def generate_single_email_summary(
    subject: str, body: str, from_email: str = "", date: str = "", source: str = "background"
) -> str:
    """
    Generate AI summary for single email.
    COST CONTROL: Reduced max_output_tokens and optimized prompt.
    """
    if not body or len(body.strip()) < 10:
        return ""
    if os.getenv("DISABLE_AI_CALLS", "").lower() in ("1", "true", "yes"):
        return ""

    # One combined read per email (2026-12-25): the summary comes from the shared
    # read that the classifier and the other mail jobs use, so no extra call.
    try:
        from mail_pipeline import mail_read
        read = mail_read.read(subject=subject or "", body=body, from_email=from_email or "")
        return ((read or {}).get("summary") or "").strip()
    except Exception as e:
        print(f"Error generating email summary: {e}")
        return ""



CONVERSATION_SUMMARY_PROMPT = """Summarize email thread:
{emails}

Cover: status, client needs, key points (pricing/timelines), next steps, blockers. Max 100 words. Bullet points."""


def generate_conversation_summary(email_threads: List[Dict[str, Any]], source: str = "background") -> str:
    """
    Generate AI summary of email thread.
    COST CONTROL: Batches emails, limits output tokens.
    Called automatically after every new email.
    
    Args:
        email_threads: List of email thread dictionaries
        
    Returns:
        Summary string
    """
    if not email_threads:
        return ""
    if os.getenv("DISABLE_AI_CALLS", "").lower() in ("1", "true", "yes"):
        return "Summary unavailable: AI calls disabled"

    try:
        # COST CONTROL: Compact email formatting to reduce input tokens
        emails_text = ""
        for i, email in enumerate(sorted(email_threads, key=lambda x: x.get("date", datetime.min)), 1):
            direction = "OUT" if email.get("direction") == "sent" else "IN"
            date_str = email.get("date", "")
            if isinstance(date_str, datetime):
                date_str = date_str.strftime("%m/%d")
            
            # COST CONTROL: Shorter preview (150 chars vs 300)
            preview = email.get("body_preview", email.get("body_full", "")[:150])
            emails_text += f"{i}.{direction} {date_str}: {email.get('subject', '')} | {preview}\n"
        
        result = chat_completion(
            messages=[
                {"role": "system", "content": "Sales email summarizer. Be concise."},
                {"role": "user", "content": CONVERSATION_SUMMARY_PROMPT.format(emails=emails_text)}
            ],
            source=source,
            endpoint="conversation_summary",
            max_output_tokens=150,  # COST CONTROL: Reduced from 300
        )
        
        if not result["success"]:
            return f"Summary unavailable: {result['error']}"
        
        return result["content"].strip()
        
    except Exception as e:
        print(f"Error generating conversation summary: {e}")
        return f"Summary unavailable: {str(e)}"


def update_lead_conversation_summary(lead_email: str) -> bool:
    """
    Update the conversation summary for a lead.
    Called after new emails are added to the lead.
    
    Args:
        lead_email: Email address of the lead
        
    Returns:
        True if summary was updated, False otherwise
    """
    try:
        # Get lead with email threads
        lead = _db()['email_leads'].find_one({"email": lead_email})
        if not lead or not lead.get("email_threads"):
            return False
        
        # Generate new summary
        summary = generate_conversation_summary(lead["email_threads"])
        
        # Update lead
        _db()['email_leads'].update_one(
            {"email": lead_email},
            {
                "$set": {
                    "conversation_summary": summary,
                    "summary_updated_at": datetime.utcnow()
                }
            }
        )
        
        return True
        
    except Exception as e:
        print(f"Error updating conversation summary for {lead_email}: {e}")
        return False
