"""Give every live study an SFW Panel link (SFW Panel = default supplier, 2026-12-24)
and an Ad Traffic link (2026-12-25).

For each live supplier link of another vendor, makes the study's SFW Panel link if it
has none (services/panel_supplier.py) and adds them as suppliers of the
Operations survey that link belongs to. Dry run unless --apply. Safe to re-run: a
supplier that already has a link to the study is left alone.

    venv/bin/python scripts/add_panel_supplier.py [--apply]
"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routers import ops_surveys as ops  # noqa: E402
from services import panel_supplier  # noqa: E402


def _new_survey_no() -> str:
    """Same rule as main.generate_survey_no."""
    projects = ops._col(ops.COL_PROJECTS)
    while True:
        no = str(datetime.utcnow().microsecond % 100000).zfill(5)
        if not projects.find_one({"surveyNo": no}):
            return no


def main(apply: bool) -> int:
    projects = ops._col(ops.COL_PROJECTS)
    vids = panel_supplier.default_supplier_ids()
    seen = set()
    for src in projects.find({"projectStatus": {"$regex": "^live$", "$options": "i"},
                              "is_deleted": {"$ne": True}}).sort("createdAt", 1):
        link = str(src.get("liveLink") or "").strip()
        if not link or str(src.get("vendorId") or "").strip() in vids or link in seen:
            continue
        seen.add(link)
        label = f"{src.get('surveyNo')} {src.get('projectName')}"
        for vid in vids:
            have = panel_supplier.existing_twin(projects, link, vid)
            if have:
                print(f"has supplier {vid} link {have.get('surveyNo')} ({have.get('projectStatus')}): {label}")
            elif not apply:
                print(f"would add supplier {vid} link: {label}")
        if apply:
            ops.panel_twin_for_link(src, "default-supplier-backfill", _new_survey_no)
            for vid in vids:
                twin = panel_supplier.existing_twin(projects, link, vid)
                print(f"supplier {vid} link {twin and twin.get('surveyNo')}: {label}")
    return 0


if __name__ == "__main__":
    sys.exit(main("--apply" in sys.argv))
