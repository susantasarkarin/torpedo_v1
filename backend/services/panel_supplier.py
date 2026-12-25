"""
SurveyFieldwork Panel is every study's default supplier (owner, 2026-12-24).

A study's suppliers are legacy `projects` docs, one per supplier link, sharing the
client's liveLink. When a link is created for any other supplier, the study also gets
an SFW Panel link (its "twin"): same client link, country, quota, LOI, qualification
and status, the Panel's own redirects and a link number of its own. A client link
has at most one active SFW Panel link, so adding a third or fourth supplier adds no
more twins.

Panel members are routed only through SFW Panel links (services/survey_routing.py,
vendor_only), so their entries and completes count under SFW Panel. Before this they
went in through whichever supplier's link the router picked (Dynata DIY on 24842,
61684, 11984 and 26403 in Dec 2026), and no study listed SFW Panel as a supplier.

The twin is a normal link afterwards: the team can pause, price or edit it on its
own. Nothing here copies later changes from the other links.

Ad Traffic gets the same (owner, 2026-12-25): routed people use only their own
supplier's link of a study, so our ad visitors need an Ad Traffic link in every study
too. default_supplier_ids() lists the suppliers that get a twin; every function takes
the supplier as `vid` (SFW Panel when left out).
"""
import os
import re
from datetime import datetime
from typing import Any, Callable, Dict, Optional, Tuple

from services.survey_routing import panel_vendor_id


def ad_vendor_id() -> str:
    """Ad Traffic's vendor id (our own ad visitors)."""
    return str(os.getenv("AD_TRAFFIC_VENDOR_ID", "6499")).strip()


def default_supplier_ids() -> list:
    """Suppliers every study gets a link for: SFW Panel and Ad Traffic (2026-12-25)."""
    return [v for v in dict.fromkeys([panel_vendor_id(), ad_vendor_id()]) if v]

# Fields that belong to one supplier link, never copied to the twin.
_OWN = {"_id", "id", "surveyNo", "createdAt", "updatedAt", "entryLink", "cpi",
        "vendorName", "vendorId", "vendorCompleteRD", "vendorTerminateRD", "vendorQuotaFullRD",
        "is_deleted", "deleted_at", "merged_into", "qualificationAutofillCheckedAt",
        "panelTwinOf", "autoCreated"}


def _dead(doc: Dict[str, Any]) -> bool:
    return bool(doc.get("is_deleted")) or str(doc.get("projectStatus") or "").strip().lower() == "deleted"


def _list(value: Any) -> list:
    if isinstance(value, list):
        return [v for v in value if v]
    return [value] if value else []


def base_name(doc: Dict[str, Any]) -> str:
    """'Sentientindia_RBB (Wave8) - Dynata DIY' -> 'Sentientindia_RBB (Wave8)'."""
    name = str(doc.get("projectName") or "").strip()
    vendor = str(doc.get("vendorName") or "").strip()
    suffix = f" - {vendor}"
    if vendor and name.lower().endswith(suffix.lower()):
        name = name[: -len(suffix)].rstrip()
    return name


def entry_link(source_link: Any, vid: str, survey_no: str, country: Any) -> str:
    """The twin's entry link: the source link with the Panel's vid and its own pid."""
    link = str(source_link or "")
    if "takesurvey" in link and "vid=" in link and "pid=" in link:
        link = re.sub(r"vid=[^&]*", f"vid={vid}", link)
        return re.sub(r"pid=[^&]*", f"pid={survey_no}", link)
    base = os.getenv("TORPEDO_PUBLIC_URL", "https://torpedo.cogentixresearch.com").rstrip("/")
    cc = str(country or "").strip().upper() or "[%CC%]"
    return f"{base}/takesurvey?api=false&vid={vid}&cc={cc}&pid={survey_no}&rid=[%RID%]"


def existing_twin(projects, live_link: str, vid: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The supplier's (SFW Panel's by default) active link for this client link, if any."""
    live_link = str(live_link or "").strip()
    if not live_link:
        return None
    for doc in projects.find({"liveLink": live_link, "vendorId": vid or panel_vendor_id()}):
        if not _dead(doc):
            return doc
    return None


def ensure_twin(projects, vendors, source: Dict[str, Any],
                new_survey_no: Callable[[], str], vid: Optional[str] = None) -> Tuple[Optional[Dict[str, Any]], bool]:
    """(the supplier's link for source's study, created now?), SFW Panel unless `vid` is
    given. (None, False) when source is that supplier's own link, has no client link, is
    deleted, or the supplier is missing or inactive."""
    vid = vid or panel_vendor_id()
    live_link = str(source.get("liveLink") or "").strip()
    if not live_link or _dead(source) or str(source.get("vendorId") or "").strip() == vid:
        return None, False
    found = existing_twin(projects, live_link, vid)
    if found:
        return found, False
    vendor = vendors.find_one({"vid": vid})
    if not vendor or str(vendor.get("status") or "Active").strip().lower() != "active":
        return None, False
    no = str(new_survey_no())
    vendor_name = str(vendor.get("vendorName") or ("SFW Panel" if vid == panel_vendor_id() else vid))
    twin = {k: v for k, v in source.items() if k not in _OWN}
    twin.update({
        "projectName": f"{base_name(source)} - {vendor_name}",
        "liveLink": live_link,
        "surveyNo": no,
        "createdAt": datetime.utcnow(),
        "entryLink": entry_link(source.get("entryLink"), vid, no, source.get("countryCode")),
        "cpi": "",
        "vendorName": vendor_name,
        "vendorId": vid,
        "vendorCompleteRD": _list(vendor.get("completeRD")),
        "vendorTerminateRD": _list(vendor.get("terminateRD")),
        "vendorQuotaFullRD": _list(vendor.get("quotaFullRD") or vendor.get("quotaRD")),
        "panelTwinOf": str(source.get("_id") or ""),
        "autoCreated": "panel_default_supplier" if vid == panel_vendor_id() else "default_supplier",
    })
    twin["_id"] = projects.insert_one(twin).inserted_id
    return twin, True
