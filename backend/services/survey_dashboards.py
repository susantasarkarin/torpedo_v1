"""
Survey dashboards (2026-12-13): completes by quota. Total + cities down the side,
gender and age across the top.

Responses arrive two ways, matched on the survey tool's response ID:
  live   Zoho Survey's webhook sends the quota answers of each response as it comes in.
         Zoho maps webhook fields one by one, so it cannot carry a 2,000-column survey.
  file   an uploaded CSV/Excel export with every column: past responses and the full data.

Collections (email_automation):
  survey_dashboards       one doc per survey: name, column mapping, webhook key, client access
  survey_dashboard_rows   one doc per response: {dashboard_id, src: "file"|"live", n: sort order,
                          v: all cell values (file only), q: quota answers}; the file's header row is n = 1.

Cells are stored as a list, not keyed by header: survey exports repeat headers and
put dots in them.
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
from urllib.parse import parse_qsl

from bson import ObjectId

logger = logging.getLogger(__name__)

DB = "email_automation"
DASHBOARDS = "survey_dashboards"
ROWS = "survey_dashboard_rows"

QUOTA_FIELDS = ("city", "age", "gender", "status")
# A column is found by how its header starts, so its position can change between waves.
DEFAULT_COLUMNS = {"city": "QS1.", "age": "QS3.", "gender": "QS5.", "status": "Response Status",
                   "response_id": "Response ID"}
DEFAULT_AGE_BANDS = "18-24, 25-34, 35-44, 45+"
DEFAULT_COMPLETED = "Complete"
NO_ANSWER = "Other / blank"
LIVE_HEADER = ["Response ID", "City", "Age", "Gender", "Response Status"]  # download before any file is uploaded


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


def ensure_indexes(gd=None) -> None:
    rows(gd).create_index([("dashboard_id", 1), ("n", 1)])


def delete(dash: Dict[str, Any], gd=None) -> None:
    rows(gd).delete_many({"dashboard_id": str(dash["_id"])})
    dashboards(gd).delete_one({"_id": dash["_id"]})


# --- settings -----------------------------------------------------------------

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
    sent, columns = body.get("columns") or {}, {}
    for key, default in DEFAULT_COLUMNS.items():
        columns[key] = str(sent.get(key) or (cur.get("columns") or {}).get(key) or default).strip()
    out["columns"] = columns
    out["completed"] = str(body.get("completed") or cur.get("completed") or DEFAULT_COMPLETED).strip()
    out["count_no_status"] = bool(body.get("countNoStatus", cur.get("count_no_status", False)))
    out["age_bands"] = parse_age_bands(body["ageBands"]) if body.get("ageBands") else (
        cur.get("age_bands") or parse_age_bands(DEFAULT_AGE_BANDS))
    return out


# --- uploaded export ----------------------------------------------------------

def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def file_rows(filename: str, content: bytes) -> Iterator[Tuple[int, List[str]]]:
    """(row number, cell values) for every row of a CSV or the first sheet of an Excel file."""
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


def column_positions(header: List[str], columns: Dict[str, str]) -> Dict[str, int]:
    clean, out = [_norm(h).lower() for h in header], {}
    for key, prefix in columns.items():
        found = next((i for i, h in enumerate(clean) if h.startswith(_norm(prefix).lower())), None)
        if found is None:
            raise DashboardError(f'No column starts with "{prefix}" (used for {key.replace("_", " ")})')
        out[key] = found
    return out


def load_file(dash: Dict[str, Any], source: Iterable[Tuple[int, List[str]]], gd=None) -> Dict[str, int]:
    """Replace the previous file's rows with this one. Live responses that are not in it are kept."""
    col, did = rows(gd), str(dash["_id"])
    existing = {d["_id"]: d for d in col.find({"dashboard_id": did}, {"h": 1, "src": 1})}
    header: List[str] = []
    position: Dict[str, int] = {}
    seen, matched = set(), 0

    def save(_id, n, values, quota):
        digest = hashlib.sha1(json.dumps([n, values, quota]).encode()).hexdigest()
        if (existing.get(_id) or {}).get("h") != digest:
            col.update_one({"_id": _id}, {"$set": {"dashboard_id": did, "src": "file", "n": n, "v": values, "q": quota,
                                                   "h": digest}}, upsert=True)
        seen.add(_id)

    for n, values in source:
        values = list(values)
        while values and not values[-1].strip():
            values.pop()
        if not values:
            continue
        if not header:
            if n != 1:
                raise DashboardError("The first row must hold the question headers")
            header, position = values, column_positions(values, dash["columns"])
            continue

        def cell(key):
            return _norm(values[position[key]]) if position[key] < len(values) else ""

        _id = f"{did}:{cell('response_id') or f'row{n}'}"
        if _id in seen:
            _id += f":{n}"
        matched += (existing.get(_id) or {}).get("src") == "live"
        save(_id, n, values, {k: cell(k) for k in QUOTA_FIELDS})
    if not seen:
        raise DashboardError("This file has no responses, so nothing was changed")
    responses = len(seen)
    save(f"{did}:header", 1, header, {})
    gone = [i for i, d in existing.items() if d.get("src") == "file" and i not in seen]
    if gone:
        col.delete_many({"_id": {"$in": gone}})
    live_only = sum(1 for i, d in existing.items() if d.get("src") == "live" and i not in seen)
    dashboards(gd).update_one({"_id": dash["_id"]}, {"$set": {"last_file_at": datetime.utcnow()}})
    return {"responses": responses, "matchedLive": matched, "liveNotInFile": live_only}


