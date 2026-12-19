"""Rate card: CPI by incidence and survey length (Operations > Rate Card, RFQ pricing).

Cint business ended 2026-12-19. The rates are a frozen copy of the last Cint
survey pool (pricing.rate_card_rows, written once by scripts/freeze_rate_card.py),
kept so quotes still have a reference and a future vendor's rates can be loaded
into the same collection.
"""
import asyncio
import logging
import time as _time
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query

from db import by_name

logger = logging.getLogger(__name__)
router = APIRouter()

PRICING_DB = "pricing"
RATE_CARD_ROWS = "rate_card_rows"

_rate_card_cache: Dict[str, Any] = {}
_rate_card_cache_ts: float = 0
_RATE_CARD_TTL = 300  # 5 minutes


def _frozen_rows():
    return list(by_name(PRICING_DB)[RATE_CARD_ROWS].find({}, {
        "_id": 0, "bid_incidence": 1, "length_of_interview": 1, "bid_length_of_interview": 1,
        "revenue_per_interview": 1, "country_language": 1}))


IR_RANGES = [
    {"label": "0-5%", "min": 0, "max": 5},
    {"label": "5-10%", "min": 5, "max": 10},
    {"label": "10-20%", "min": 10, "max": 20},
    {"label": "20-30%", "min": 20, "max": 30},
    {"label": "30-40%", "min": 30, "max": 40},
    {"label": "40-50%", "min": 40, "max": 50},
    {"label": "50-60%", "min": 50, "max": 60},
    {"label": "60-70%", "min": 60, "max": 70},
    {"label": "70-80%", "min": 70, "max": 80},
    {"label": "80-90%", "min": 80, "max": 90},
    {"label": "90-100%", "min": 90, "max": 100},
]

# Define LOI ranges (columns) - Fixed boundary overlaps
LOI_RANGES = [
    {"label": "<5 min", "min": 0, "max": 5},
    {"label": "5-10 min", "min": 5, "max": 10},
    {"label": "10-15 min", "min": 10, "max": 15},
    {"label": "15-20 min", "min": 15, "max": 20},
    {"label": "20-30 min", "min": 20, "max": 30},
    {"label": ">30 min", "min": 30, "max": 9999},
]

# Cint country_language ID to country code mapping
COUNTRY_LANGUAGE_MAP = {
    1: "UK", 2: "FR", 3: "DE", 4: "NL", 5: "AU", 6: "CA", 7: "NZ", 8: "IE", 9: "US",
    10: "ES", 11: "IT", 12: "BR", 13: "MX", 14: "AR", 15: "CL", 16: "CO", 17: "PE",
    18: "AT", 19: "CH", 20: "BE", 21: "SE", 22: "NO", 23: "DK", 24: "KR", 25: "JP",
    26: "CN", 27: "IN", 28: "BE", 29: "PL", 30: "RU", 31: "TR", 32: "ZA", 33: "SG",
    34: "MY", 35: "TH", 36: "PH", 37: "ID", 38: "VN", 39: "TW", 40: "HK", 41: "AE",
    42: "SA", 43: "EG", 44: "NG", 45: "KE", 46: "GH", 47: "PT", 48: "FI", 49: "CZ",
    50: "HU", 51: "RO", 52: "GR", 53: "UA", 54: "IL", 55: "PK", 56: "BD", 57: "LK",
    86: "KZ", 146: "EU",
}
# Ids 8/10/11/16 checked 2026-10-24 against survey names (e.g. id 8: 75 of 76
# country-named surveys say GB/UK); the values above were wrong for them.
from pricing.rate_card import VERIFIED_IDS as _VERIFIED_IDS  # noqa: E402
COUNTRY_LANGUAGE_MAP.update(_VERIFIED_IDS)

def normalize_country(value: Any) -> Optional[str]:
    if value is None:
        return None

    if isinstance(value, (int, float)):
        return COUNTRY_LANGUAGE_MAP.get(int(value))

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.isdigit():
            return COUNTRY_LANGUAGE_MAP.get(int(raw))
        if "_" in raw:
            return raw.split("_")[-1].upper()
        if "-" in raw:
            return raw.split("-")[0].upper()
        if len(raw) == 2 and raw.isalpha():
            return raw.upper()
        if len(raw) > 2:
            tail = raw[-2:]
            if tail.isalpha():
                return tail.upper()

    return None

