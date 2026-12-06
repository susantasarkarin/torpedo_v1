"""
Ad Traffic sources registry (2026-12-05, Ad Traffic module phase 1).

Every ad source (Meta, Quora, Reddit, ChatGPT ads, Google, TikTok, and any added
later) is one entry here: how a click is recognised (utm_source names and the
platform's click-id parameter), which browser pixel it uses, and the extra URL
parameters its entry link carries (campaign / ad macros). All ad traffic enters
under ONE vendor, "Ad Traffic" (owner decision); the source is recorded on each
traffic record as `traffic_source`.

Built-in defaults reproduce the behaviour that existed before the registry
(same aliases, click ids, env vars for pixel ids). Admin edits are stored in
`ad_sources` (email_automation db) and override a default field by field;
new sources can be added there without code. Reads are synchronous against an
in-memory cache that async entry points refresh (refresh(), TTL 60 s), so the
existing sync callers (derive_traffic_source, get_platform_config) keep working
and an unreachable database simply means the defaults.

Pixel types are the browser loaders in Campaign_platform/src/utils/adPixels.js;
a source whose pixel type has no loader (or "none") fires no browser pixel.
"""
import copy
import os
import re
import time
from urllib.parse import urlencode
from typing import Any, Dict, List, Optional, Tuple

COLLECTION = "ad_sources"

# Pixel types: id format; `loader` = a browser loader exists in adPixels.js.
PIXEL_TYPES: Dict[str, Dict[str, Any]] = {
    "meta": {"id_pattern": r"^\d{5,20}$", "loader": True},
    "quora": {"id_pattern": r"^[A-Fa-f0-9]{32}$", "loader": True},
    "reddit": {"id_pattern": r"^[a-z][0-9]_[a-z0-9]{6,30}$", "loader": True},
    # OpenAI (ChatGPT ads) Measurement Pixel, oaiq: the docs give no id format, so a loose check.
    "openai": {"id_pattern": r"^[A-Za-z0-9_-]{4,64}$", "loader": True},
    "google_ads": {"id_pattern": r"^AW-\d{5,20}$", "loader": False},
    "tiktok": {"id_pattern": r"^[A-Z0-9]{10,30}$", "loader": False},
    "none": {"id_pattern": r"^$", "loader": False},
}

DEFAULT_SOURCES: Dict[str, Dict[str, Any]] = {
    "meta": {
        "name": "Facebook / Instagram (Meta)",
        "pixelType": "meta", "enabledDefault": True, "enabledEnv": "META_PIXEL_ENABLED",
        "pixelIdEnv": "META_PIXEL_ID", "pixelIdDefault": "",
        "clickIdParams": ["fbclid"],
        "utmAliases": ["facebook", "fb", "meta", "instagram", "ig", "messenger", "audience_network", "an"],
        # Meta fills these URL parameters itself (Ads Manager > URL parameters).
        "linkParams": "utm_campaign={{campaign.id}}&utm_content={{ad.id}}&adset_id={{adset.id}}"
                      "&campaign_name={{campaign.name}}&adset_name={{adset.name}}&ad_name={{ad.name}}"
                      "&placement={{placement}}&site_source_name={{site_source_name}}",
    },
    "quora": {
        "name": "Quora",
        "pixelType": "quora", "enabledDefault": True, "enabledEnv": "QUORA_PIXEL_ENABLED",
        "pixelIdEnv": "QUORA_PIXEL_ID", "pixelIdDefault": "",
        "clickIdParams": ["qclid"],
        "utmAliases": ["quora", "quora_ads"],
        "linkParams": "",
    },
    "reddit": {
        "name": "Reddit",
        "pixelType": "reddit", "enabledDefault": True, "enabledEnv": "REDDIT_PIXEL_ENABLED",
        "pixelIdEnv": "REDDIT_PIXEL_ID", "pixelIdDefault": "a2_k24tyf2yclpn",
        "clickIdParams": ["rdt_cid"],
        "utmAliases": ["reddit", "reddit_ads", "reditt"],  # "reditt": the Panel ad links' spelling
        "linkParams": "",
    },
    "chatgpt": {
        # ChatGPT ads (OpenAI), stage 6 (2026-12-05): ChatGPT appends `oppref` to the landing
        # URL; the oaiq Measurement Pixel stores it (__oppref cookie, 30 days) and reports
        # conversions (developers.openai.com/ads/measurement-pixel). Pixel id from
        # Ads Manager > Conversions, in OPENAI_PIXEL_ID or set on the Ad Traffic page.
        "name": "ChatGPT (OpenAI)",
        "pixelType": "openai", "enabledDefault": True, "enabledEnv": "OPENAI_PIXEL_ENABLED",
        "pixelIdEnv": "OPENAI_PIXEL_ID", "pixelIdDefault": "",
        "clickIdParams": ["oppref"],
        "utmAliases": ["chatgpt", "openai", "chatgpt_ads", "openai_ads"],
        "linkParams": "",
    },
    "google_ads": {
        "name": "Google Ads",
        "pixelType": "google_ads", "enabledDefault": False, "enabledEnv": "GOOGLE_ADS_ENABLED",
        "pixelIdEnv": "GOOGLE_ADS_TAG_ID", "pixelIdDefault": "",
        "clickIdParams": ["gclid"],
        "utmAliases": ["google", "google_ads", "googleads", "adwords"],
        "linkParams": "",
    },
    "tiktok": {
        "name": "TikTok",
        "pixelType": "tiktok", "enabledDefault": False, "enabledEnv": "TIKTOK_PIXEL_ENABLED",
        "pixelIdEnv": "TIKTOK_PIXEL_ID", "pixelIdDefault": "",
        "clickIdParams": ["ttclid"],
        "utmAliases": ["tiktok", "tiktok_ads"],
        "linkParams": "",
    },
}

