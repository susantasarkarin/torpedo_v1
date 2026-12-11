"""
Load ad platform daily results for the Panel journey chart (services/panel_ads.py).

CSV columns: platform,date,campaignId,campaign,currency,impressions,clicks,spend
  platform: quora | reddit | meta | chatgpt | google      date: YYYY-MM-DD
Only campaigns whose ads land on the Panel belong here.

  ./venv/bin/python scripts/import_panel_ads.py panel_ads.csv           # dry run
  ./venv/bin/python scripts/import_panel_ads.py panel_ads.csv --apply
Idempotent: a (platform, campaign, date) row is replaced, never added twice.
"""
import csv
import os
import sys
from collections import Counter
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import panel_ads  # noqa: E402


def main(path: str, apply: bool) -> None:
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = [panel_ads.clean_row(r) for r in csv.DictReader(fh)]
    for platform, n in Counter(r["platform"] for r in rows).items():
        mine = [r for r in rows if r["platform"] == platform]
        print(f"{platform}: {n} rows, {min(r['date'] for r in mine)}..{max(r['date'] for r in mine)}, "
              f"{sum(r['impressions'] for r in mine)} impressions, {sum(r['clicks'] for r in mine)} clicks, "
              f"{sum(r['spend'] for r in mine):.2f} {'/'.join(sorted({r['currency'] for r in mine}))}")
    if not apply:
        print("dry run: nothing written (add --apply)")
        return
    from database import get_database
    col = get_database("email_automation")[panel_ads.COLLECTION]
    col.create_index([("platform", 1), ("campaignId", 1), ("date", 1)], unique=True)
    now = datetime.utcnow()
    for r in rows:
        col.replace_one({k: r[k] for k in ("platform", "campaignId", "date")}, {**r, "importedAt": now}, upsert=True)
    print(f"written: {len(rows)} rows; collection now holds {col.count_documents({})}")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--apply"]
    if len(args) != 1:
        sys.exit(__doc__)
    main(args[0], "--apply" in sys.argv)
