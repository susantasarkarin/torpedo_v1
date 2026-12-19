"""Rate card rows for pricing (CRM plan 3.5 step 1).

Source: pricing.rate_card_rows, a frozen copy of the last Cint survey pool taken
when Cint business ended (2026-12-19, scripts/freeze_rate_card.py). Only rows that
were live and active when frozen are priced (the Rate Card screen counts them all).
CPI is revenue_per_interview.value in USD; weight fields are overall_completes and
activated_at. A future vendor's rates can be loaded into the same collection.
"""
from typing import Any, Dict, List, Optional

# Numeric Cint/Lucid country-language ids, VERIFIED 2026-10-24 against survey
# names (e.g. id 8 -> 75 of 76 country-named surveys say GB/UK). Unverified
# ids are dropped rather than guessed. Id 7 = India, checked 2026-12-19: its
# survey names say India and its median CPI is $0.34 (US id 9: $1.05).
VERIFIED_IDS = {9: "US", 5: "AU", 6: "CA", 8: "GB", 11: "DE", 10: "FR", 16: "BR", 7: "IN"}


def country_of(cl) -> Optional[str]:
    if isinstance(cl, (int, float)) or (isinstance(cl, str) and cl.isdigit()):
        return VERIFIED_IDS.get(int(cl))
    if isinstance(cl, str) and "_" in cl:
        return cl.split("_")[-1].upper()
    return None


def to_row(d: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    rpi = d.get("revenue_per_interview")
    cpi = float(rpi.get("value") or 0) if isinstance(rpi, dict) else float(rpi or 0)
    loi = d.get("length_of_interview") or d.get("bid_length_of_interview")
    ir = d.get("bid_incidence")
    country = country_of(d.get("country_language"))
    if cpi <= 0 or loi is None or ir is None or not country:
        return None
    return {"country": country, "loi": float(loi), "ir": float(ir), "cpi": cpi,
            "completes": d.get("overall_completes") or 0, "activated_at": d.get("activated_at"),
            "created_at": d.get("created_at"), "updated_at": d.get("last_updated_at")}


ROWS_COLLECTION = "rate_card_rows"


def load_rows(pricing_db) -> List[Dict[str, Any]]:
    out = []
    for d in pricing_db[ROWS_COLLECTION].find(
            {"is_live": True, "is_active": True},
            {"country_language": 1, "length_of_interview": 1, "bid_length_of_interview": 1, "bid_incidence": 1,
             "revenue_per_interview": 1, "overall_completes": 1, "activated_at": 1, "created_at": 1,
             "last_updated_at": 1}):
        r = to_row(d)
        if r:
            out.append(r)
    return out