# Fields an admin may set on a source (stored overrides).
EDITABLE = ("name", "enabled", "pixelType", "pixelId", "clickIdParams", "utmAliases", "linkParams", "notes")
_KEY = re.compile(r"^[a-z][a-z0-9_]{1,30}$")
_PARAM = re.compile(r"^[a-z][a-z0-9_]{1,30}$")
_ALIAS = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,40}$")
# The entry link's own parameters; a source's linkParams must not override them.
RESERVED_PARAMS = {"api", "route", "vid", "pid", "rid", "cc", "utm_source", "panel"}

_cache: Dict[str, Any] = {"overrides": {}, "at": 0.0}
_TTL = 60.0


def _merged() -> Dict[str, Dict[str, Any]]:
    """Defaults with stored overrides applied, plus sources that exist only in the database."""
    out = copy.deepcopy(DEFAULT_SOURCES)
    for key, doc in (_cache.get("overrides") or {}).items():
        base = out.get(key) or {"name": key, "pixelType": "none", "enabledDefault": True, "enabledEnv": "",
                                "pixelIdEnv": "", "pixelIdDefault": "", "clickIdParams": [], "utmAliases": [],
                                "linkParams": "", "custom": True}
        for field in EDITABLE:
            if field in doc and doc[field] is not None:
                base[field] = doc[field]
        out[key] = base
    return out


def all_sources() -> Dict[str, Dict[str, Any]]:
    return _merged()


def keys() -> List[str]:
    return list(_merged().keys())


