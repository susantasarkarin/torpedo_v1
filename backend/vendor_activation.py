"""Owner 2026-12-04: an operations (panel) vendor cannot be Active until its
complete, terminate and quota-full redirect links are all set and valid
https URLs -- traffic sent to a vendor without them is lost and mis-reported.
"""
from typing import Any, Dict, Optional
from urllib.parse import urlparse

# quota-full is stored as quotaFullRD by the Operations page, quotaRD by the old one
REQUIRED = (("completeRD",), ("terminateRD",), ("quotaFullRD", "quotaRD"))
LABEL = {"completeRD": "Complete", "terminateRD": "Terminate", "quotaFullRD": "Quota Full"}


def _links(doc: Dict[str, Any], names) -> list:
    out = []
    for n in names:
        v = doc.get(n) or []
        out += [str(x).strip() for x in (v if isinstance(v, list) else [v]) if str(x or "").strip()]
    return out


def activation_problem(doc: Dict[str, Any]) -> Optional[str]:
    """Why this vendor may not be Active, or None."""
    if str(doc.get("status") or "").strip().lower() != "active":
        return None
    for names in REQUIRED:
        urls = _links(doc, names)
        label = LABEL[names[0]]
        if not urls:
            return f"{label} redirect link is required before the vendor can be Active"
        for u in urls:
            p = urlparse(u)
            if p.scheme != "https" or not p.netloc:
                return f"{label} redirect link must be a full https URL: {u[:80]}"
    return None
