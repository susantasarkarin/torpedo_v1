"""
Lead Import: people from a CSV / Excel file, and the one way both the file and
the Skrapp pull put a person into leads_enriched (owner, 2026-12-13).

read_table / match_columns / clean_row   the file's rows as person dicts
decide    what each person does: new, already stored (fill blanks), repeated,
          or can't be used. Writes nothing.
write     does what decide() said. New people go through
          canonical_ingestion.ingest_leads_bulk; stored people only get blanks
          filled. Nothing here sends mail or touches outreach collections.

Rules: an existing person is never duplicated and never overwritten (blanks are
filled; "replace" on a file import is the one exception). Matching looks at
EVERY record, hidden ones too (leads_enriched has a unique index on email), and
at the addresses and profiles of records merged away (merged_emails,
merged_linkedin). Business unit (leads_enriched.business, a label from
leads/icp_check.py) is never guessed: it comes from the file, the Skrapp list
or a person.
"""
import csv
import difflib
import io
import logging
import re
from collections import Counter
from datetime import date, datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote

from leads.icp_check import LABEL, parse_icp

logger = logging.getLogger(__name__)

MAX_BYTES = 60 * 1024 * 1024
MAX_ROWS = 100_000
JOBS = "lead_import_jobs"
BUSINESS_KEYS = tuple(LABEL)  # sfw, cogentix, bimwave

# field -> (label, column names it is known by; first match wins, in this order)
COLUMNS: Dict[str, Tuple[str, List[str]]] = {
    "email": ("Email", ["email", "email address", "work email", "business email", "e-mail", "email id", "mail",
                        "primary email", "email 1", "corporate email", "contact email"]),
    # "business unit" is listed before "icp": on a Sales > Leads download the ICP column is the basket, not the unit
    "business": ("Business unit", ["business unit", "businessunit", "business", "bu", "unit", "icp segment", "icp", "division",
                                    "brand", "target business"]),
    "first_name": ("First name", ["first name", "firstname", "given name", "first", "forename"]),
    "last_name": ("Last name", ["last name", "lastname", "surname", "family name", "last"]),
    "name": ("Full name", ["full name", "name", "contact name", "person", "contact", "lead name", "lead"]),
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
    "company_founded": ("Company founded", ["company founded", "founded", "year founded", "founded year"]),
    "company_headquarters": ("Headquarters", ["company hq", "company headquarters", "headquarters", "hq",
                                              "company location"]),
    "company_linkedin_url": ("Company LinkedIn", ["company linkedin url", "company linkedin"]),
    "seniority_level": ("Seniority", ["seniority level", "seniority", "level"]),
    "department": ("Department", ["department", "function", "team"]),
    "notes": ("Notes", ["notes", "note", "comments", "remarks"]),
}
LABELS = {f: v[0] for f, v in COLUMNS.items()}
EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[a-z]{2,}$", re.I)
_EMPTY = {"", "-", "--", "n/a", "na", "null", "none", "nan", "#n/a"}
_STATUS = {"valid": "Valid", "verified": "Valid", "deliverable": "Valid", "ok": "Valid", "safe": "Valid",
           "delivered": "Delivered", "invalid": "Invalid", "undeliverable": "Invalid", "bad": "Invalid",
           "bounced": "bounced", "bounce": "bounced", "catch all": "Catch-All", "accept all": "Catch-All",
           "risky": "Risky", "unknown": "Unknown", "predicted": "Predicted", "likely": "Likely", "guessed": "Predicted"}
WEBMAIL = {"gmail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com", "live.com", "icloud.com", "aol.com",
           "rediffmail.com", "protonmail.com", "zoho.com", "gmx.com", "yandex.com", "mail.com", "msn.com", "me.com",
           "ymail.com", "googlemail.com"}
# what the matching index needs of a stored record, and what a change may fill
_KEY_FIELDS = ("email", "linkedin_url", "name", "first_name", "last_name", "company_name", "company_domain",
               "merged_emails", "merged_linkedin")