# --- live responses (webhook) ---------------------------------------------------

def _digest(secret: str) -> str:
    # Both secrets below are random (70+ bits), not chosen by a person, so a plain hash is enough.
    return hashlib.sha256(secret.encode()).hexdigest()


def new_webhook_key(dash: Dict[str, Any], gd=None) -> str:
    """A new key; the earlier one stops working. The key is only ever returned here."""
    key = secrets.token_urlsafe(24)
    dashboards(gd).update_one({"_id": dash["_id"]}, {"$set": {"webhook": {
        "key_hash": _digest(key), "created_at": datetime.utcnow()}}})
    return key


def _text(value: Any) -> str:
    """Zoho sends a list for multiple-choice answers."""
    if isinstance(value, (list, tuple)):
        return ", ".join(t for t in map(_text, value) if t)
    if value is None or isinstance(value, dict):
        return ""
    return _norm(str(value))


def parse_payload(raw: bytes) -> Dict[str, Any]:
    """Zoho posts JSON, JSON behind a name (`Survey={...}`), or form fields, depending on the webhook's settings."""
    text = raw.decode("utf-8", errors="replace").strip()
    body: Any = None
    if text.startswith("{"):
        try:
            body = json.loads(text)
        except ValueError:
            body = None
    else:
        named = re.match(r"[^={&]*=\s*(\{.*\})\s*$", text, re.S)
        pairs = dict(parse_qsl(text, keep_blank_values=True))
        candidates = ([named.group(1)] if named else []) + (list(pairs.values()) if len(pairs) == 1 else [])
        for candidate in candidates:
            try:
                body = json.loads(candidate)
                break
            except ValueError:
                continue
        body = body if isinstance(body, dict) else pairs
    if isinstance(body, dict) and len(body) == 1 and isinstance(next(iter(body.values())), dict):
        body = next(iter(body.values()))
    if not isinstance(body, dict) or not body:
        raise DashboardError("The request body could not be read. Choose JSON in the webhook's Request Body.")
    return body


