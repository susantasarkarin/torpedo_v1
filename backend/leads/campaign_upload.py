"""
Campaign > Upload: a CSV or Excel file into the AI Database.

read_table   the file's rows
match_columns  file columns -> our fields, by name and then by content
plan         what each row will do (new / already stored / repeated in the file
             / can't be used), and the bucket it will go to -- nothing written
run          does exactly what plan() said
"""
import csv
import difflib
import io
import logging
import re
from collections import Counter
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from leads import campaign_buckets as cb
from leads.campaign_duplicates import linkedin_slug, person_keys

logger = logging.getLogger(__name__)

MAX_BYTES = 60 * 1024 * 1024
MAX_ROWS = 100_000
JOBS = "campaign_upload_jobs"

# field -> (label, column names it is known by; first match wins, in this order)
COLUMNS: Dict[str, Tuple[str, List[str]]] = {
    "email": ("Email", ["email", "email address", "work email", "business email", "e-mail", "email id", "mail",
                        "primary email", "email 1", "corporate email", "contact email"]),
    "icp": ("ICP", ["icp", "business", "icp segment", "bucket", "cold mail bucket", "campaign", "brand", "division",
                    "business unit", "service", "basket", "classification basket", "target business"]),
    "first_name": ("First name", ["first name", "firstname", "given name", "first", "forename"]),
    "last_name": ("Last name", ["last name", "lastname", "surname", "family name", "last"]),
    "name": ("Full name", ["full name", "name", "contact name", "person", "contact", "lead name"]),
    "title": ("Job title", ["job title", "title", "designation", "position", "role", "headline"]),
    "company_name": ("Company", ["company name", "company", "organization", "organisation", "account", "employer",
                                 "account name", "current company"]),
    "company_domain": ("Company domain", ["company domain", "domain", "website domain", "email domain"]),
    "company_website": ("Company website", ["company website", "website", "company url", "web site", "url"]),
    "linkedin_url": ("LinkedIn profile", ["linkedin url", "linkedin", "linkedin profile", "person linkedin url",
                                          "profile url", "linkedin profile url", "contact linkedin url"]),
    "email_status": ("Email status", ["email status", "email verification", "verification status", "email validity",
                                      "email quality", "verification"]),
    "phone": ("Phone", ["phone", "phone number", "mobile", "mobile phone", "telephone", "direct phone", "work phone",
                        "contact number"]),
    "location": ("Location", ["location", "city", "person location"]),
    "country": ("Country", ["country", "country region"]),
    "company_industry": ("Industry", ["company industry", "industry", "sector", "vertical"]),
    "company_size": ("Company size", ["company size", "employees", "employee count", "number of employees", "headcount",
                                      "company employee count range", "company employee count", "size"]),
    "company_headquarters": ("Headquarters", ["company headquarters", "headquarters", "hq", "company location"]),
    "company_linkedin_url": ("Company LinkedIn", ["company linkedin url", "company linkedin"]),
    "seniority_level": ("Seniority", ["seniority level", "seniority", "level"]),
    "department": ("Department", ["department", "function", "team"]),
    "notes": ("Notes", ["notes", "note", "comments", "remarks"]),
    "lead_id": ("Torpedo record ID", ["record id", "lead id", "torpedo record id"]),
}
LABELS = {f: v[0] for f, v in COLUMNS.items()}
EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[a-z]{2,}$", re.I)
_EMPTY = {"", "-", "--", "n/a", "na", "null", "none", "nan", "#n/a"}
_STATUS = {"valid": "Valid", "verified": "Valid", "deliverable": "Valid", "ok": "Valid", "safe": "Valid",
           "delivered": "Delivered", "invalid": "Invalid", "undeliverable": "Invalid", "bad": "Invalid",
           "bounced": "bounced", "bounce": "bounced", "catch all": "Catch-All", "accept all": "Catch-All",
           "risky": "Risky", "unknown": "Unknown", "predicted": "Predicted", "likely": "Likely", "guessed": "Predicted"}


class UploadError(ValueError):
    """Something about the file a person can fix; the message is shown as is."""


def _words(v: Any) -> str:
    v = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(v or ""))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", v.lower()).split())


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = " ".join(str(v).split())
    if s[:2] in ("'=", "'@", "'+", "'-"):  # our own download marks these so Excel shows them as text
        s = s[1:]
    return "" if s.lower() in _EMPTY else s