_FILL_FIELDS = tuple(f for f in COLUMNS if f != "name") + ("name", "email", "linkedin_url", "email_status", "business",
                                                           "email_source")


class UploadError(ValueError):
    """Something about the file a person can fix; the message is shown as is."""


# --- reading a file -----------------------------------------------------------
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
    if s[:2] in ("'=", "'@", "'+", "'-"):  # a download marks these so Excel shows them as text
        s = s[1:]
    return "" if s.lower() in _EMPTY else s


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", "replace")


def _read_csv(data: bytes) -> List[List[str]]:
    text = _decode(data)
    head = text[:20000].split("\n", 1)[0]
    delimiter = max(",;\t|", key=head.count)
    csv.field_size_limit(10_000_000)
    return [[_cell(c) for c in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def _read_xlsx(data: bytes) -> List[List[str]]:
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise UploadError("This Excel file can't be opened. Save it again as .xlsx or .csv and retry.")
    sheets = [[[_cell(c) for c in row] for row in ws.iter_rows(values_only=True)] for ws in wb.worksheets
              if hasattr(ws, "iter_rows")]
    return max(sheets, key=len) if sheets else []  # the sheet with the data


def _read_xls(data: bytes) -> List[List[str]]:
    try:
        import xlrd
    except ImportError:
        raise UploadError("Old .xls files can't be read here. Save the file as .xlsx or .csv and retry.")
    try:
        book = xlrd.open_workbook(file_contents=data)
    except Exception:
        if b"\0" not in data[:2000] and (b"<" in data[:200] or b"," in data[:2000] or b"\t" in data[:2000]):
            return _read_csv(data)  # a text export saved with an .xls name
        raise UploadError("This Excel file can't be opened. Save it again as .xlsx or .csv and retry.")
    sheets = []
    for sh in book.sheets():
        rows = []
        for i in range(sh.nrows):
            row = []
            for c in sh.row(i):
                v = c.value
                if getattr(c, "ctype", 0) == 3 and v not in ("", None):  # a date
                    try:
                        v = xlrd.xldate_as_datetime(v, book.datemode)
                    except Exception:
                        pass
                row.append(_cell(v))
            rows.append(row)
        sheets.append(rows)
    return max(sheets, key=len) if sheets else []


def read_table(data: bytes, filename: str) -> Tuple[List[str], List[List[str]]]:
    """-> (headers, rows). The first row with two or more filled cells is the header."""
    if len(data) > MAX_BYTES:
        raise UploadError("The file is larger than 60 MB. Split it and upload the parts.")
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        table = _read_xlsx(data)
    elif name.endswith(".xls"):
        table = _read_xls(data)
    elif name.endswith((".csv", ".tsv", ".txt")):
        table = _read_csv(data)
    else:
        raise UploadError("Choose a .csv, .xls or .xlsx file.")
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


# --- keys that say two records are one person ---------------------------------
def norm_email(v: Any) -> str:
    return str(v or "").strip().lower()


def _sales_id(url: Any) -> str:
    """The person's id in a Sales Navigator link (what follows the first comma is the search it came from)."""
    m = re.search(r"linkedin\.com/+sales/+(?:people|lead)/+([\w-]+)", unquote(str(url or "")), re.I)
    return m.group(1) if m else ""


def _public(slug: str) -> str:
    return "" if slug.startswith("sales:") else slug


def linkedin_slug(url: Any) -> str:
    """The profile's own name in the link, or "sales:<id>" for a Sales Navigator link.
    A /pub/dir/ link is a list of namesakes, not a person."""
    sid = _sales_id(url)
    if sid:
        return f"sales:{sid.lower()}"
    u = unquote(str(url or "")).lower()
    m = re.search(r"linkedin\.com/+in/+([^/?#\s]+)", u) or re.search(r"linkedin\.com/+pub/+(?!dir\b)([^?#\s]+)", u)
    return m.group(1).strip("/") if m else ""


def _name_words(d: Dict[str, Any]) -> List[str]:
    name = str(d.get("name") or "").strip() or f"{d.get('first_name') or ''} {d.get('last_name') or ''}"
    return [w for w in re.split(r"[\W_]+", name.lower()) if w]


def _full_name(d: Dict[str, Any]) -> str:
    """Letters of the name, or "" when it cannot tell one person from another:
    a single word, or the company written where the name should be."""
    words = _name_words(d)
    company = [w for w in re.split(r"[\W_]+", str(d.get("company_name") or "").lower()) if w]
    if len(words) < 2:
        return ""
    if company and (set(company) <= set(words) or set(words) <= set(company)
                    or (words[0] == company[0] and len(words[0]) > 3)):
        return ""
    return "".join(words)


def person_keys(d: Dict[str, Any]) -> List[Tuple[str, str]]:
    """[(how, key)]: records that share one are the same person."""
    from leads.company_fit import normalise_name
    out: List[Tuple[str, str]] = []
    emails = [norm_email(d.get("email"))] + [norm_email(e) for e in d.get("merged_emails") or []]
    out += [("email", e) for e in emails if "@" in e]
    for url in [d.get("linkedin_url")] + list(d.get("merged_linkedin") or []):
        slug = linkedin_slug(url)
        if slug:
            out.append(("linkedin", slug))
    name = _full_name(d)
    if len(name) > 4:
        dom = re.sub(r"^(https?://)?(www\.)?", "", str(d.get("company_domain") or "").strip().lower()).split("/")[0]
        if not dom and emails and "@" in emails[0]:
            dom = emails[0].split("@", 1)[1]
        if dom and dom not in WEBMAIL:
            out.append(("name", f"{name}|{dom}"))
        company = normalise_name(d.get("company_name") or "")
        if len(company) > 2 and company != "unknown":
            out.append(("name", f"{name}|{company}"))
    return out


class Index:
    """Finds a stored (or earlier) record for a person: email, LinkedIn profile, then name + company."""

    def __init__(self):
        self.by: Dict[Tuple[str, str], int] = {}
        self.items: List[Dict[str, Any]] = []

    def add(self, d: Dict[str, Any]) -> int:
        n = len(self.items)
        self.items.append(d)
        self.learn(n, d)
        return n

    def learn(self, n: int, d: Dict[str, Any]) -> None:
        for key in person_keys(d):
            self.by.setdefault(key, n)

    def owner(self, how: str, key: str) -> Optional[int]:
        return self.by.get((how, key))

    def find(self, d: Dict[str, Any]) -> Tuple[Optional[int], str]:
        keys = person_keys(d)
        for how, said in (("email", "email"), ("linkedin", "LinkedIn"), ("name", "name and company")):
            for h, k in keys:
                if h != how:
                    continue
                n = self.by.get((h, k))
                if n is None:
                    continue
                if how == "name":  # two public profiles: two people who share a name. A Sales
                    # Navigator link can be the same person's, so it decides nothing here.
                    mine = _public(linkedin_slug(d.get("linkedin_url")))
                    theirs = _public(linkedin_slug(self.items[n].get("linkedin_url")))
                    if mine and theirs and mine != theirs:
                        continue
                return n, said
        return None, ""


def load_index(col) -> Index:
    """Every record in leads_enriched, hidden and merged ones too, as keys only."""
    idx = Index()
    for d in col.find({}, {f: 1 for f in _KEY_FIELDS}):
        idx.add(d)
    return idx


# --- one file row as a person -------------------------------------------------
def clean_row(row: List[str], at: Dict[str, int], business_map: Dict[str, str], default_business: Optional[str]) -> Dict[str, Any]:
    """One file row as person fields, plus _business_raw / _bad_email for the preview.
    Business unit: the file's own value (mapped by a person, else recognised), else
    the chosen default for rows with NO value. Anything else stays blank."""
    d: Dict[str, Any] = {f: row[i] for f, i in at.items() if row[i]}
    raw = d.pop("business", "")
    key = business_map.get(raw) or parse_icp(raw)
    if key not in BUSINESS_KEYS:
        key = default_business if (not raw and default_business in BUSINESS_KEYS) else None
    if key:
        d["business"] = LABEL[key]
        d["_unit_marked"] = True  # a person said so, in the file or on the page: it wins over the stored unit
    d["_business_raw"] = raw
    email = norm_email(d.pop("email", "")).removeprefix("mailto:").strip("<>;, ")
    if email and EMAIL_RE.match(email):
        d["email"] = email
    elif email:
        d["_bad_email"] = True
    return finish_person(d)


def finish_person(d: Dict[str, Any]) -> Dict[str, Any]:
    """Tidy the fields every source shares: LinkedIn link, status, name, domain."""
    if d.get("linkedin_url"):
        slug, sid = linkedin_slug(d["linkedin_url"]), _sales_id(d["linkedin_url"])
        if sid:  # the id is case-sensitive, so the link keeps it as written
            d["linkedin_url"] = f"https://www.linkedin.com/sales/people/{sid}"
        elif slug:
            d["linkedin_url"] = f"https://www.linkedin.com/in/{slug}"
        else:
            del d["linkedin_url"]
    if d.get("email_status"):
        d["email_status"] = _STATUS.get(_words(d["email_status"]), "Unknown")
    if not d.get("name") and (d.get("first_name") or d.get("last_name")):
        d["name"] = " ".join(x for x in (d.get("first_name"), d.get("last_name")) if x)
    if d.get("company_domain"):
        d["company_domain"] = re.sub(r"^(https?://)?(www\.)?", "", d["company_domain"].lower()).split("/")[0]
    elif d.get("company_website"):
        host = re.sub(r"^(https?://)?(www\.)?", "", d["company_website"].strip().lower()).split("/")[0]
        if "." in host and "@" not in host and " " not in host:
            d["company_domain"] = host
    return d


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

    for field, test in (("email", EMAIL_RE.match), ("linkedin_url", linkedin_slug)):
        if field in used and (share(used[field], test) > 0.5 or share(used[field], test) == 0 and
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


# --- what a person changes in a stored record ---------------------------------
def combine(old: Dict[str, Any], new: Dict[str, Any], replace: bool) -> Dict[str, Any]:
    """The changes `new` makes to `old`: blanks are filled, nothing else moves
    (a business unit a person marked for an upload does win). `replace` lets the new non-blank values win."""
    marked = new.get("_unit_marked") and not old.get("_unit_marked")
    out = {}
    for k, v in new.items():
        if k.startswith("_") or k == "email_source" or v in (None, ""):
            continue
        have = old.get(k)
        if k == "linkedin_url" and _sales_id(v) and _public(linkedin_slug(have)):
            continue  # a Sales Navigator link opens only with a paid seat: a public profile is kept
        if replace or have in (None, "", [], {}) or (k == "business" and marked) or \
                (k == "email_status" and str(have).lower() in ("unknown", "pending_pattern")):
            if have != v:
                out[k] = v
    new_email = norm_email(new.get("email"))
    if new_email and "email" not in out and norm_email(old.get("email")) != new_email:
        out.pop("email_status", None)  # the new status is about the other address
    elif "email" in out and old.get("email") and not new.get("email_status"):
        out["email_status"] = "Unknown"  # a replaced address starts unverified
    if "email" in out and new.get("email_source"):
        out["email_source"] = new["email_source"]
    return out


class Decision:
    def __init__(self):
        self.new: List[Dict[str, Any]] = []
        self.updates: List[Tuple[Any, Dict[str, Any], Dict[str, Any]]] = []  # (_id, changes, marks)
        self.ids: List[Any] = []  # every stored record a person matched
        self.counts: Counter = Counter()
        self.skipped: Counter = Counter()
        self.matched_on: Counter = Counter()
        self.kinds: List[Tuple[str, Dict[str, Any]]] = []  # (New | Update | No change, person) for the preview


def _fetch(col, ids: List[Any]) -> Dict[Any, Dict[str, Any]]:
    out: Dict[Any, Dict[str, Any]] = {}
    proj = {f: 1 for f in _FILL_FIELDS}
    for i in range(0, len(ids), 1000):
        for d in col.find({"_id": {"$in": ids[i:i + 1000]}}, proj):
            out[d["_id"]] = d
    return out


def _merge_marks(a: Dict[str, Any], b: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    for kind in ("set", "once", "add"):
        if b and b.get(kind):
            a.setdefault(kind, {}).update(b[kind])
    return a


def decide(col, people: Iterable[Dict[str, Any]], replace: bool = False, stored: Optional[Index] = None) -> Decision:
    """Decide every person. Writes nothing. `stored` can be passed to reuse (and
    keep current) one index across batches."""
    from leads.system_addresses import rejection_reason
    stored = stored if stored is not None else load_index(col)
    infile = Index()
    dec = Decision()
    hits: List[Tuple[int, Dict[str, Any]]] = []  # (stored n, person) in order
    for d in people:
        if d.get("_bad_email"):
            dec.counts["bad_email"] += 1
        if d.get("email"):
            why = rejection_reason(d["email"])
            if why in ("role_address", "system_address"):
                d.pop("email")
                dec.counts["shared_mailbox"] += 1
            elif why:
                d.pop("email")
                dec.counts["bad_email"] += 1
            if not d.get("email") and why and not d.get("linkedin_url"):
                dec.skipped["Shared mailbox such as info@, no person" if why != "malformed_address"
                            else "Not a usable email address and no LinkedIn profile"] += 1
                continue
        if not (d.get("email") or d.get("linkedin_url")):
            dec.skipped["No usable email and no LinkedIn profile"] += 1
            continue
        n, how = stored.find(d)
        if n is not None:
            hits.append((n, d))
            dec.matched_on[how] += 1
            continue
        m, _ = infile.find(d)
        if m is not None:
            dec.counts["repeated_in_file"] += 1
            hit = infile.items[m]
            hit.update(combine(hit, d, False))
            if d.get("_unit_marked"):
                hit["_unit_marked"] = True
            _merge_marks(hit.setdefault("_marks", {}), d.get("_marks"))
            infile.learn(m, hit)
            continue
        infile.add(d)
        dec.new.append(d)
        dec.counts["new"] += 1
    old = _fetch(col, sorted({stored.items[n]["_id"] for n, _ in hits}, key=str))
    working: Dict[int, Dict[str, Any]] = {}
    marks: Dict[int, Dict[str, Any]] = {}
    seen = set()
    for n, d in hits:
        rec = stored.items[n]
        base = {**old.get(rec["_id"], {}), **working.get(n, {})}
        ch = combine(base, d, replace)
        if "email" in ch:
            e = norm_email(ch["email"])
            owner = stored.owner("email", e)
            if (owner is not None and owner != n) or infile.owner("email", e) is not None:
                ch.pop("email"), ch.pop("email_status", None), ch.pop("email_source", None)  # belongs to another record
        if "linkedin_url" in ch:
            slug = linkedin_slug(ch["linkedin_url"])
            owner = stored.owner("linkedin", slug)
            if (owner is not None and owner != n) or infile.owner("linkedin", slug) is not None:
                ch.pop("linkedin_url")
        if n in seen:
            dec.counts["repeated_in_file"] += 1
        else:
            seen.add(n)
            dec.counts["already_stored"] += 1
        working.setdefault(n, {}).update(ch)
        _merge_marks(marks.setdefault(n, {}), d.get("_marks"))
        if ch.get("email"):
            stored.by.setdefault(("email", norm_email(ch["email"])), n)
        if ch.get("linkedin_url"):
            stored.by.setdefault(("linkedin", linkedin_slug(ch["linkedin_url"])), n)
    changed = 0
    for n in working:
        ch = {k: v for k, v in working[n].items()}
        if ch.get("business") and old.get(stored.items[n]["_id"], {}).get("business"):
            dec.counts["unit_changed"] += 1
        if ch:
            changed += 1
        dec.updates.append((stored.items[n]["_id"], ch, marks.get(n, {})))
        dec.ids.append(stored.items[n]["_id"])
    dec.counts["updated"] = changed
    dec.kinds = [("New", d) for d in dec.new] + [
        ("Update" if ch else "No change", {**stored.items[n], **old.get(stored.items[n]["_id"], {}), **ch})
        for (_, ch, _), n in zip(dec.updates, working)]
    return dec


# --- writing ------------------------------------------------------------------
def _business_marks(ch: Dict[str, Any], how: str, by: str, now: datetime) -> Dict[str, Any]:
    out = {**ch, "updated_at": now} if ch else {}
    if "business" in ch:
        out.update(business_how=how, business_by=by, business_at=now)
    return out


def _ops(_id, ch: Dict[str, Any], marks: Dict[str, Any], how: str, by: str, now: datetime):
    from pymongo import UpdateOne
    sets = {**_business_marks(ch, how, by, now), **(marks.get("set") or {})}
    upd: Dict[str, Any] = {}
    if sets:
        upd["$set"] = sets
    if marks.get("add"):
        upd["$addToSet"] = {k: v for k, v in marks["add"].items()}
    ops = [UpdateOne({"_id": _id}, upd)] if upd else []
    for k, v in (marks.get("once") or {}).items():  # only the first time
        ops.append(UpdateOne({"_id": _id, k: {"$exists": False}}, {"$set": {k: v}}))
    return ops


def _flush(col, ops) -> int:
    """Bulk write; -> how many operations the database refused (a duplicate key from a race)."""
    from pymongo.errors import BulkWriteError
    if not ops:
        return 0
    try:
        col.bulk_write(ops, ordered=False)
    except BulkWriteError as e:
        errs = (e.details or {}).get("writeErrors", [])
        logger.warning("[LeadImport] %d writes refused: %s", len(errs), [x.get("errmsg") for x in errs[:3]])
        return len(errs)
    return 0


def save_new(col, people: List[Dict[str, Any]], detail: str, how: str, by: str, now: datetime,
             marks: Optional[Dict[str, Any]] = None) -> Tuple[List[Dict[str, Any]], int]:
    """New people through ingest_leads_bulk, then the fields it does not carry
    (business unit, industry, status ...) filled in. -> (stored records, how many refused).
    ingest_leads_bulk skips some rows (a shared mailbox, an unknown company): those
    simply aren't in the result, and the caller counts them as not saved."""
    from leads.canonical_ingestion import ingest_leads_bulk
    if not people:
        return [], 0
    ingest_leads_bulk([{k: v for k, v in d.items() if not k.startswith("_")} for d in people], "csv", detail)
    by_email = {d["email"]: d for d in people if d.get("email")}
    by_li = {d["linkedin_url"]: d for d in people if d.get("linkedin_url")}
    q = [{"email": {"$in": list(by_email)}}] if by_email else []
    q += [{"linkedin_url": {"$in": list(by_li)}}] if by_li else []
    if not q:
        return [], 0
    found, ops, seen = [], [], set()
    for s in col.find({"$or": q}, {f: 1 for f in _FILL_FIELDS}):
        d = by_email.get(norm_email(s.get("email"))) or by_li.get(s.get("linkedin_url"))
        if d is None or s["_id"] in seen:
            continue
        seen.add(s["_id"])
        ch = combine(s, d, False)
        if d.get("email_source") and not s.get("email_source") and s.get("email") and norm_email(s["email"]) == d.get("email"):
            ch["email_source"] = d["email_source"]  # the ingestion does not carry where the address came from
        for field, name in (("email", "email"), ("linkedin_url", "linkedin_url")):
            if field in ch and col.find_one({name: ch[field], "_id": {"$ne": s["_id"]}}, {"_id": 1}):
                ch.pop(field)  # that address belongs to another record
                if field == "email":
                    ch.pop("email_status", None), ch.pop("email_source", None)
        m = _merge_marks(_merge_marks({}, marks), d.get("_marks"))
        ops += _ops(s["_id"], ch, m, how, by, now)
        found.append({**s, **ch})
    refused = _flush(col, ops)
    return found, refused


def write(client, dec: Decision, detail: str, how: str, by: str, now: datetime, marks: Optional[Dict[str, Any]] = None,
          progress: Optional[Callable[[int], None]] = None, stored: Optional[Index] = None,
          chunk: int = 200) -> Dict[str, int]:
    """Do what decide() said. -> {added, updated, not_saved}. Raises when the database
    fails, so the caller can leave its place-keeping untouched and repeat the same work."""
    col = client["email_automation"]["leads_enriched"]
    total, done = max(len(dec.new) + len(dec.updates), 1), 0

    def step(n):
        nonlocal done
        done += n
        if progress:
            progress(round(done / total * 90))

    failed = 0
    for i in range(0, len(dec.updates), 500):
        part = dec.updates[i:i + 500]
        ops = []
        for _id, ch, m in part:
            ops += _ops(_id, ch, _merge_marks(_merge_marks({}, marks), m), how, by, now)
        failed += _flush(col, ops)
        step(len(part))
    added = 0
    for i in range(0, len(dec.new), chunk):
        part = dec.new[i:i + chunk]
        found, _ = save_new(col, part, detail, how, by, now, marks)
        added += len(found)
        if stored is not None:
            for s in found:  # later batches see them
                stored.add({f: s.get(f) for f in _KEY_FIELDS if s.get(f)} | {"_id": s["_id"]})
        step(len(part))
    updated = sum(1 for _, ch, _ in dec.updates if ch)
    return {"added": added, "updated": max(updated - failed, 0),
            "not_saved": len(dec.new) - added + failed, "skipped": sum(dec.skipped.values())}


# --- the upload: plan, then run ----------------------------------------------
def plan(client, headers: List[str], rows: List[List[str]], mapping: Dict[str, str],
         business_map: Optional[Dict[str, str]] = None, default_business: Optional[str] = None,
         replace: bool = False) -> Dict[str, Any]:
    """Decide every row. Writes nothing."""
    at = {f: headers.index(h) for f, h in mapping.items() if f in COLUMNS and h in headers}
    if not ({"email", "linkedin_url"} & set(at)):
        raise UploadError("Match a column to Email or LinkedIn profile, so each person can be recognised.")
    seen_raw: Counter = Counter()
    people = []
    for row in rows:
        d = clean_row(row, at, business_map or {}, default_business)
        seen_raw[d.get("_business_raw", "")] += 1
        people.append(d)
    dec = decide(client["email_automation"]["leads_enriched"], people, replace)
    sample = [{"kind": kind, "name": d.get("name") or "", "email": d.get("email") or "", "title": d.get("title") or "",
               "company": d.get("company_name") or "", "business": d.get("business") or ""}
              for kind, d in dec.kinds[:50]]
    c = dec.counts
    return {
        "dec": dec,
        "summary": {"rows": len(rows), "new": c["new"], "already_stored": c["already_stored"], "updated": c["updated"],
                    "unit_changed": c["unit_changed"],
                    "repeated_in_file": c["repeated_in_file"], "bad_email": c["bad_email"],
                    "shared_mailbox": c["shared_mailbox"], "skipped": sum(dec.skipped.values()),
                    "skipped_why": dict(dec.skipped)},
        "business_values": [{"value": v, "n": n, "business": (business_map or {}).get(v) or
                             (parse_icp(v) if parse_icp(v) in BUSINESS_KEYS else None)}
                            for v, n in seen_raw.most_common(60) if v],
        "business_blank": seen_raw[""], "sample": sample}


def run(client, p: Dict[str, Any], filename: str, by: str = "", progress=None) -> Dict[str, Any]:
    """Write what plan() decided. A crash part-way is safe to repeat: stored people are matched, not added."""
    now = datetime.utcnow()
    tag = f"{filename} ({now:%Y-%m-%d})"
    return write(client, p["dec"], f"lead_import:{filename}", "upload", by, now,
                 marks={"add": {"upload_lists": tag}}, progress=progress)