def receive(key: str, raw: bytes, gd=None) -> Optional[Dict[str, Any]]:
    """Store one response sent by the survey tool. None when the key is not known."""
    dash = dashboards(gd).find_one({"webhook.key_hash": _digest(key)}) if key else None
    if not dash:
        return None
    now = datetime.utcnow()
    try:
        sent = {re.sub(r"[^a-z]", "", str(k).lower()): v for k, v in parse_payload(raw).items()}
        response_id = _text(sent.get("responseid"))
        if not response_id:
            raise DashboardError("The webhook did not send responseId")
    except DashboardError as e:
        dashboards(gd).update_one({"_id": dash["_id"]}, {"$set": {"last_live_error": str(e), "last_live_error_at": now}})
        raise
    did = str(dash["_id"])
    rows(gd).update_one(
        {"_id": f"{did}:{response_id}"},
        {"$set": {"q": {k: _text(sent.get(k)) for k in QUOTA_FIELDS}, "h": None, "received_at": now},
         # a response already loaded from a file keeps its full data and its place
         "$setOnInsert": {"dashboard_id": did, "src": "live", "n": int(now.timestamp() * 1000), "v": [], "rid": response_id}},
        upsert=True)
    dashboards(gd).update_one({"_id": dash["_id"]}, {"$set": {
        "last_live_at": now, "last_live_error": None, "live_missing": [k for k in QUOTA_FIELDS if k not in sent]}})
    return {"received": True}


# --- reading ------------------------------------------------------------------

def is_completed(status: str, dash: Dict[str, Any]) -> bool:
    return status.lower().startswith(dash["completed"].lower()) if status else bool(dash.get("count_no_status"))


def _band(age: str, bands: List[Dict[str, Any]]) -> str:
    if not re.fullmatch(r"\d{1,3}(\.\d+)?", age or ""):
        return NO_ANSWER
    years = int(float(age))
    return next((b["label"] for b in bands if b["from"] <= years <= b["to"]), NO_ANSWER)


def iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def last_update(dash: Dict[str, Any]) -> Optional[datetime]:
    return max((d for d in (dash.get("last_live_at"), dash.get("last_file_at")) if d), default=None)


def summary(dash: Dict[str, Any], gd=None) -> Dict[str, Any]:
    def line(label):
        return {"label": label, "total": 0, "gender": {}, "age": {}}

    def add(counts, key):
        counts[key] = counts.get(key, 0) + 1

    total, cities, not_counted, responses, live_only = line("Total"), {}, {}, 0, 0
    for r in rows(gd).find({"dashboard_id": str(dash["_id"]), "n": {"$gt": 1}}, {"q": 1, "src": 1}):
        q = r["q"]
        responses += 1
        live_only += r["src"] == "live"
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
    return {"name": dash["name"], "responses": responses, "liveOnly": live_only, "genders": genders, "ages": ages,
            "total": total, "notCounted": not_counted, "updatedAt": iso(last_update(dash)),
            "cities": sorted(cities.values(), key=lambda c: (c["label"] == NO_ANSWER, -c["total"], c["label"].lower()))}


def csv_lines(dash: Dict[str, Any], completed_only: bool, gd=None) -> Iterator[str]:
    """Every response as CSV text: all columns for those in the file, the quota columns for live-only ones.
    Starts with a BOM so Excel reads it as UTF-8."""
    col, did = rows(gd), str(dash["_id"])
    stored = col.find_one({"_id": f"{did}:header"})
    header = stored["v"] if stored else LIVE_HEADER
    position = None
    if stored:
        try:
            position = column_positions(header, dash["columns"])
        except DashboardError:  # the column settings were changed after the upload
            header = header + LIVE_HEADER
    if position is None:
        start = len(header) - len(LIVE_HEADER)
        position = {k: start + i for i, k in enumerate(("response_id",) + QUOTA_FIELDS)}

    def line(values):
        buf = io.StringIO()
        csv.writer(buf).writerow(values + [""] * (len(header) - len(values)))
        return buf.getvalue()

    yield "﻿" + line(list(header))
    for r in col.find({"dashboard_id": did, "n": {"$gt": 1}}).sort("n", 1):
        if completed_only and not is_completed(r["q"]["status"], dash):
            continue
        values = r["v"]
        if r["src"] == "live":
            values = [""] * len(header)
            for k, v in {**r["q"], "response_id": r["rid"]}.items():
                values[position[k]] = v
        yield line(values)


# --- client access ------------------------------------------------------------
# The client page shows the counts only: never responses, statuses or downloads.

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
