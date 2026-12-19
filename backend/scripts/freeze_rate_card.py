"""One-time freeze of the Cint rate card before the Cint data is dropped (2026-12-19).

Copies the pricing fields of every cint_research.cint_surveys row into
pricing.rate_card_rows, so RFQ pricing and Operations > Rate Card keep working
on the last known rates. Safe to re-run: it refuses if the target already has rows
unless --replace is given, and it never touches cint_research.

    venv/bin/python scripts/freeze_rate_card.py [--replace]
"""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import by_name  # noqa: E402

FIELDS = ("survey_id", "country_language", "bid_incidence", "length_of_interview",
          "bid_length_of_interview", "revenue_per_interview", "overall_completes",
          "activated_at", "created_at", "last_updated_at", "is_live", "is_active")


def main(replace: bool) -> int:
    src = by_name("cint_research")["cint_surveys"]
    dst = by_name("pricing")["rate_card_rows"]
    existing = dst.estimated_document_count()
    if existing and not replace:
        print(f"pricing.rate_card_rows already has {existing} rows; pass --replace to overwrite")
        return 1
    frozen_at = datetime.now(timezone.utc)
    batch, total = [], 0
    if replace:
        dst.delete_many({})
    for d in src.find({}, {f: 1 for f in FIELDS} | {"_id": 0}):
        d["source"] = "cint"
        d["frozen_at"] = frozen_at
        batch.append(d)
        if len(batch) >= 5000:
            dst.insert_many(batch)
            total += len(batch)
            batch = []
    if batch:
        dst.insert_many(batch)
        total += len(batch)
    dst.create_index("country_language")
    dst.create_index([("is_live", 1), ("is_active", 1)])
    print(f"froze {total} rate card rows (source rows: {src.estimated_document_count()})")
    return 0 if total else 1


if __name__ == "__main__":
    sys.exit(main("--replace" in sys.argv))
