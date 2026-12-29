"""One-off (2026-12-29): writing styles for mail reads stored before the sender fix.

Until 2026-12-29 the email classifier passed no sender address to the combined
mail read, so most reads kept no writing style. This takes each stored read's
email (refs -> torpedo_gmail.email_metadata), fills in from_email, and records
the sender's (and receiver's) style. Safe to rerun: a read already carrying
from_email is skipped.

    backend/venv/bin/python scripts/oneoff/backfill_writing_styles.py [--dry-run]
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))


def main(dry_run: bool = False) -> None:
    from bson import ObjectId
    from database import get_client
    from mail_pipeline import mail_read

    client = get_client()
    gov, mail = client["ai_governance"], client["torpedo_gmail"]["email_metadata"]
    seen = fixed = styles = 0
    for r in gov["mail_reads"].find({"$or": [{"from_email": ""}, {"from_email": {"$exists": False}}]},
                                    {"refs": 1, "data.style": 1}):
        seen += 1
        ids = [x.get("id") for x in (r.get("refs") or []) if x.get("collection") == "torpedo_gmail.email_metadata"]
        doc = None
        for i in ids:
            if i and ObjectId.is_valid(i):
                doc = mail.find_one({"_id": ObjectId(i)}, {"from_email": 1, "to_emails": 1})
                if doc:
                    break
        sender = ((doc or {}).get("from_email") or "").lower().strip()
        if not sender:
            continue
        fixed += 1
        if dry_run:
            continue
        gov["mail_reads"].update_one({"_id": r["_id"]}, {"$set": {"from_email": sender}})
        style = (r.get("data") or {}).get("style") or {}
        from datetime import datetime
        now = datetime.utcnow()
        if isinstance(style.get("sender"), dict):
            mail_read._keep_style(gov, sender, style["sender"], now)
            styles += 1
        to = [a for a in (doc.get("to_emails") or []) if a]
        if to and isinstance(style.get("receiver"), dict):
            mail_read._keep_style(gov, to[0].lower().strip(), style["receiver"], now)
            styles += 1
    print({"reads_without_sender": seen, "sender_found": fixed, "styles_recorded": styles, "dry_run": dry_run})


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
