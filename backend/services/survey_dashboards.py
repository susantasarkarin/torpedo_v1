"""
Survey dashboards (2026-12-13): survey responses copied from a Google Sheet (or an
uploaded export) into Mongo, shown as completes by quota: Total + cities down the
side, gender and age across the top.

Collections (email_automation):
  survey_dashboards       one doc per survey: name, source, column mapping, client access, last sync
  survey_dashboard_rows   one doc per sheet row: {dashboard_id, n: sheet row number, v: cell values, q: quota fields}
                          n = 1 is the header row.

Cells are stored as a list, not keyed by header: survey exports repeat headers and
put dots in them. The sheet is the source of truth; each sync rewrites only the rows
that changed and removes rows that are gone.
"""
import csv
import hashlib
import hmac
import io
import json
import logging
import re
import secrets
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple
from urllib.parse import quote

from bson import ObjectId

logger = logging.getLogger(__name__)

DB = "email_automation"
DASHBOARDS = "survey_dashboards"
ROWS = "survey_dashboard_rows"

SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
CHUNK = 300  # rows per request; a wide survey has ~2,000 columns

# A column is found by how its header starts, so its position can change between waves.
DEFAULT_COLUMNS = {"city": "QS1.", "age": "QS3.", "gender": "QS5.", "status": "Response Status"}
DEFAULT_AGE_BANDS = "18-24, 25-34, 35-44, 45+"
DEFAULT_COMPLETED = "Complete"
NO_ANSWER = "Other / blank"


class DashboardError(ValueError):
    """A problem the user can fix; the message is shown to them."""


def _gd(gd: Optional[Callable]) -> Callable:
    if gd is None:
        from database import get_database as gd
    return gd


def dashboards(gd=None):
    return _gd(gd)(DB)[DASHBOARDS]


def rows(gd=None):
    return _gd(gd)(DB)[ROWS]


def get(dashboard_id: str, gd=None) -> Optional[Dict[str, Any]]:
    return dashboards(gd).find_one({"_id": ObjectId(dashboard_id)}) if ObjectId.is_valid(dashboard_id) else None


# --- settings -----------------------------------------------------------------

def parse_sheet_link(link: str) -> str:
    link = (link or "").strip()
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})", link) or re.fullmatch(r"([A-Za-z0-9_-]{20,})", link)
    if not m:
        raise DashboardError("That is not a Google Sheet link")
    return m.group(1)


def parse_age_bands(text: str) -> List[Dict[str, Any]]:
    bands: List[Dict[str, Any]] = []
    for part in (p.strip() for p in (text or "").split(",")):
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,3})\s*(?:[-–]\s*(\d{1,3})|\+)", part)
        if not m:
            raise DashboardError(f'Age group "{part}" is not understood. Use this form: {DEFAULT_AGE_BANDS}')
        lo, hi = int(m.group(1)), int(m.group(2)) if m.group(2) else 150
        if hi < lo or (bands and lo <= bands[-1]["to"]):
            raise DashboardError("Age groups must go up in order and must not overlap")
        bands.append({"label": f"{lo}-{hi}" if m.group(2) else f"{lo}+", "from": lo, "to": hi})
    if not bands:
        raise DashboardError("Enter at least one age group")
    return bands


