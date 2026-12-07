"""
India city list (metro / tier 1 / tier 2): one list for the landing page, the
SurveyFieldwork Panel and project city targeting, so a respondent's answer and a
project's target are always the same name (owner, 2026-12-06).

Data: backend/data/india_cities.json (the Panel keeps a copy of that file).
Metro suburbs and satellite towns are merged into their metro: Noida, Gurugram,
Ghaziabad and Faridabad are "Delhi NCR"; Thane and Navi Mumbai are "Mumbai".
"""
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

_PATH = Path(__file__).resolve().parent.parent / "data" / "india_cities.json"
OTHER = "__other__"


def _key(value: Any) -> str:
    v = re.sub(r"[^a-z]", "", str(value or "").lower())
    return re.sub(r"(city|district|urban)$", "", v) or v


@lru_cache(maxsize=1)
def data() -> Dict[str, Any]:
    with open(_PATH, encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=1)
def _index() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for city in data()["cities"]:
        for name in [city["name"], *city.get("aliases", [])]:
            out[_key(name)] = city
    return out


@lru_cache(maxsize=1)
def _state_index() -> Dict[str, str]:
    d = data()
    out = {_key(s): s for s in d["states"]}
    out.update({_key(k): v for k, v in d.get("stateAliases", {}).items()})
    return out


def city(value: Any) -> Optional[Dict[str, Any]]:
    """The list entry for any spelling ("Bangalore", "Noida", "Kolkata City"), or None."""
    k = _key(value)
    return _index().get(k) if k else None


def canonical_city(value: Any) -> str:
    """The list name for a listed city or alias; anything else unchanged."""
    entry = city(value)
    return entry["name"] if entry else str(value or "").strip()


def canonical_state(value: Any) -> str:
    k = _key(value)
    return _state_index().get(k, str(value or "").strip()) if k else ""


def tier_cities(tier: str) -> List[str]:
    return [c["name"] for c in data()["cities"] if c["tier"] == tier]


def public_list() -> Dict[str, Any]:
    """What the landing page and the project editor need."""
    d = data()
    return {
        "version": d["version"],
        "other": d["other"],
        "states": d["states"],
        "stateAliases": d.get("stateAliases", {}),
        "tiers": d["tiers"],
        "cities": [{"name": c["name"], "label": c.get("label") or c["name"], "tier": c["tier"],
                    "states": c["states"], "aliases": c.get("aliases", [])} for c in d["cities"]],
    }
