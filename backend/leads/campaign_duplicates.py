"""
The same person stored more than once in the AI Database.

Matched on email, then LinkedIn profile, then full name + company (owner,
2026-12-13). The fullest record is kept with the best address; the other
addresses are stored on it. Two records are left for a person to decide
("review") when something says they may be two people: different names on one
LinkedIn profile, different profiles, or two working addresses at one company.

merge() copies every removed record to campaign_merged_records first.
"""
import re
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import unquote

from leads.campaign_buckets import email_verified, norm_email, parse_icp, LABEL, BAD_EMAIL

ARCHIVE = "campaign_merged_records"
WEBMAIL = {"gmail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com", "live.com", "icloud.com", "aol.com",
           "rediffmail.com", "protonmail.com", "zoho.com", "gmx.com", "yandex.com", "mail.com", "msn.com", "me.com",
           "ymail.com", "googlemail.com"}
# relationship and stop marks: if any copy of the person has one, the kept record has it
_STOP_MARKS = ("cold_outreach_blocked", "segment", "segment_how", "owner_segment", "company_relationship",
               "mail_two_way", "mail_two_way_at", "transferred_to_vendor_leads", "vendor_lead_id",
               "finance_customer_id", "won_opportunity_id", "promoted_to_client")
_JUNK_EMAIL = {"bounced", "personal_email", "personal_email_duplicate"}


def linkedin_slug(url: Any) -> str:
    """The profile's own name in the link. A /pub/dir/ link is a list of namesakes, not a person."""
    u = unquote(str(url or "")).lower()
    m = re.search(r"linkedin\.com/+in/+([^/?#\s]+)", u) or re.search(r"linkedin\.com/+pub/+(?!dir\b)([^?#\s]+)", u)
    return m.group(1).strip("/") if m else ""


def _letters(v: Any) -> str:
    return "".join(c for c in str(v or "").lower() if c.isalnum())


def _words(lead: Dict[str, Any]) -> List[str]:
    name = str(lead.get("name") or "").strip() or f"{lead.get('first_name') or ''} {lead.get('last_name') or ''}"
    return [w for w in re.split(r"[\W_]+", name.lower()) if w]


def full_name(lead: Dict[str, Any]) -> str:
    """Letters of the name, or "" when it cannot tell one person from another:
    a single word, or the company written where the name should be."""
    words = _words(lead)
    company = [w for w in re.split(r"[\W_]+", str(lead.get("company_name") or "").lower()) if w]
    if len(words) < 2:
        return ""
    if company and (set(company) <= set(words) or set(words) <= set(company) or (words[0] == company[0] and len(words[0]) > 3)):
        return ""
    return "".join(words)


def person_keys(lead: Dict[str, Any]) -> Dict[str, List[str]]:
    """{'email': [...], 'linkedin': [...], 'name': [...]}: records sharing one are the same person."""
    from leads.company_fit import normalise_name
    emails = [norm_email(lead.get("email"))] + [norm_email(e) for e in lead.get("merged_emails") or []]
    out = {"email": [e for e in emails if "@" in e], "linkedin": [], "name": []}
    out["linkedin"] = list(dict.fromkeys(
        s for s in map(linkedin_slug, [lead.get("linkedin_url"), *(lead.get("merged_linkedin") or [])]) if s))
    name = full_name(lead)
    if len(name) > 4:
        dom = re.sub(r"^www\.", "", str(lead.get("company_domain") or "").strip().lower())
        if not dom and "@" in emails[0]:
            dom = emails[0].split("@", 1)[1]
        if dom and dom not in WEBMAIL:
            out["name"].append(f"{name}|{dom}")
        company = normalise_name(lead.get("company_name") or "")
        if len(company) > 2 and company != "unknown":
            out["name"].append(f"{name}|{company}")
    return out


def may_be_two_people(group: List[Dict[str, Any]]) -> Optional[str]:
    names = [set(w) for w in map(_words, group) if w]
    if names and not any(all(a & b for b in names) for a in names):
        return "Different names"
    slugs = {s for s in (linkedin_slug(d.get("linkedin_url")) for d in group) if s}
    if len(slugs) > 1:
        return "Different LinkedIn profiles"
    if len(slugs) == 1 and all(linkedin_slug(d.get("linkedin_url")) for d in group):
        return None  # every copy carries the same profile
    per_domain = defaultdict(set)
    for d in group:
        if email_verified(d):
            e = norm_email(d.get("email"))
            per_domain[e.rsplit("@", 1)[-1]].add(e)
    if any(len(v) > 1 for k, v in per_domain.items() if k):
        return "Two working addresses at one company"
    return None


