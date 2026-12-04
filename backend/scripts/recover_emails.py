"""
RECOVER EMAILS: Google CSE + Qwen discovery, Skrapp verification
=================================================================
Finds a real address for leads outreach never reached and only ever sends to
an address Skrapp's verifier calls "valid".

Cohorts (one row per person, keyed by leads_enriched _id):
  bounced     enrolled, every send bounced, never delivered, never replied or
              unsubscribed
  no_email    basket A/B/C, no address, never enrolled
  unenrolled  basket A/B/C, has an address, never enrolled (verify only)

Per lead:
  1. Google CSE  '"First Last" "@domain"'  (counts against the shared
     GOOGLE_CSE_DAILY_LIMIT via leads.google_rate_limit.reserve_query_slot)
  2. An LLM (platform_core.ladder, cheapest rung first) picks the person's
     address out of the results. The pick is rejected unless it appears verbatim in the results,
     is on the company domain, and follows a name pattern for THIS person
     (inhouse_verifier.pattern_of) - so the model can select, never invent.
  3. Nothing found -> Skrapp email finder (1 credit only when it finds one).
  4. Skrapp verifier. Only "valid" is sendable; catch-all / invalid / unknown
     are recorded and not sent.

Progress lives in torpedo.email_recovery (one doc per lead), so re-runs skip
finished leads and nothing is paid for twice.

Modes:
    python -m scripts.recover_emails                       # counts only, no calls
    python -m scripts.recover_emails --run --limit 20      # search + verify, writes
                                                           #   only email_recovery
    python -m scripts.recover_emails --run --apply --limit 20
        # also writes the verified address to leads_enriched / leads_raw and
        # (re)enrolls it in outreach with sendable=True
    python -m scripts.recover_emails --apply-verified      # apply results already
                                                           #   verified by --run

Sending itself stays with the outreach scheduler, its per-mailbox daily cap
and the outreach kill switch.
"""

import argparse
import logging
import os
import re
import sys
import time
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

import requests
from bson import ObjectId
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

from db import legacy, outreach, settings  # noqa: E402  (run as `python -m scripts.recover_emails` from backend/)

logger = logging.getLogger("recover_emails")

GCSE_API_URL = "https://www.googleapis.com/customsearch/v1"
SKRAPP_API_BASE = os.getenv("SKRAPP_API_BASE", "https://api.skrapp.io").rstrip("/")
QUERY_DELAY_SECONDS = float(os.getenv("GOOGLE_CSE_QUERY_DELAY", "2"))
ABC = ("A", "B", "C")
DONE = {"applied", "not_found", "invalid", "catch_all", "rejected"}
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")

QWEN_SYSTEM = (
    "You extract one person's work email address from web search results. "
    "Only return an address that is written in the results and clearly "
    "belongs to the named person. Never construct or guess an address. "
    'Reply with JSON only: {"email": "<address>"} or {"email": null}.'
)
PICK_TASK = "recover_emails_pick"
PICK_SCHEMA = {
    "type": "object",
    "properties": {"email": {"type": ["string", "null"]}},
    "required": ["email"],
}


# ---------------------------------------------------------------------------
# Cohorts
# ---------------------------------------------------------------------------

def _s(x: Any) -> Optional[str]:
    return str(x).strip().lower() if x else None


def _oid(x: str) -> Any:
    try:
        return ObjectId(x)
    except Exception:
        return x


def bounced_cohort(c: Dict[str, Any]) -> List[str]:
    t = c["torpedo"]
    delivered: Set[str] = set()
    opted_out: Set[str] = set()
    for d in t["outreach_sends_v2"].find({}, {"lead_id": 1, "status": 1,
                                              "reply_received": 1, "unsubscribed": 1}):
        lid = _s(d.get("lead_id"))
        if not lid:
            continue
        if d.get("status") == "sent":
            delivered.add(lid)
        if d.get("reply_received") or d.get("unsubscribed"):
            opted_out.add(lid)
    bounced: Set[str] = set()
    for d in t["outreach_leads_v2"].find(
            {"$or": [{"bounced_at": {"$ne": None}},
                     {"workflow_status": {"$in": ["bounced", "needs_human_intervention"]}}]},
            {"lead_id": 1, "workflow_status": 1, "replied_at": 1}):
        lid = _s(d.get("lead_id"))
        if not lid:
            continue
        if d.get("replied_at") or d.get("workflow_status") == "replied":
            opted_out.add(lid)
        bounced.add(lid)
    return sorted(bounced - delivered - opted_out)