def clean_settings(body: Dict[str, Any], current: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Validated fields to store; anything not sent keeps its current (or default) value."""
    cur = current or {}
    out: Dict[str, Any] = {"name": str(body.get("name", cur.get("name") or "")).strip()[:120]}
    if not out["name"]:
        raise DashboardError("Enter a name")
    if "sheetLink" in body:
        out["sheet_id"] = parse_sheet_link(body["sheetLink"]) if (body["sheetLink"] or "").strip() else None
    else:
        out["sheet_id"] = cur.get("sheet_id")
    out["tab"] = str(body.get("tab", cur.get("tab") or "")).strip()
    out["auto_sync"] = bool(body.get("autoSync", cur.get("auto_sync", True)))
    sent, columns = body.get("columns") or {}, {}
    for key, default in DEFAULT_COLUMNS.items():
        columns[key] = str(sent.get(key) or (cur.get("columns") or {}).get(key) or default).strip()
    out["columns"] = columns
    out["completed"] = str(body.get("completed") or cur.get("completed") or DEFAULT_COMPLETED).strip()
    out["age_bands"] = parse_age_bands(body["ageBands"]) if body.get("ageBands") else (
        cur.get("age_bands") or parse_age_bands(DEFAULT_AGE_BANDS))
    return out


# --- reading the source -------------------------------------------------------

def google_account(gd=None) -> Dict[str, Any]:
    """The service account entered under Marketing > Integrations, else the one Torpedo uses for Gmail."""
    from marketing import credentials
    try:
        raw = credentials.secrets("google_service_account", _gd(gd)).get("service_account_json")
        if raw:
            return json.loads(raw)
    except Exception as e:
        logger.warning("[survey-dashboards] integrations service account not usable: %s", type(e).__name__)
    doc = _gd(gd)("torpedo_gmail")["gmail_config"].find_one({"_id": "service_account"}) or {}
    if doc.get("credentials"):
        return doc["credentials"]
    raise DashboardError("No Google service account is set up (Marketing > Integrations)")


def google_session(gd=None):
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account
    info = google_account(gd)
    return AuthorizedSession(service_account.Credentials.from_service_account_info(info, scopes=SCOPES)), info["client_email"]


def _call(http, url: str, account: str) -> Dict[str, Any]:
    r = http.get(url, timeout=120)
    if r.status_code < 400:
        return r.json()
    try:
        message = r.json().get("error", {}).get("message", "")
    except Exception:
        message = ""
    if r.status_code == 403 and ("has not been used" in message or "disabled" in message):
        raise DashboardError("The Google Sheets API is switched off for Torpedo's Google project. " + message[:300])
    if r.status_code in (403, 404):
        raise DashboardError(f"Torpedo cannot open this sheet. Share it with {account} as Viewer.")
    raise DashboardError(f"Google Sheets answered {r.status_code}: {message[:200]}")


def sheet_rows(http, account: str, sheet_id: str, tab: str) -> Iterator[Tuple[int, List[str]]]:
    """(row number, cell values as shown in the sheet) for every row of the tab."""
    meta = _call(http, f"{SHEETS_API}/{sheet_id}?fields=sheets.properties(title,gridProperties(rowCount))", account)
    tabs = {s["properties"]["title"]: s["properties"].get("gridProperties", {}).get("rowCount", 0)
            for s in meta.get("sheets", [])}
    if not tabs:
        raise DashboardError("The sheet has no tabs")
    name = tab or next(iter(tabs))
    if name not in tabs:
        raise DashboardError(f'The sheet has no tab named "{name}". Tabs: {", ".join(tabs)}')
    quoted = "'" + name.replace("'", "''") + "'"
    for start in range(1, tabs[name] + 1, CHUNK):
        rng = quote(f"{quoted}!{start}:{min(start + CHUNK - 1, tabs[name])}", safe="")
        values = _call(http, f"{SHEETS_API}/{sheet_id}/values/{rng}?majorDimension=ROWS", account).get("values") or []
        for i, row in enumerate(values):
            yield start + i, [str(c) for c in row]


def file_rows(filename: str, content: bytes) -> Iterator[Tuple[int, List[str]]]:
    if filename.lower().endswith(".xlsx"):
        from openpyxl import load_workbook
        try:
            sheet = load_workbook(io.BytesIO(content), read_only=True, data_only=True).worksheets[0]
        except Exception:
            raise DashboardError("This Excel file could not be opened")
        for n, row in enumerate(sheet.iter_rows(values_only=True), 1):
            yield n, ["" if c is None else str(int(c)) if isinstance(c, float) and c.is_integer() else str(c) for c in row]
    elif filename.lower().endswith(".csv"):
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("cp1252", errors="replace")
        yield from enumerate(csv.reader(io.StringIO(text, newline="")), 1)
    else:
        raise DashboardError("Upload a .csv or .xlsx file")


# --- storing ------------------------------------------------------------------

def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def column_positions(header: List[str], columns: Dict[str, str]) -> Dict[str, int]:
    clean, out = [_norm(h).lower() for h in header], {}
    for key, prefix in columns.items():
        found = next((i for i, h in enumerate(clean) if h.startswith(_norm(prefix).lower())), None)
        if found is None:
            raise DashboardError(f'No column starts with "{prefix}" (used for {key})')
        out[key] = found
    return out


def store(dash: Dict[str, Any], source: Iterable[Tuple[int, List[str]]], gd=None) -> Dict[str, int]:
    """Make the stored rows match `source`. Only changed rows are written."""
    col, did = rows(gd), str(dash["_id"])
    existing = {d["n"]: d.get("h") for d in col.find({"dashboard_id": did}, {"n": 1, "h": 1})}
    position: Dict[str, int] = {}
    seen, written = set(), 0
    for n, values in source:
        values = list(values)
        while values and not values[-1].strip():
            values.pop()
        if not values:
            continue
        if n == 1:
            position = column_positions(values, dash["columns"])
        elif not position:
            raise DashboardError("The first row must hold the question headers")
        seen.add(n)
        quota = {k: _norm(values[i]) if i < len(values) else "" for k, i in position.items()} if n > 1 else {}
        digest = hashlib.sha1(json.dumps([values, quota]).encode()).hexdigest()
        if existing.get(n) != digest:
            col.update_one({"_id": f"{did}:{n}"}, {"$set": {"dashboard_id": did, "n": n, "v": values, "q": quota,
                                                            "h": digest}}, upsert=True)
            written += 1
    if 1 not in seen:
        raise DashboardError("The sheet is empty" + (", so the copy already in Torpedo was kept" if existing else ""))
    if len(seen) == 1 and len(existing) > 1:
        raise DashboardError("The sheet now has no responses, so the copy already in Torpedo was kept")
    gone = [n for n in existing if n not in seen]
    if gone:
        col.delete_many({"dashboard_id": did, "n": {"$in": gone}})
    return {"responses": len(seen) - 1, "written": written, "removed": len(gone)}


def load(dash: Dict[str, Any], source: Callable[[], Iterable[Tuple[int, List[str]]]], gd=None) -> Dict[str, int]:
    """store() and record the outcome on the dashboard."""
    try:
        result = store(dash, source(), gd)
    except Exception as e:
        message = str(e) if isinstance(e, DashboardError) else "The responses could not be read. Please try again."
        if not isinstance(e, DashboardError):
            logger.exception("[survey-dashboards] load failed for %s", dash["_id"])
        dashboards(gd).update_one({"_id": dash["_id"]}, {"$set": {"last_error": message}})
        raise DashboardError(message) from e
    dashboards(gd).update_one({"_id": dash["_id"]}, {"$set": {
        "last_sync_at": datetime.utcnow(), "last_error": None, "responses": result["responses"]}})
    return result


def sync(dash: Dict[str, Any], gd=None) -> Dict[str, int]:
    if not dash.get("sheet_id"):
        raise DashboardError("This dashboard has no Google Sheet linked")

    def source():
        session, account = google_session(gd)
        return sheet_rows(session, account, dash["sheet_id"], dash.get("tab") or "")
    return load(dash, source, gd)


def ensure_indexes(gd=None) -> None:
    rows(gd).create_index([("dashboard_id", 1), ("n", 1)])


def sync_all(gd=None) -> Dict[str, int]:
    """Scheduler entry point: one failing sheet never stops the others."""
    report = {"synced": 0, "failed": 0}
    for dash in list(dashboards(gd).find({"auto_sync": True, "sheet_id": {"$ne": None}})):
        try:
            sync(dash, gd)
            report["synced"] += 1
        except DashboardError as e:
            report["failed"] += 1
            logger.warning("[survey-dashboards] %s: %s", dash.get("name"), e)
    return report


def delete(dash: Dict[str, Any], gd=None) -> None:
    rows(gd).delete_many({"dashboard_id": str(dash["_id"])})
    dashboards(gd).delete_one({"_id": dash["_id"]})


# --- reading ------------------------------------------------------------------

def is_completed(status: str, dash: Dict[str, Any]) -> bool:
    return (status or "").lower().startswith(dash["completed"].lower())


def _band(age: str, bands: List[Dict[str, Any]]) -> str:
    if not re.fullmatch(r"\d{1,3}(\.\d+)?", age or ""):
        return NO_ANSWER
    years = int(float(age))
    return next((b["label"] for b in bands if b["from"] <= years <= b["to"]), NO_ANSWER)


def summary(dash: Dict[str, Any], gd=None) -> Dict[str, Any]:
    def line(label):
        return {"label": label, "total": 0, "gender": {}, "age": {}}

    def add(counts, key):
        counts[key] = counts.get(key, 0) + 1

    total, cities, not_counted, responses = line("Total"), {}, {}, 0
    for r in rows(gd).find({"dashboard_id": str(dash["_id"]), "n": {"$gt": 1}}, {"q": 1}):
        q = r["q"]
        responses += 1
        if not is_completed(q["status"], dash):
            add(not_counted, q["status"] or "No status")
            continue
        city = q["city"] or NO_ANSWER
        for row in (total, cities.setdefault(city.lower(), line(city))):
            row["total"] += 1
            add(row["gender"], q["gender"] or NO_ANSWER)
            add(row["age"], _band(q["age"], dash["age_bands"]))
    genders = ["Male", "Female"] + sorted((g for g in total["gender"] if g not in ("Male", "Female")),
                                          key=lambda g: (g == NO_ANSWER, g))
    ages = [b["label"] for b in dash["age_bands"]] + ([NO_ANSWER] if NO_ANSWER in total["age"] else [])
    return {"name": dash["name"], "responses": responses, "genders": genders, "ages": ages, "total": total,
            "cities": sorted(cities.values(), key=lambda c: (c["label"] == NO_ANSWER, -c["total"], c["label"].lower())),
            "notCounted": not_counted, "updatedAt": iso(dash.get("last_sync_at"))}


def iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def csv_lines(dash: Dict[str, Any], completed_only: bool, gd=None) -> Iterator[str]:
    """The full data, every column, as CSV text. Starts with a BOM so Excel reads it as UTF-8."""
    width = 0
    yield "﻿"
    for r in rows(gd).find({"dashboard_id": str(dash["_id"])}).sort("n", 1):
        if r["n"] == 1:
            width = len(r["v"])
        elif completed_only and not is_completed(r["q"]["status"], dash):
            continue
        buf = io.StringIO()
        csv.writer(buf).writerow(r["v"] + [""] * (width - len(r["v"])))
        yield buf.getvalue()


# --- client access ------------------------------------------------------------
# The client page shows the counts only: never responses, statuses or downloads.

def _digest(passcode: str) -> str:
    # The passcode is random (about 70 bits), not chosen by a person, so a plain hash is enough.
    return hashlib.sha256(passcode.encode()).hexdigest()


def open_client_access(dash: Dict[str, Any], gd=None) -> Dict[str, str]:
    """New link + passcode; any earlier pair stops working. The passcode is only ever returned here."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    passcode = "-".join("".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(3))
    slug = secrets.token_urlsafe(9)
    dashboards(gd).update_one({"_id": dash["_id"]}, {"$set": {"client": {
        "slug": slug, "passcode_hash": _digest(passcode), "created_at": datetime.utcnow()}}})
    return {"slug": slug, "passcode": passcode}


def close_client_access(dash: Dict[str, Any], gd=None) -> None:
    dashboards(gd).update_one({"_id": dash["_id"]}, {"$unset": {"client": ""}})


def client_summary(slug: str, passcode: str, gd=None) -> Optional[Dict[str, Any]]:
    dash = dashboards(gd).find_one({"client.slug": slug}) if slug else None
    stored = ((dash or {}).get("client") or {}).get("passcode_hash") or ""
    if not hmac.compare_digest(stored, _digest(passcode)):
        return None
    full = summary(dash, gd)
    return {k: full[k] for k in ("name", "genders", "ages", "total", "cities", "updatedAt")}