def find_groups(leads: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """[{records, how, review}] for every person stored more than once."""
    leads = [d for d in leads if not d.get("superseded_by")]  # already marked as someone's old address
    parent = list(range(len(leads)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: Dict[Tuple[str, str], int] = {}
    links: List[Tuple[int, str]] = []
    for i, d in enumerate(leads):
        for how, keys in person_keys(d).items():
            for k in keys:
                j = first.setdefault((how, k), i)
                if root(i) != root(j):
                    parent[root(i)] = root(j)
                    links.append((i, how))
    groups, hows = defaultdict(list), defaultdict(set)
    for i, d in enumerate(leads):
        groups[root(i)].append(d)
    for i, how in links:
        hows[root(i)].add(how)
    order = ("email", "linkedin", "name")
    return [{"records": g, "how": next(h for h in order if h in hows[r]), "review": may_be_two_people(g)}
            for r, g in groups.items() if len(g) > 1]


def _filled(d: Dict[str, Any]) -> int:
    return sum(v not in (None, "", [], {}) for v in d.values())


def _email_rank(d: Dict[str, Any], dead: Set[str]) -> int:
    e = norm_email(d.get("email"))
    if not e:
        return 0
    if e in dead or str(d.get("email_status") or "").lower() in BAD_EMAIL:
        return 1
    score = 4 if email_verified(d) else 3
    return score - (1 if e.rsplit("@", 1)[-1] in WEBMAIL else 0)


def plan_merge(group: List[Dict[str, Any]], dead: Set[str]) -> Dict[str, Any]:
    """-> {keep, remove, set, unset}. Pure; nothing is written."""
    def sales(d):
        return bool(d.get("rfq_ids") or d.get("finance_customer_id") or d.get("stage") in ("won", "discovery_call"))
    keep = max(group, key=lambda d: (sales(d), _email_rank(d, dead), _filled(d), -int(str(d["_id"])[:8], 16)))
    rest = sorted((d for d in group if d is not keep), key=lambda d: (-_email_rank(d, dead), -_filled(d)))
    upd: Dict[str, Any] = {}
    unset: Dict[str, str] = {}

    best = max([keep] + rest, key=lambda d: _email_rank(d, dead))
    if _email_rank(best, dead) > _email_rank(keep, dead):
        for f in ("email", "email_status", "email_source", "email_pattern_confidence", "verification_status_inhouse"):
            if best.get(f) is not None:
                upd[f] = best[f]
            elif keep.get(f) is not None:
                unset[f] = ""
    junk = keep.get("junk")
    if isinstance(junk, dict) and junk.get("reason") in _JUNK_EMAIL and "email" in upd and not best.get("junk"):
        unset["junk"] = ""

    skip = {"_id", "email", "junk", "business", "campaign_bucket", "campaign_reason", "campaign_status", "created_at",
            "updated_at", "raw_lead_id", "merged_ids", "merged_emails", "merged_linkedin", "merged_raw_ids",
            "email_alternatives", "cold_email_ready",
            "email_status", "email_source", "email_pattern_confidence", "verification_status_inhouse",
            "bounced_at", "bounced_email", "bounce_suppressed", "superseded_by", "superseded_at", "superseded_reason"}
    for d in rest:
        for k, v in d.items():
            if k in skip or v in (None, "", [], {}):
                continue
            have = upd.get(k, keep.get(k))
            if isinstance(v, list) and isinstance(have, list):
                more = [x for x in v if x not in have]
                if more:
                    upd[k] = have + more
            elif have in (None, "", [], {}) or (k in _STOP_MARKS and have is False):
                upd[k] = v
        if str(d.get("lead_status") or "") == "Negative":
            upd["lead_status"] = "Negative"

    # the ICP: copies that disagree are unclear, so a person decides
    icps = {b for b in (parse_icp(d.get("business")) for d in group) if b in LABEL}
    if len(icps) == 1:
        label = LABEL[next(iter(icps))]
        if keep.get("business") != label:
            upd["business"] = label
    elif len(icps) > 1:
        upd["business"] = ""

    final = norm_email(upd.get("email", keep.get("email")))
    emails = list(dict.fromkeys(e for d in [keep] + rest for e in
                                [norm_email(d.get("email"))] + [norm_email(x) for x in d.get("merged_emails") or []]
                                if e and e != final))
    if emails:
        upd["merged_emails"] = emails
        known = keep.get("email_alternatives") or []
        upd["email_alternatives"] = known + [e for e in emails if e not in known]
    final_url = upd.get("linkedin_url", keep.get("linkedin_url"))
    urls = list(dict.fromkeys(u for d in [keep] + rest for u in [d.get("linkedin_url"), *(d.get("merged_linkedin") or [])]
                              if u and u != final_url))
    if urls:
        upd["merged_linkedin"] = urls
    raw = list(dict.fromkeys(
        [str(x) for d in [keep] + rest for x in d.get("merged_raw_ids") or []] + [str(d["raw_lead_id"]) for d in rest if d.get("raw_lead_id")]))
    if raw:
        upd["merged_raw_ids"] = raw
    upd["merged_ids"] = list(dict.fromkeys(
        [str(x) for d in [keep] + rest for x in d.get("merged_ids") or []] + [str(d["_id"]) for d in rest]))
    return {"keep": keep, "remove": rest, "set": upd, "unset": unset, "icp_conflict": len(icps) > 1}


def all_records(client) -> List[Dict[str, Any]]:
    heavy = {"email_threads": 0, "email_message_ids": 0, "outreach_history": 0, "snippet": 0}
    return list(client["email_automation"]["leads_enriched"].find({}, heavy))


def merged_into(leads, email: Any = None, linkedin_url: Any = None, raw_lead_id: Any = None):
    """The kept record's _id when this is a copy that was merged away, else None.
    Every path that copies leads_raw into leads_enriched asks this first, so a
    merged copy neither comes back nor overwrites the record that was kept."""
    if raw_lead_id and (d := leads.find_one({"merged_raw_ids": str(raw_lead_id)}, {"_id": 1})):
        return d["_id"]
    email, url = norm_email(email), str(linkedin_url or "").strip()
    if email:
        if d := leads.find_one({"merged_emails": email}, {"_id": 1}):
            return d["_id"]
        if leads.find_one({"email": email}, {"_id": 1}):
            return None
    if url and (d := leads.find_one({"merged_linkedin": url}, {"_id": 1})):
        return d["_id"]
    return None


def merge(client, groups: List[Dict[str, Any]], by: str = "", now: Optional[datetime] = None) -> Dict[str, int]:
    """Merge the groups, keeping a full copy of every record removed."""
    from leads import campaign_buckets as cb
    now = now or datetime.utcnow()
    ea, tdb = client["email_automation"], client["torpedo"]
    leads, archive = ea["leads_enriched"], ea[ARCHIVE]
    dead = cb.do_not_mail(client)
    for f in ("merged_raw_ids", "merged_emails", "merged_linkedin"):
        leads.create_index(f, sparse=True)
    merged = removed = 0
    touched = []
    for g in groups:
        full = [d for d in (leads.find_one({"_id": r["_id"]}) for r in g["records"]) if d]
        if len(full) < 2:
            continue  # merged meanwhile
        p = plan_merge(full, dead)
        keep = p["keep"]
        ids = [str(d["_id"]) for d in p["remove"]]
        p["set"]["merged_raw_ids"] = list(dict.fromkeys(p["set"].get("merged_raw_ids", []) + [
            str(r["_id"]) for r in ea["leads_raw"].find({"enriched_lead_id": {"$in": ids}}, {"_id": 1})]))
        for d in p["remove"]:
            archive.update_one({"_id": d["_id"]}, {"$set": {
                "record": d, "kept_id": keep["_id"], "kept_before": keep, "how": g.get("how"), "by": by, "at": now}},
                upsert=True)
        # email and linkedin_url are unique: the copies go before the kept record takes their values
        for d in p["remove"]:
            leads.delete_one({"_id": d["_id"]})
            removed += 1
        change = {"$set": {**p["set"], "updated_at": now}}
        if p["unset"]:
            change["$unset"] = p["unset"]
        leads.update_one({"_id": keep["_id"]}, change)
        gone = [str(d["_id"]) for d in p["remove"]]
        tdb["outreach_leads_v2"].update_many({"lead_id": {"$in": gone}}, {"$set": {"lead_id": str(keep["_id"])}})
        ea["leads_raw"].update_many({"enriched_lead_id": {"$in": gone}}, {"$set": {"enriched_lead_id": str(keep["_id"])}})
        # one person, one place in the queue: the other addresses stop
        if p["set"].get("merged_emails"):
            tdb["outreach_leads_v2"].update_many(
                {"email": {"$in": p["set"]["merged_emails"]}, "workflow_status": {"$in": list(cb.ACTIVE)}},
                {"$set": {"workflow_status": "duplicate_person", "last_send_error": "same person, other address kept",
                          "updated_at": now}})
        touched.append(keep["_id"])
        merged += 1
    if touched:
        cb.sync(client, ids=touched, now=now)
    return {"people": merged, "records_removed": removed}