def _enrolled(c: Dict[str, Any]) -> Tuple[Set[str], Set[str]]:
    ids, emails = set(), set()
    for d in c["torpedo"]["outreach_leads_v2"].find({}, {"lead_id": 1, "email": 1}):
        if d.get("lead_id"):
            ids.add(_s(d["lead_id"]))
        if d.get("email"):
            emails.add(_s(d["email"]))
    return ids, emails


def unenrolled_cohorts(c: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    ids, emails = _enrolled(c)
    no_email, has_email = [], []
    for d in c["email_automation"]["leads_enriched"].find(
            {"classification_basket": {"$in": list(ABC)},
             "cold_outreach_blocked": {"$ne": True}},
            {"email": 1}):
        lid = _s(d["_id"])
        e = _s(d.get("email"))
        if lid in ids or (e and e in emails):
            continue
        (has_email if e else no_email).append(str(d["_id"]))
    return no_email, has_email


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def _person(doc: Dict[str, Any]) -> Tuple[str, str, str, str]:
    name = (doc.get("name") or "").strip()
    first = (doc.get("first_name") or (name.split()[0] if name else "")).strip()
    last = (doc.get("last_name") or (name.split()[-1] if len(name.split()) > 1 else "")).strip()
    domain = (doc.get("company_domain") or "").strip().lower()
    domain = re.sub(r"^https?://", "", domain).split("/")[0].removeprefix("www.")
    return name or f"{first} {last}".strip(), first, last, domain


def google_search(first: str, last: str, domain: str) -> Optional[str]:
    """Search text for the person, or None when the CSE quota is spent."""
    from leads.google_rate_limit import reserve_query_slot
    ok, reason = reserve_query_slot()
    if not ok:
        logger.warning("Google CSE quota reached: %s", reason)
        return None
    resp = requests.get(GCSE_API_URL, params={
        "key": os.getenv("GOOGLE_API_KEY", ""),
        "cx": os.getenv("GOOGLE_CSE_ID", ""),
        "q": f'"{first} {last}" "@{domain}"',
        "num": 10,
    }, timeout=20)
    time.sleep(QUERY_DELAY_SECONDS)
    if resp.status_code == 429:
        logger.warning("Google CSE returned 429")
        return None
    resp.raise_for_status()
    items = resp.json().get("items") or []
    return "\n\n".join(
        f"{i.get('title', '')}\n{i.get('link', '')}\n{i.get('snippet', '')}"
        for i in items)


def _domain_ok(email: str, domain: str) -> bool:
    d = email.rsplit("@", 1)[-1].lower()
    return d == domain or d.endswith("." + domain) or domain.endswith("." + d)


def _pick_problems(d: Any) -> List[str]:
    return [] if isinstance(d, dict) else ["reply is not a JSON object"]


def qwen_pick(name: str, company: str, domain: str, text: str) -> Optional[str]:
    """LLM selects an address from the results (platform_core.ladder); validated, never trusted."""
    from platform_core import ladder
    from leads.inhouse_verifier import pattern_of
    from leads.bounce_recovery import is_unsendable_domain

    found = {e.lower() for e in EMAIL_RE.findall(text)}
    if not found:
        return None
    user = (f"Person: {name}\nCompany: {company}\nCompany email domain: {domain}\n\n"
            f"Search results:\n{text[:6000]}")
    try:
        out, _tier, _attempts = ladder.escalate_json(
            task=PICK_TASK, system=QWEN_SYSTEM, user=user, schema=PICK_SCHEMA,
            check=_pick_problems, max_tokens=80)
    except Exception as e:
        logger.warning("ladder call failed for %s: %s", name, e)
        return None
    if out is None:  # no cloud tier answered: skip the record, never guess
        logger.warning("no LLM tier answered for %s; skipping", name)
        return None
    email = _s(out.get("email"))
    if not email or email not in found:
        return None
    if not _domain_ok(email, domain) or is_unsendable_domain(email):
        return None
    if not pattern_of(email, name):
        return None
    return email


def _skrapp_key(c: Dict[str, Any]) -> str:
    key = os.getenv("SKRAPP_API_KEY") or os.getenv("SKRAPP_API_KEY_1") or ""
    if not key:
        cfg = c["torpedo_settings"]["app_settings"].find_one({"_id": "app_config"}) or {}
        key = cfg.get("skrapp_api_key_1") or ""
    return key


def skrapp_find(key: str, first: str, last: str, domain: str) -> Optional[str]:
    resp = requests.get(f"{SKRAPP_API_BASE}/api/v2/find",
                        params={"firstName": first, "lastName": last, "domain": domain},
                        headers={"X-Access-Key": key}, timeout=30)
    if resp.status_code != 200:
        logger.warning("skrapp find %s: HTTP %s", domain, resp.status_code)
        return None
    email = _s(resp.json().get("email"))
    return email if email and _domain_ok(email, domain) else None


def skrapp_verify(key: str, email: str) -> str:
    """valid | catch-all | invalid | unknown"""
    resp = requests.get(f"{SKRAPP_API_BASE}/v3/verify", params={"email": email},
                        headers={"X-Access-Key": key}, timeout=60)
    if resp.status_code != 200:
        logger.warning("skrapp verify %s: HTTP %s", email, resp.status_code)
        return "unknown"
    return (resp.json().get("email_status") or "unknown").lower()


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------

def apply_result(c: Dict[str, Any], lead_id: str, cohort: str, email: str, source: str) -> str:
    """Write a verified address and (re)enroll it. Returns the new state."""
    from leads.canonical_ingestion import _auto_enroll_in_outreach

    t, ea = c["torpedo"], c["email_automation"]
    now = datetime.utcnow()
    if t["outreach_bounce_suppression"].find_one({"email": email}):
        return "rejected"
    taken = t["outreach_leads_v2"].find_one({"email": email, "lead_id": {"$ne": lead_id}})
    if taken:
        return "rejected"  # dedup is per address: someone already holds it

    stamp = {"email": email, "email_source": f"recover_emails:{source}",
             "email_status": "verified", "updated_at": now}
    enr = ea["leads_enriched"].find_one_and_update({"_id": _oid(lead_id)}, {"$set": stamp})
    if not enr:
        return "rejected"
    if enr.get("raw_lead_id"):
        ea["leads_raw"].update_one({"_id": _oid(str(enr["raw_lead_id"]))}, {"$set": stamp})

    gate = {"sendable": True, "verification_status": "skrapp:valid", "verified_at": now}
    if cohort == "bounced":
        rows = list(t["outreach_leads_v2"].find({"lead_id": lead_id}))
        active = {x["campaign_id"] for x in t["outreach_campaigns_v2"].find(
            {"is_active": True}, {"campaign_id": 1})}
        rows.sort(key=lambda r: (r.get("campaign_id") not in active,
                                 r.get("workflow_status") == "paused_duplicate_brand"))
        if not rows:
            return "rejected"
        t["outreach_leads_v2"].update_one({"_id": rows[0]["_id"]}, {"$set": {
            **gate, "email": email, "workflow_status": "not_started",
            "current_step": 0, "next_send_at": now, "bounced_at": None,
            "bounce_recovery_method": f"recover_emails:{source}",
            "bounce_recovery_status": "recovered", "updated_at": now}})
    else:
        _auto_enroll_in_outreach({**enr, **stamp}, lead_id)
        res = t["outreach_leads_v2"].update_many(
            {"email": email, "workflow_status": "not_started"}, {"$set": gate})
        if not res.matched_count:
            return "not_enrolled"  # no active campaign for its basket
    return "applied"


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def _iter_todo(state, cohorts: Dict[str, List[str]], retry_unknown: bool) -> Iterator[Tuple[str, str]]:
    skip = DONE | {"verified"} | (set() if retry_unknown else {"unknown"})
    seen = {d["_id"]: d.get("status") for d in state.find({}, {"status": 1})}
    for cohort, ids in cohorts.items():
        for lid in ids:
            if seen.get(lid) not in skip:
                yield cohort, lid


def process(c: Dict[str, Any], cohort: str, lead_id: str, key: str, apply: bool) -> Optional[str]:
    """Returns the lead's new status, or None to stop the run (quota)."""
    ea, state = c["email_automation"], c["torpedo"]["email_recovery"]
    doc = ea["leads_enriched"].find_one({"_id": _oid(lead_id)})
    rec: Dict[str, Any] = {"cohort": cohort, "updated_at": datetime.utcnow()}
    if not doc:
        rec["status"] = "rejected"
    else:
        name, first, last, domain = _person(doc)
        email, source = None, None
        if cohort == "unenrolled":
            email, source = _s(doc.get("email")), "existing"
        elif not (first and last and domain):
            rec["status"] = "not_found"
            rec["reason"] = "missing name or company domain"
        else:
            bad = {_s(doc.get("email"))} if cohort == "bounced" else set()
            text = google_search(first, last, domain)
            if text is None:
                return None
            email = qwen_pick(name, doc.get("company_name") or "", domain, text)
            source = "google_qwen"
            if email in bad:
                email = None
            if not email and key:
                email, source = skrapp_find(key, first, last, domain), "skrapp_find"
                if email in bad:
                    email = None
            if not email:
                rec["status"] = "not_found"
        if email and c["torpedo"]["outreach_bounce_suppression"].find_one({"email": email}):
            rec.update(candidate=email, status="rejected", reason="suppressed")
            email = None
        if email:
            verdict = skrapp_verify(key, email)
            rec.update(candidate=email, source=source, verify=verdict)
            rec["status"] = {"valid": "verified", "catch-all": "catch_all",
                             "invalid": "invalid"}.get(verdict, "unknown")
            if rec["status"] == "verified" and apply:
                rec["status"] = apply_result(c, lead_id, cohort, email, source)
    state.update_one({"_id": lead_id}, {"$set": rec,
                                        "$inc": {"attempts": 1}}, upsert=True)
    return rec["status"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true", help="search + verify (paid calls)")
    ap.add_argument("--apply", action="store_true", help="also write and enroll verified addresses")
    ap.add_argument("--apply-verified", action="store_true",
                    help="apply addresses already verified by an earlier --run")
    ap.add_argument("--cohort", choices=["bounced", "no_email", "unenrolled", "all"], default="all")
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--retry-unknown", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    # The three databases this script touches, via db.py handles (same names as before).
    c = {"torpedo": outreach(), "email_automation": legacy(), "torpedo_settings": settings()}
    state = c["torpedo"]["email_recovery"]

    if args.apply_verified:
        n = 0
        for d in state.find({"status": "verified"}).limit(args.limit):
            st = apply_result(c, d["_id"], d["cohort"], d["candidate"], d.get("source") or "")
            state.update_one({"_id": d["_id"]}, {"$set": {"status": st, "updated_at": datetime.utcnow()}})
            n += 1
            logger.info("%s %s -> %s", d["_id"], d["candidate"], st)
        print(f"applied {n}")
        return 0

    no_email, unenrolled = unenrolled_cohorts(c)
    cohorts = {"bounced": bounced_cohort(c), "no_email": no_email, "unenrolled": unenrolled}
    if args.cohort != "all":
        cohorts = {args.cohort: cohorts[args.cohort]}
    for k, v in cohorts.items():
        print(f"cohort {k}: {len(v)}")
    print("state:", {d["_id"]: d["n"] for d in state.aggregate(
        [{"$group": {"_id": "$status", "n": {"$sum": 1}}}])})
    if not args.run:
        return 0

    key = _skrapp_key(c)
    if not key:
        print("SKRAPP_API_KEY is not set; refusing to run (nothing can be verified).")
        return 2

    tally: Dict[str, int] = {}
    for i, (cohort, lid) in enumerate(_iter_todo(state, cohorts, args.retry_unknown)):
        if i >= args.limit:
            break
        st = process(c, cohort, lid, key, args.apply)
        if st is None:
            print("stopping: Google CSE quota exhausted for now")
            break
        tally[st] = tally.get(st, 0) + 1
        logger.info("[%s] %s -> %s", cohort, lid, st)
    print("run:", tally)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
