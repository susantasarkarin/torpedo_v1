"""
Lead Import: new people from the Skrapp lists, every 5 minutes (owner, 2026-12-13).

Only free endpoints: account-lists, list/{id}/leads and account. Nothing here
finds or verifies an address, so it never costs a credit, sends mail or touches
outreach collections.

Skrapp returns a list's people NEWEST FIRST and `id` is a numeric string that
only grows (checked 2026-12-13). Each list keeps a high-water mark, `last_id`,
in email_automation.skrapp_pull_state (_id = the list id), so a run reads pages
only until it meets an id at or below it. People are saved oldest first and the
mark moves up only after each batch is saved: a crash part-way repeats the
batch, and matching (leads/lead_import.py) means a repeat adds nobody twice.
A person the ingestion skips (a shared mailbox, an unknown company) counts as
handled, so it is not asked for again for ever.

A run with nothing new does one GET for the lists and one small GET per list,
and does not read leads_enriched at all.
"""
import logging
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import requests

from leads import lead_import as li
from leads.icp_check import LABEL, parse_icp

logger = logging.getLogger(__name__)

BASE = "https://api.skrapp.io/api/v2"
LISTS_URL = f"{BASE}/account-lists"
STATE = "skrapp_pull_state"
RUN = "_run"
EVERY_MINUTES = 5
STALE_RUN = timedelta(minutes=15)
FIRST_LOOK = 25
PAGE = 500
CHUNK = 500
MAX_PAGES = 400
TIMEOUT = 30
CREDITS_CACHE = timedelta(minutes=10)
_CREDITS: Dict[str, Any] = {}

# Skrapp's email_status -> ours; invalid / nok drop the address
_STATUS = {"valid": "Valid", "ok": "Unknown", "oka": "Unknown", "catch-all": "Catch-All", "catch all": "Catch-All",
           "catchall": "Catch-All"}
_DROP = {"invalid", "nok"}


class Stop(Exception):
    """Skrapp refused us (key rejected, out of credits, rate limited): end this run, say why."""


class ListError(Exception):
    """One list could not be read; the other lists carry on."""