def get(key: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(key, str):
        return None
    return _merged().get(key)


def utm_aliases() -> Dict[str, str]:
    """utm_source value (lower-case) -> source key. A source's own key is always an alias."""
    out: Dict[str, str] = {}
    for key, spec in _merged().items():
        out.setdefault(key, key)
        for alias in spec.get("utmAliases") or []:
            out.setdefault(str(alias).lower(), key)
    return out


def click_id_sources() -> List[Tuple[str, str]]:
    """(click-id parameter, source key) in registry order."""
    return [(param, key) for key, spec in _merged().items() for param in (spec.get("clickIdParams") or [])]


async def refresh(db, force: bool = False) -> None:
    """Reload stored overrides (at most once per TTL). Never raises: the defaults stay."""
    if not force and time.time() - _cache["at"] < _TTL:
        return
    _cache["at"] = time.time()
    try:
        docs = await db[COLLECTION].find({}).to_list(length=200)
        _cache["overrides"] = {d["key"]: d for d in docs if isinstance(d.get("key"), str)}
    except Exception as e:
        print(f"[warn] ad_sources refresh failed, using defaults: {e}")


def panel_signup_url(record: Dict[str, Any], content: str = "no_survey") -> str:
    """Ad Traffic dead end (stage 3, 2026-12-05): an ad visitor no survey fits, or who
    was screened out of every try, is offered SurveyFieldwork Panel signup, credited to
    the ad source through utm tags (the Panel stores them on the member and maps
    utm_source to its channel). Click ids are NOT passed: on the Panel fbclid / qclid
    mean a paid supplier claim."""
    base = (os.getenv("PANEL_SIGNUP_URL") or "https://surveyfieldwork.com/join").strip()
    record = record or {}
    tracking = record.get("adTracking") or {}
    params = {"utm_source": str(record.get("traffic_source") or "ads")[:40],
              "utm_medium": "ad_traffic", "utm_content": content}
    campaign = str(tracking.get("utm_campaign") or "").strip()
    if campaign and "{{" not in campaign:
        params["utm_campaign"] = campaign[:100]
    return f"{base}{'&' if '?' in base else '?'}{urlencode(params)}"


def set_overrides_for_tests(overrides: Dict[str, Dict[str, Any]]) -> None:
    _cache["overrides"] = overrides
    _cache["at"] = time.time()


def clean_source(raw: Any, key: str, existing: Optional[Dict[str, Any]] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """Validate an admin edit. Returns (fields to store, error)."""
    if not isinstance(raw, dict):
        return None, "body must be an object"
    if not _KEY.match(key or ""):
        return None, "key must be lower-case letters, digits or _ (2-31 chars, starting with a letter)"
    out: Dict[str, Any] = {}
    if "name" in raw:
        name = str(raw.get("name") or "").strip()
        if not name or len(name) > 60:
            return None, "name is required (max 60 chars)"
        out["name"] = name
    if "enabled" in raw:
        out["enabled"] = bool(raw.get("enabled"))
    if "pixelType" in raw:
        ptype = str(raw.get("pixelType") or "none").strip()
        if ptype not in PIXEL_TYPES:
            return None, f"pixelType must be one of {', '.join(PIXEL_TYPES)}"
        out["pixelType"] = ptype
    if "pixelId" in raw:
        pid = str(raw.get("pixelId") or "").strip()
        ptype = out.get("pixelType") or (existing or {}).get("pixelType") or "none"
        if pid and not re.match(PIXEL_TYPES[ptype]["id_pattern"], pid):
            return None, f"pixelId does not look like a {ptype} pixel id"
        out["pixelId"] = pid
    for field, pattern, label in (("clickIdParams", _PARAM, "click-id parameter"), ("utmAliases", _ALIAS, "utm_source name")):
        if field in raw:
            values = raw.get(field) or []
            if isinstance(values, str):
                values = [v for v in re.split(r"[\s,]+", values) if v]
            values = [str(v).strip().lower() for v in values]
            bad = [v for v in values if not pattern.match(v)]
            if bad:
                return None, f"bad {label}: {', '.join(bad)}"
            out[field] = list(dict.fromkeys(values))
    if "linkParams" in raw:
        lp = str(raw.get("linkParams") or "").strip().lstrip("?&")
        if len(lp) > 600 or re.search(r"[\s\"'<>]", lp):
            return None, "linkParams must be a query string without spaces or quotes (max 600 chars)"
        names = {part.split("=", 1)[0].lower() for part in lp.split("&") if part}
        if names & RESERVED_PARAMS:
            return None, f"linkParams may not set {', '.join(sorted(names & RESERVED_PARAMS))}"
        out["linkParams"] = lp
    if "notes" in raw:
        out["notes"] = str(raw.get("notes") or "")[:500]
    return out, ""


def conflicts(key: str, fields: Dict[str, Any]) -> str:
    """A utm_source name or click-id parameter already used by another source."""
    others = {k: v for k, v in _merged().items() if k != key}
    for param in fields.get("clickIdParams") or []:
        owner = next((k for k, v in others.items() if param in (v.get("clickIdParams") or [])), None)
        if owner:
            return f"click-id parameter {param} is already used by {owner}"
    for alias in fields.get("utmAliases") or []:
        owner = next((k for k, v in others.items() if alias == k or alias in (v.get("utmAliases") or [])), None)
        if owner:
            return f"utm_source {alias} is already used by {owner}"
    return ""
