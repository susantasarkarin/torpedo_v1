"""
Respondent targeting profile beyond age / gender (2026-10-20): state, city, PIN /
postcode and children (count and ages) -- how surveys are targeted.
NCCS was removed on 2026-12-21 (owner): never asked, never checked; an `nccs`
list still stored on an old project is ignored.

Where the profile comes from:
  SurveyFieldwork Panel members  their panel profile (services/panel_profile.py):
                                 CORE_05 state, CORE_06 city, CORE_07 PIN, CORE_13 /
                                 CORE_14 children
  everyone else                  the landing page asks -- only what the surveys they
                                 could enter screen on, and only what is not known

Project criteria (projects.qualification, all optional, empty = not checked):
  states[], cities[]           any of these (case-insensitive; Bombay = Mumbai etc.)
  zipPrefixes[]                PIN / postcode starts with any of these, e.g. "400", "110"
  childrenMin, childrenMax     number of children under 18 in the household
  childAgeMin, childAgeMax     at least one child within this age range
"""
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from services import india_cities

_CITY_ALIASES = {
    "bombay": "mumbai", "navi mumbai": "mumbai", "thane": "thane", "new delhi": "delhi", "delhi ncr": "delhi",
    "bangalore": "bengaluru", "bengaluru urban": "bengaluru", "calcutta": "kolkata", "madras": "chennai",
    "gurgaon": "gurugram", "poona": "pune", "baroda": "vadodara", "mysore": "mysuru", "trivandrum": "thiruvananthapuram",
    "cochin": "kochi", "vizag": "visakhapatnam", "benares": "varanasi", "banaras": "varanasi", "allahabad": "prayagraj",
    "pondicherry": "puducherry", "calicut": "kozhikode", "mangalore": "mangaluru", "belgaum": "belagavi",
}
OTHER = "__other__"
PROFILE_FIELDS = ("state", "city", "zip_code", "children_ages")


def norm_place(value: Any) -> str:
    v = re.sub(r"[^a-z ]", " ", str(value or "").lower())
    v = re.sub(r"\s+", " ", v).strip()
    v = re.sub(r"\b(city|district|urban)$", "", v).strip()
    return _CITY_ALIASES.get(v, v)


def norm_city(value: Any) -> str:
    """City comparison key: any spelling of a listed India city (aliases and merged
    suburbs: Noida = Gurugram = Delhi NCR) becomes the list name (services/india_cities.py)."""
    return norm_place(india_cities.canonical_city(value))


def norm_state(value: Any) -> str:
    return norm_place(india_cities.canonical_state(value))


def _ints(values: Any, lo: int, hi: int) -> List[int]:
    out = []
    for v in values if isinstance(values, list) else []:
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if lo <= n <= hi:
            out.append(n)
    return out


# ---------------------------------------------------------------------------
# Where the profile comes from
# ---------------------------------------------------------------------------

def from_panel_answers(answers: Dict[str, Any], today: Optional[date] = None) -> Dict[str, Any]:
    """Targeting fields from a panel member's profileAnswers; absent when never answered."""
    answers = answers or {}
    today = today or date.today()
    out: Dict[str, Any] = {}
    if str(answers.get("CORE_05") or "").strip():
        out["state"] = india_cities.canonical_state(answers["CORE_05"])
    if str(answers.get("CORE_06") or "").strip():
        out["city"] = india_cities.canonical_city(answers["CORE_06"])
    if str(answers.get("CORE_07") or "").strip():
        out["zip_code"] = str(answers["CORE_07"]).strip()
    count = answers.get("CORE_13")
    kids = answers.get("CORE_14")
    if isinstance(kids, list) and kids:
        ages = [today.year - int(k["birthYear"]) for k in kids
                if isinstance(k, dict) and str(k.get("birthYear") or "").isdigit()]
        out["children_ages"] = [a for a in ages if 0 <= a <= 17]
    elif str(count).strip() == "0" or answers.get("CORE_12") == 1:
        out["children_ages"] = []          # said none, or lives alone
    return out


def from_landing_answers(answers: Dict[str, Any]) -> Dict[str, Any]:
    """Targeting fields from the landing page's p_* answers (already cleaned)."""
    out: Dict[str, Any] = {}
    for field, key in (("state", "p_state"), ("city", "p_city"), ("zip_code", "p_zip")):
        if answers.get(key):
            out[field] = answers[key]
    if out.get("city"):
        out["city"] = india_cities.canonical_city(out["city"])
    if out.get("state"):
        out["state"] = india_cities.canonical_state(out["state"])
    if isinstance(answers.get("p_children"), list):
        out["children_ages"] = answers["p_children"]
    return out


def clean_answers(raw: Dict[str, Any]) -> Dict[str, Any]:
    """The p_* landing answers, validated; unknown keys dropped."""
    out: Dict[str, Any] = {}
    for key in ("p_state", "p_city", "p_town"):  # p_town: typed when the city is "Other"
        v = str(raw.get(key) or "").strip()[:80]
        if v:
            out[key] = v
    zip_code = re.sub(r"[^A-Za-z0-9 ]", "", str(raw.get("p_zip") or "")).strip().upper()[:10]
    if zip_code:
        out["p_zip"] = zip_code
    if isinstance(raw.get("p_children"), list):
        out["p_children"] = _ints(raw["p_children"], 0, 17)[:10]
    return out


# ---------------------------------------------------------------------------
# Criteria
# ---------------------------------------------------------------------------