def enabled() -> bool:
    return os.getenv("SKRAPP_PULL_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


def _state(client):
    return client["email_automation"][STATE]


def _get(url: str, params: Dict[str, Any], key: str) -> Any:
    try:
        r = requests.get(url, params=params, headers={"X-Access-Key": key}, timeout=TIMEOUT)
    except Exception as e:
        raise ListError(f"Skrapp did not answer ({type(e).__name__})")
    if r.status_code in (401, 403):
        raise Stop("Skrapp refused the key or the account has no credits left (HTTP %d)" % r.status_code)
    if r.status_code == 429:
        raise Stop("Skrapp is rate limiting this account (HTTP 429); trying again next time")
    if r.status_code != 200:
        raise ListError(f"Skrapp answered HTTP {r.status_code}")
    try:
        return r.json()
    except Exception:
        raise ListError("Skrapp's answer could not be read")


def _num(v: Any) -> Optional[int]:
    s = str(v if v is not None else "").strip()
    return int(s) if s.isdigit() else None


def fetch_lists(key: str) -> List[Dict[str, Any]]:
    """Every people list on the account. Stops when a page repeats or is short."""
    lists, seen, page = [], set(), 1
    while page <= 50:
        d = _get(LISTS_URL, {"page": page, "pageSize": 100}, key)
        batch = d.get("data") if isinstance(d, dict) else d
        if not isinstance(batch, list) or not batch:
            break
        fresh = [x for x in batch if isinstance(x, dict) and x.get("id") is not None and str(x["id"]) not in seen]
        if not fresh:
            break
        for x in fresh:
            seen.add(str(x["id"]))
            lists.append(x)
        total = d.get("total_count") if isinstance(d, dict) else None
        if (total is not None and str(total).isdigit() and len(lists) >= int(total)) or len(batch) < 100:
            break
        page += 1
    return [x for x in lists if not str(x.get("type") or "").lower().startswith("compan")]


def new_people(key: str, list_id: Any, last_id: Optional[int]) -> List[Tuple[Optional[int], Dict[str, Any]]]:
    """[(numeric id or None, person)] with an id above `last_id`. One small look first;
    more pages only while every person on the page is still new."""
    out: List[Tuple[Optional[int], Dict[str, Any]]] = []
    start, size, seen_starts = None, FIRST_LOOK, set()
    for _ in range(MAX_PAGES):
        params: Dict[str, Any] = {"size": size}
        if start:
            params["start"] = start
        d = _get(f"{BASE}/list/{list_id}/leads", params, key)
        data = d.get("data") if isinstance(d, dict) else None
        if not isinstance(data, list):
            raise ListError("Skrapp's answer had no people list")
        reached = False
        for p in data:
            if not isinstance(p, dict):
                continue
            i = _num(p.get("id"))
            if i is not None and last_id is not None and i <= last_id:
                reached = True
                continue
            out.append((i, p))
        nxt = d.get("next_start")
        if reached or not data or not nxt or str(nxt) in seen_starts:
            break
        seen_starts.add(str(nxt))
        start, size = nxt, PAGE
    return out


def _linkedin(v: Any) -> str:
    v = str(v or "").strip()
    if v and not v.lower().startswith(("http://", "https://")):
        v = "https://www.linkedin.com/" + v.lstrip("/") if v.lower().startswith(("in/", "pub/", "sales/")) else "https://" + v
    return v


def _hq(v: Any) -> str:
    if isinstance(v, dict):
        return ", ".join(str(v[k]).strip() for k in ("city", "state", "country") if v.get(k))
    return str(v or "").strip()


def person(p: Dict[str, Any], list_name: str, business: Optional[str], now: datetime) -> Optional[Dict[str, Any]]:
    """One Skrapp person as a lead_import person, or None when there is nobody to store
    (no usable address and no LinkedIn profile)."""
    def s(k):
        return str(p.get(k) or "").strip()

    status = s("email_status").lower()
    email = s("email").lower()
    if status in _DROP or not li.EMAIL_RE.match(email):
        email = ""
    d: Dict[str, Any] = {"email": email, "name": s("name"), "first_name": s("first_n"), "last_name": s("last_n"),
                         "title": s("title"), "company_name": s("company"), "company_domain": s("domain"),
                         "linkedin_url": _linkedin(p.get("linkedin_url")), "location": s("location"),
                         "company_industry": s("company_industry"), "company_size": s("company_size"),
                         "company_founded": s("company_founded"), "company_headquarters": _hq(p.get("company_hq"))}
    if email:
        d["email_status"] = _STATUS.get(status, "Unknown")
        d["email_source"] = "skrapp_list"
    d = li.finish_person({k: v for k, v in d.items() if v})
    if not (d.get("email") or d.get("linkedin_url")):
        return None
    if business in LABEL:
        d["business"] = LABEL[business]
    marks: Dict[str, Any] = {"add": {"skrapp_lists": list_name}, "once": {"skrapp_imported_at": now}}
    if status:
        marks["set"] = {"skrapp_email_status": status}
    d["_marks"] = marks
    return d


def _claim(client, now: datetime) -> bool:
    """One run at a time across every process: a state document claimed atomically."""
    from pymongo.errors import DuplicateKeyError
    try:
        r = _state(client).update_one(
            {"_id": RUN, "$or": [{"running": {"$ne": True}}, {"beat_at": {"$lt": now - STALE_RUN}}]},
            {"$set": {"running": True, "beat_at": now, "started_at": now}}, upsert=True)
    except DuplicateKeyError:
        return False  # the document exists and is running
    return bool(r.matched_count or r.upserted_id)


def _beat(client) -> None:
    _state(client).update_one({"_id": RUN}, {"$set": {"beat_at": datetime.utcnow()}})


def _pull_list(client, key: str, lst: Dict[str, Any], now: datetime, tally: Dict[str, int]) -> None:
    state = _state(client)
    sid = str(lst["id"])
    st = state.find_one({"_id": sid}) or {}
    name = str(lst.get("name") or st.get("name") or sid)
    last = st.get("last_id") if isinstance(st.get("last_id"), int) else None
    found = new_people(key, sid, last)
    meta: Dict[str, Any] = {"name": name}
    for f in ("leads_count", "leadsCount", "count", "total"):
        if str(lst.get(f) or "").isdigit():
            meta["people"] = int(lst[f])
            break
    if any(st.get(k) != v for k, v in meta.items()):  # a quiet run writes nothing
        state.update_one({"_id": sid}, {"$set": meta}, upsert=True)
    if not found:
        return
    business = parse_icp(st.get("business")) if st.get("business") else None
    found.sort(key=lambda t: (t[0] is not None, t[0] or 0))  # oldest first, so the mark only ever moves up
    col = client["email_automation"]["leads_enriched"]
    stored = li.load_index(col)  # the one scan, only because there is someone new
    for i in range(0, len(found), CHUNK):
        part = found[i:i + CHUNK]
        people = [d for d in (person(p, name, business, now) for _, p in part) if d]
        tally["not_saved"] += len(part) - len(people)  # nothing to store: no usable address and no profile
        dec = li.decide(col, people, False, stored)
        out = li.write(client, dec, f"skrapp_list:{name}", "skrapp list", "skrapp", now, stored=stored)
        tally["new"] += out["added"]
        tally["not_saved"] += out["not_saved"] + out["skipped"]
        ids = [n for n, _ in part if n is not None]
        if ids:  # these are saved: move the mark up, never down, and count them as seen on the list
            last = max(ids + ([last] if last is not None else []))
            step: Dict[str, Any] = {"$set": {"last_id": last}}
            if "people" not in meta:  # Skrapp does not say how many people a list has
                step["$inc"] = {"people": len(ids)}
            state.update_one({"_id": sid}, step)
        _beat(client)


def pull(client=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """One run over every list. Never raises. -> {started, new, not_saved, error}."""
    if client is None:
        from db import get_client
        client = get_client()
    from leads import skrapp_client
    now = now or datetime.utcnow()
    try:
        keys = skrapp_client.keys(client)
        if not keys:
            return {"started": False, "error": "No Skrapp key is set"}
        if not _claim(client, now):
            return {"started": False, "error": None}
    except Exception as e:
        logger.exception("[SkrappPull] could not start")
        return {"started": False, "error": f"Could not start: {type(e).__name__}"}
    tally = {"new": 0, "not_saved": 0}
    errors: List[str] = []
    try:
        lists = fetch_lists(keys[0])
        for lst in lists:
            try:
                _pull_list(client, keys[0], lst, now, tally)
            except Stop:
                raise
            except Exception as e:
                logger.exception("[SkrappPull] list %s failed", lst.get("id"))
                errors.append(f"{lst.get('name') or lst.get('id')}: {str(e)[:120] or type(e).__name__}")
    except Stop as e:
        errors.append(str(e))
    except Exception as e:
        logger.exception("[SkrappPull] run failed")
        errors.append(str(e)[:200] or type(e).__name__)
    error = "; ".join(errors[:5]) or None
    try:
        _state(client).update_one({"_id": RUN}, {"$set": {
            "running": False, "last_run_at": datetime.utcnow(), "last_new": tally["new"],
            "last_not_saved": tally["not_saved"], "last_error": error}})
    except Exception:
        logger.exception("[SkrappPull] could not record the run")
    logger.info("[SkrappPull] %s error=%s", tally, error)
    return {"started": True, "error": error, **tally}


def credits_left(client) -> Optional[int]:
    """Email credits left (free read), kept for 10 minutes."""
    now = datetime.utcnow()
    if _CREDITS.get("at") and _CREDITS["at"] > now - CREDITS_CACHE:
        return _CREDITS["n"]
    from leads import skrapp_client
    n = skrapp_client.email_credits_left(client)
    _CREDITS.update(at=now, n=n)
    return n


def _iso(d: Any) -> Optional[str]:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(d, datetime) else None


def is_running(client, now: Optional[datetime] = None) -> bool:
    run = _state(client).find_one({"_id": RUN}) or {}
    return bool(run.get("running")) and bool(run.get("beat_at")) and run["beat_at"] > (now or datetime.utcnow()) - STALE_RUN


def status(client) -> Dict[str, Any]:
    """The Skrapp part of GET /summary. Reads small state documents only."""
    from leads import skrapp_client
    state = _state(client)
    run = state.find_one({"_id": RUN}) or {}
    lists = [{"id": d["_id"], "name": d.get("name") or d["_id"], "business": parse_icp(d.get("business")) or "",
              "people": int(d.get("people") or 0)} for d in state.find({"_id": {"$ne": RUN}})]
    lists.sort(key=lambda x: x["name"].lower())
    configured = skrapp_client.is_configured(client)
    return {"configured": configured, "credits_left": credits_left(client) if configured else None,
            "running": is_running(client), "last_run_at": _iso(run.get("last_run_at")),
            "last_new": int(run.get("last_new") or 0), "last_error": run.get("last_error") or None,
            "every_minutes": EVERY_MINUTES, "lists": lists}


def set_list_business(client, list_id: str, business: str, existing: bool, by: str,
                      now: Optional[datetime] = None) -> Dict[str, Any]:
    """The business unit new people from this list get. existing=True also fills
    people already imported from it whose business unit is blank."""
    now = now or datetime.utcnow()
    state = _state(client)
    st = state.find_one({"_id": list_id}) or {}
    name = st.get("name")
    if not name and existing:  # the list was never pulled: its name is needed to find its people
        from leads import skrapp_client
        keys = skrapp_client.keys(client)
        if keys:
            try:
                name = next((str(x.get("name")) for x in fetch_lists(keys[0]) if str(x.get("id")) == list_id), None)
            except Exception:
                name = None
    update: Dict[str, Any] = {"business": business}
    if name:
        update["name"] = name
    state.update_one({"_id": list_id}, {"$set": update}, upsert=True)
    updated = 0
    if existing and business and name:
        r = client["email_automation"]["leads_enriched"].update_many(
            {"skrapp_lists": name, "business": {"$in": [None, ""]}},
            {"$set": {"business": LABEL[business], "business_how": "skrapp list", "business_by": by,
                      "business_at": now, "updated_at": now}})
        updated = int(getattr(r, "matched_count", 0) or 0)
    return {"business": business, "updated": updated}