def read_table(data: bytes, filename: str) -> Tuple[List[str], List[List[str]]]:
    """-> (headers, rows). The first row with two or more filled cells is the header."""
    if len(data) > MAX_BYTES:
        raise UploadError("The file is larger than 60 MB. Split it and upload the parts.")
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            raise UploadError("This Excel file can't be opened. Save it again as .xlsx or .csv and retry.")
        sheets = [[[_cell(c) for c in row] for row in ws.iter_rows(values_only=True)] for ws in wb.worksheets
                  if hasattr(ws, "iter_rows")]
        table = max(sheets, key=len) if sheets else []  # the sheet with the data
    elif name.endswith((".csv", ".tsv", ".txt")):
        for enc in ("utf-8-sig", "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "cp1252", "latin-1"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        head = text[:20000].split("\n", 1)[0]
        delimiter = max(",;\t|", key=head.count)
        csv.field_size_limit(10_000_000)
        table = [[_cell(c) for c in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
    elif name.endswith(".xls"):
        raise UploadError("Old .xls files aren't supported. Save the file as .xlsx or .csv and retry.")
    else:
        raise UploadError("Choose a .csv or .xlsx file.")
    start = next((i for i, r in enumerate(table[:20]) if sum(bool(c) for c in r) >= 2), None)
    if start is None:
        start = 0 if table and any(table[0]) else None
    if start is None:
        raise UploadError("The file is empty.")
    headers, seen = [], Counter()
    for i, h in enumerate(table[start]):
        h = h or f"Column {i + 1}"
        seen[h] += 1
        headers.append(h if seen[h] == 1 else f"{h} ({seen[h]})")
    rows = [(r + [""] * len(headers))[:len(headers)] for r in table[start + 1:] if any(r)]
    if not rows:
        raise UploadError("The file has column names but no records.")
    if len(rows) > MAX_ROWS:
        raise UploadError(f"The file has {len(rows):,} records. Upload at most {MAX_ROWS:,} at a time.")
    return headers, rows


def match_columns(headers: List[str], rows: List[List[str]]) -> Dict[str, str]:
    """-> {our field: file column}. Exact names first, then content, then close spellings."""
    words = {h: _words(h) for h in headers}
    used: Dict[str, str] = {}

    def free(h):
        return h not in used.values()

    for field, (_, names) in COLUMNS.items():
        for n in names:
            hit = next((h for h in headers if free(h) and words[h] == _words(n)), None)
            if hit:
                used[field] = hit
                break

    def share(h, test):
        i = headers.index(h)
        vals = [r[i] for r in rows[:300] if r[i]]
        return sum(bool(test(v)) for v in vals) / len(vals) if len(vals) else 0

    for field, test in (("email", EMAIL_RE.match), ("linkedin_url", linkedin_slug), ("icp", cb.parse_icp)):
        if field in used and (field == "icp" or share(used[field], test) > 0.5 or share(used[field], test) == 0 and
                              not any(share(h, test) > 0.5 for h in headers if free(h))):
            continue
        best = max((h for h in headers if free(h)), key=lambda h: share(h, test), default=None)
        if best and share(best, test) > 0.6:
            used[field] = best

    for field, (_, names) in COLUMNS.items():
        if field in used:
            continue
        known = [_words(n) for n in names if len(_words(n)) > 4]
        for h in headers:
            if free(h) and difflib.get_close_matches(words[h], known, n=1, cutoff=0.86):
                used[field] = h
                break
    return used


def clean_row(row: List[str], at: Dict[str, int], icp_map: Dict[str, str], default_icp: Optional[str]) -> Dict[str, Any]:
    """One file row as record fields, plus _icp_raw / _bad_email for the preview."""
    d: Dict[str, Any] = {f: row[i] for f, i in at.items() if row[i]}
    raw_icp = d.pop("icp", "")
    icp = icp_map.get(raw_icp) or cb.parse_icp(raw_icp) or (default_icp if not raw_icp else None)
    if icp:
        d["business"] = cb.icp_label(icp)
    d["_icp_raw"] = raw_icp
    email = cb.norm_email(d.pop("email", "")).removeprefix("mailto:").strip("<>;, ")
    if email and EMAIL_RE.match(email):
        d["email"] = email
    elif email:
        d["_bad_email"] = True
    if d.get("linkedin_url"):
        slug = linkedin_slug(d["linkedin_url"])
        if slug:
            d["linkedin_url"] = f"https://www.linkedin.com/in/{slug}"
        else:
            del d["linkedin_url"]
    if d.get("email_status"):
        d["email_status"] = _STATUS.get(_words(d["email_status"]), "Unknown")
    if not d.get("name") and (d.get("first_name") or d.get("last_name")):
        d["name"] = " ".join(x for x in (d.get("first_name"), d.get("last_name")) if x)
    if d.get("company_domain"):
        d["company_domain"] = re.sub(r"^(https?://)?(www\.)?", "", d["company_domain"].lower()).split("/")[0]
    return d


class _Index:
    """Finds a stored (or earlier in the file) record for a row: ID, email, LinkedIn, name + company."""

    def __init__(self):
        self.by: Dict[Tuple[str, str], int] = {}
        self.slug: List[str] = []
        self.items: List[Dict[str, Any]] = []

    def add(self, d: Dict[str, Any]) -> int:
        n = len(self.items)
        self.items.append(d)
        self.slug.append(linkedin_slug(d.get("linkedin_url")))
        for i in [str(d["_id"])] + list(d.get("merged_ids") or []) if d.get("_id") else []:
            self.by.setdefault(("id", i), n)
        self.learn(n, d)
        return n

    def learn(self, n: int, d: Dict[str, Any]) -> None:
        for how, keys in person_keys(d).items():
            for k in keys:
                self.by.setdefault((how, k), n)

    def find(self, d: Dict[str, Any]) -> Tuple[Optional[int], str]:
        if d.get("lead_id") and ("id", d["lead_id"]) in self.by:
            return self.by[("id", d["lead_id"])], "record ID"
        keys = person_keys(d)
        for how, said in (("email", "email"), ("linkedin", "LinkedIn"), ("name", "name and company")):
            for k in keys[how]:
                n = self.by.get((how, k))
                if n is None:
                    continue
                if how == "name":  # two profiles: two people who share a name
                    mine = linkedin_slug(d.get("linkedin_url"))
                    if mine and self.slug[n] and mine != self.slug[n]:
                        continue
                return n, said
        return None, ""


def _combine(old: Dict[str, Any], new: Dict[str, Any], replace: bool) -> Dict[str, Any]:
    """The changes `new` makes to `old`. The file's ICP always counts: that is
    the owner choosing a bucket. Everything else fills blanks, or replaces."""
    out = {}
    for k, v in new.items():
        if k.startswith("_") or k == "lead_id" or v in (None, ""):
            continue
        have = old.get(k)
        if k == "business" or replace or have in (None, "", [], {}) or \
                (k == "email_status" and str(have).lower() in ("unknown", "pending_pattern")):
            if have != v:
                out[k] = v
    new_email = new.get("email")
    if new_email and "email" not in out and cb.norm_email(old.get("email")) != new_email:
        out.pop("email_status", None)  # the file's status is about the other address
    elif "email" in out and old.get("email") and not new.get("email_status"):
        out["email_status"] = "Unknown"  # a replaced address starts unverified
    return out


def plan(client, headers, rows, mapping: Dict[str, str], icp_map: Optional[Dict[str, str]] = None,
         default_icp: Optional[str] = None, replace: bool = False) -> Dict[str, Any]:
    """Decide every row. Returns new / updates / counts; writes nothing."""
    from leads.system_addresses import rejection_reason
    at = {f: headers.index(h) for f, h in mapping.items() if f in COLUMNS and h in headers}
    if not ({"email", "linkedin_url", "lead_id"} & set(at)):
        raise UploadError("Match a column to Email or LinkedIn profile, so each person can be recognised.")
    stored, infile = _Index(), _Index()
    fields = {**cb.FIELDS, **{f: 1 for f in COLUMNS if f not in ("icp", "lead_id")}, "merged_ids": 1, "merged_linkedin": 1}
    for d in client["email_automation"]["leads_enriched"].find({}, fields):
        stored.add(d)
    email_owner = {k[1]: n for k, n in stored.by.items() if k[0] == "email"}

    counts, skipped, icp_seen, matched_on = Counter(), Counter(), Counter(), Counter()
    updates: Dict[int, Dict[str, Any]] = {}
    sample = []
    for row in rows:
        d = clean_row(row, at, icp_map or {}, default_icp)
        raw = d.get("_icp_raw")
        icp_seen[raw] += 1
        if d.get("_bad_email"):
            counts["bad_email"] += 1
        if d.get("email") and rejection_reason(d["email"]) in ("role_address", "system_address"):
            d.pop("email")
            counts["shared_mailbox"] += 1
            if not d.get("linkedin_url") and not d.get("lead_id"):
                skipped["Shared mailbox such as info@, no person"] += 1
                continue
        if not (d.get("email") or d.get("linkedin_url") or d.get("lead_id")):
            skipped["No usable email and no LinkedIn profile"] += 1
            continue
        n, how = stored.find(d)
        if n is not None:
            old = {**stored.items[n], **updates.get(n, {})}
            ch = _combine(old, d, replace)
            if "email" in ch and email_owner.get(ch["email"], n) != n:
                ch.pop("email"), ch.pop("email_status", None)  # belongs to another record
            elif "email" in ch:
                email_owner[ch["email"]] = n
            if "linkedin_url" in ch and stored.by.get(("linkedin", linkedin_slug(ch["linkedin_url"])), n) != n:
                ch.pop("linkedin_url")
            if n in updates:
                counts["repeated_in_file"] += 1
            else:
                counts["already_stored"] += 1
                matched_on[how] += 1
            updates.setdefault(n, {}).update(ch)
            continue
        m, _ = infile.find(d)
        if m is not None:
            counts["repeated_in_file"] += 1
            infile.items[m].update(_combine(infile.items[m], d, False))
            infile.learn(m, infile.items[m])
            continue
        if d.get("lead_id") and not (d.get("email") or d.get("linkedin_url")):
            skipped["Record ID not found"] += 1
            continue
        infile.add(d)
        counts["new"] += 1

    changed = [(stored.items[n], ch) for n, ch in updates.items() if ch]
    counts["updated"] = len(changed)
    camps = {c["campaign_id"]: c.get("business") for c in
             client["torpedo"]["outreach_campaigns_v2"].find({}, {"campaign_id": 1, "business": 1})}
    dead, mailed = cb.do_not_mail(client), cb.mailed_by_business(client["torpedo"], camps)
    going = Counter()
    for kind, d in [("New", x) for x in infile.items] + [("Update" if ch else "No change", {**stored.items[n], **ch})
                                                         for n, ch in updates.items()]:
        bucket, why = cb.route(d, dead, *cb.history(d, mailed))
        going[bucket] += 1
        if len(sample) < 50:
            sample.append({"kind": kind, "name": d.get("name") or "", "email": d.get("email") or "",
                           "company": d.get("company_name") or "", "icp": d.get("business") or "",
                           "bucket": bucket, "reason": why})
    return {
        "new": infile.items, "updates": [(d["_id"], ch) for d, ch in changed],
        "ids": [stored.items[n]["_id"] for n in updates],
        "summary": {"rows": len(rows), **{k: counts[k] for k in (
            "new", "already_stored", "updated", "repeated_in_file", "bad_email", "shared_mailbox")},
            "skipped": sum(skipped.values()), "skipped_why": dict(skipped), "matched_on": dict(matched_on),
            "buckets": dict(going)},
        "icp_values": [{"value": v, "n": n, "icp": (icp_map or {}).get(v) or cb.parse_icp(v)}
                       for v, n in icp_seen.most_common(60) if v],
        "icp_blank": icp_seen[""], "sample": sample}


def run(client, p: Dict[str, Any], filename: str, by: str = "", progress=None) -> Dict[str, Any]:
    """Write what plan() decided, then put the records in their buckets."""
    from pymongo import UpdateOne
    from pymongo.errors import BulkWriteError
    from leads.canonical_ingestion import ingest_leads_bulk
    now = datetime.utcnow()
    col = client["email_automation"]["leads_enriched"]
    tag = f"{filename} ({now:%Y-%m-%d})"
    total, done, failed = max(len(p["new"]) + len(p["updates"]), 1), 0, 0
    ids = list(p["ids"])

    def marks(ch):
        out = {**ch, "updated_at": now}
        if "business" in ch:
            out.update(business_how="upload", business_by=by, business_at=now)
        return out

    def step(n):
        nonlocal done
        done += n
        if progress:
            progress(round(done / total * 90))

    for i in range(0, len(p["updates"]), 500):
        part = p["updates"][i:i + 500]
        try:
            col.bulk_write([UpdateOne({"_id": _id}, {"$set": marks(ch), "$addToSet": {"upload_lists": tag}})
                            for _id, ch in part], ordered=False)
        except BulkWriteError as e:
            failed += len((e.details or {}).get("writeErrors", []))
        step(len(part))

    added = 0
    for i in range(0, len(p["new"]), 200):
        part = p["new"][i:i + 200]
        ingest_leads_bulk([{k: v for k, v in d.items() if not k.startswith("_")} for d in part],
                          "csv", f"campaign_upload:{filename}")
        by_email = {d["email"]: d for d in part if d.get("email")}
        by_li = {d["linkedin_url"]: d for d in part if d.get("linkedin_url")}
        ops = []
        for s in col.find({"$or": [{"email": {"$in": list(by_email)}}, {"linkedin_url": {"$in": list(by_li)}}]},
                          {"email": 1, "linkedin_url": 1}):
            d = by_email.get(cb.norm_email(s.get("email"))) or by_li.get(s.get("linkedin_url"))
            if not d:
                continue
            ch = {k: v for k, v in d.items() if not k.startswith("_") and k not in ("lead_id", "email", "linkedin_url")}
            ops.append(UpdateOne({"_id": s["_id"]}, {"$set": marks(ch), "$addToSet": {"upload_lists": tag}}))
            ids.append(s["_id"])
        if ops:
            col.bulk_write(ops, ordered=False)
        added += len(ops)
        step(len(part))
    result = cb.sync(client, ids=ids)
    return {"added": added, "updated": len(p["updates"]) - failed, "not_saved": len(p["new"]) - added + failed,
            "buckets": result.get("buckets", {}), "list": tag}