def _list(raw: Any) -> List[str]:
    if isinstance(raw, str):
        raw = raw.split(",")
    return [str(v).strip() for v in (raw if isinstance(raw, list) else []) if str(v).strip()][:200]


def _int(raw: Any, lo: int, hi: int) -> Optional[int]:
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


def criteria(raw: Dict[str, Any]) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {
        "states": _list(raw.get("states")),
        "cities": _list(raw.get("cities")),
        "zipPrefixes": [re.sub(r"\s", "", z).upper() for z in _list(raw.get("zipPrefixes"))],
        "childrenMin": _int(raw.get("childrenMin"), 0, 10),
        "childrenMax": _int(raw.get("childrenMax"), 0, 10),
        "childAgeMin": _int(raw.get("childAgeMin"), 0, 17),
        "childAgeMax": _int(raw.get("childAgeMax"), 0, 17),
    }


def needed_fields(crit: Dict[str, Any]) -> List[str]:
    out = []
    if crit["states"]:
        out.append("state")
    if crit["cities"]:
        out.append("city")
    if crit["zipPrefixes"]:
        out.append("zip_code")
    if any(crit[k] is not None for k in ("childrenMin", "childrenMax", "childAgeMin", "childAgeMax")):
        out.append("children_ages")
    return out


def reasons(crit: Dict[str, Any], profile: Dict[str, Any]) -> List[str]:
    """Why this profile fails these criteria ([] = qualifies). Missing data fails as '<field>_missing'."""
    profile = profile or {}
    out = []
    if crit["states"]:
        state = norm_state(profile.get("state"))
        if not state:
            out.append("state_missing")
        elif state not in {norm_state(s) for s in crit["states"]}:
            out.append("state")
    if crit["cities"]:
        city = norm_city(profile.get("city"))
        if not city:
            out.append("city_missing")
        elif city not in {norm_city(c) for c in crit["cities"]}:
            out.append("city")
    if crit["zipPrefixes"]:
        z = re.sub(r"\s", "", str(profile.get("zip_code") or "")).upper()
        if not z:
            out.append("zip_missing")
        elif not any(z.startswith(p) for p in crit["zipPrefixes"]):
            out.append("zip")
    if "children_ages" in needed_fields(crit):
        ages = profile.get("children_ages")
        if not isinstance(ages, list):
            out.append("children_missing")
        else:
            if crit["childrenMin"] is not None and len(ages) < crit["childrenMin"]:
                out.append("children")
            elif crit["childrenMax"] is not None and len(ages) > crit["childrenMax"]:
                out.append("children")
            if crit["childAgeMin"] is not None or crit["childAgeMax"] is not None:
                lo = crit["childAgeMin"] if crit["childAgeMin"] is not None else 0
                hi = crit["childAgeMax"] if crit["childAgeMax"] is not None else 17
                if not any(lo <= a <= hi for a in ages):
                    out.append("child_age")
    return out


# ---------------------------------------------------------------------------
# Landing-page questions
# ---------------------------------------------------------------------------

def questions(crits: List[Dict[str, Any]], known: Dict[str, Any], country: str = "") -> List[Dict[str, Any]]:
    """Questions for fields some project screens on and the profile does not hold.
    State and city are asked as a list: every target place across the surveys, plus
    'Somewhere else' -- so the answer always matches how the criteria are written."""
    known = known or {}
    fields = []
    for c in crits:
        for f in needed_fields(c):
            if f not in fields and (known.get(f) in (None, "") if f != "children_ages" else not isinstance(known.get(f), list)):
                fields.append(f)
    out = []
    for f in fields:
        if f in ("state", "city"):
            places, seen = [], set()
            for c in crits:
                for p in c["states" if f == "state" else "cities"]:
                    p = india_cities.canonical_state(p) if f == "state" else india_cities.canonical_city(p)
                    if norm_place(p) not in seen:
                        seen.add(norm_place(p))
                        places.append(p)
            out.append({"id": f"p_{f}", "type": "select",
                        "text": "Which state do you live in?" if f == "state" else "Which city do you live in?",
                        "options": [{"value": p, "label": p} for p in sorted(places, key=str.lower)]
                        + [{"value": OTHER, "label": "Somewhere else"}]})
        elif f == "zip_code":
            india = country.upper() == "IN"
            out.append({"id": "p_zip", "type": "text",
                        "text": "What is your PIN code?" if india else "What is your postcode / ZIP code?",
                        "pattern": "^[1-9][0-9]{5}$" if india else "^[A-Za-z0-9 ]{3,10}$",
                        "placeholder": "6 digits" if india else ""})
        elif f == "children_ages":
            out.append({"id": "p_children", "type": "children",
                        "text": "How many children under 18 live in your household?",
                        "ageText": "Age of child", "max": 6})
    return out


def merge(profile: Dict[str, Any], *sources: Dict[str, Any]) -> Dict[str, Any]:
    """profile + targeting fields from the sources (earlier source wins; never overwrite a known value)."""
    out = dict(profile or {})
    for src in sources:
        for k in PROFILE_FIELDS:
            if k in (src or {}) and (out.get(k) in (None, "") and not isinstance(out.get(k), list)):
                out[k] = src[k]
    return out


def split_answers(answers: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(qualification answers, p_* profile answers)."""
    prof = {k: v for k, v in (answers or {}).items() if str(k).startswith("p_")}
    return {k: v for k, v in (answers or {}).items() if k not in prof}, prof