@router.get("/rate-card")
async def get_rate_card(
    country: Optional[str] = Query(None, description="Filter by country code (e.g., US, CA, GB, AU)"),
) -> Dict[str, Any]:
    """
    Get rate card matrix - aggregated CPI by IR and LOI ranges
    
    Returns a matrix of average CPI rates organized by:
    - Rows: Incidence Rate (IR) ranges
    - Columns: Length of Interview (LOI) ranges
    
    Args:
        country: Country code to filter (extracted from country_language like "eng_us" -> "US")
    
    Returns:
        {
            "success": true,
            "country": "US",
            "countries": ["US", "CA", "GB", "AU"],
            "ir_ranges": [...],
            "loi_ranges": [...],
            "matrix": [[{avg, min, max, count}, ...], ...],
            "total_surveys": 8500,
            "filtered_surveys": 5200
        }
    """
    try:
        global _rate_card_cache, _rate_card_cache_ts
        
        # Check cache first (5-minute TTL)
        cache_key = f"rate_card_{(country or 'all').upper()}"
        now = _time.time()
        if cache_key in _rate_card_cache and (now - _rate_card_cache_ts) < _RATE_CARD_TTL:
            logger.info(f"Rate card cache hit for {cache_key}")
            return _rate_card_cache[cache_key]
        
        logger.info(f"Building rate card matrix for country: {country}")
        
        # Get all surveys (no pagination limit for internal use)
        all_surveys = await asyncio.to_thread(_frozen_rows)
        total_surveys = len(all_surveys)
        
        # Extract country from country_language (e.g., "eng_us" -> "US" or numeric ID)
        def extract_country(survey):
            cl = survey.get("country_language") or survey.get("country")
            return normalize_country(cl)
        
        # Get unique countries
        countries = sorted(set(filter(None, [extract_country(s) for s in all_surveys])))
        
        # Filter by country if specified
        if country:
            country_upper = country.strip().upper()
            all_surveys = [s for s in all_surveys if extract_country(s) == country_upper]
        
        filtered_surveys = len(all_surveys)
        
        # Initialize matrix with empty cells
        matrix = []
        for ir_range in IR_RANGES:
            row = []
            for loi_range in LOI_RANGES:
                row.append({
                    "avg": None,
                    "min": None,
                    "max": None,
                    "count": 0,
                    "surveys": []
                })
            matrix.append(row)
        
        # Populate matrix with survey data
        for survey in all_surveys:
            ir = survey.get("bid_incidence")
            loi = survey.get("length_of_interview") or survey.get("bid_length_of_interview")
            
            # Extract CPI from revenue_per_interview
            rpi = survey.get("revenue_per_interview")
            cpi = None
            if rpi:
                if isinstance(rpi, dict):
                    cpi = float(rpi.get("value", 0))
                elif isinstance(rpi, (int, float)):
                    cpi = float(rpi)
            
            if ir is None or loi is None or cpi is None or cpi <= 0:
                continue
            
            # Find IR range index - use < for max boundary except last range
            ir_idx = None
            for i, r in enumerate(IR_RANGES):
                is_last = (i == len(IR_RANGES) - 1)
                if is_last:
                    if r["min"] <= ir <= r["max"]:
                        ir_idx = i
                        break
                else:
                    if r["min"] <= ir < r["max"]:
                        ir_idx = i
                        break

            # Find LOI range index - use < for max boundary except last range
            loi_idx = None
            for j, r in enumerate(LOI_RANGES):
                is_last = (j == len(LOI_RANGES) - 1)
                if is_last:
                    if r["min"] <= loi <= r["max"]:
                        loi_idx = j
                        break
                else:
                    if r["min"] <= loi < r["max"]:
                        loi_idx = j
                        break
            
            if ir_idx is not None and loi_idx is not None:
                cell = matrix[ir_idx][loi_idx]
                cell["surveys"].append(cpi)
                cell["count"] += 1
        
        # Calculate averages, min, max for each cell
        for row in matrix:
            for cell in row:
                if cell["count"] > 0:
                    surveys = cell["surveys"]
                    cell["avg"] = round(sum(surveys) / len(surveys), 2)
                    cell["min"] = round(min(surveys), 2)
                    cell["max"] = round(max(surveys), 2)
                del cell["surveys"]  # Don't send raw data to frontend
        
        result = {
            "success": True,
            "country": country.upper() if country else None,
            "countries": countries,
            "ir_ranges": [r["label"] for r in IR_RANGES],
            "loi_ranges": [r["label"] for r in LOI_RANGES],
            "matrix": matrix,
            "total_surveys": total_surveys,
            "filtered_surveys": filtered_surveys,
        }
        
        # Cache the result
        _rate_card_cache[cache_key] = result
        _rate_card_cache_ts = now
        
        return result
    
    except Exception as e:
        logger.error(f"Error building rate card: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
