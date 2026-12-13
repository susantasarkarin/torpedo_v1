"""
Survey dashboards: completes by quota from a Google Sheet or an uploaded export.

  GET    /api/survey-dashboards                      list + the Google account to share sheets with
  POST   /api/survey-dashboards                      create {name, sheetLink?, tab?, ageBands?, columns?, completed?}
  PUT    /api/survey-dashboards/{id}                 edit
  DELETE /api/survey-dashboards/{id}                 remove it and its copied responses
  POST   /api/survey-dashboards/{id}/sync            copy the sheet now
  POST   /api/survey-dashboards/{id}/upload          load a .csv / .xlsx instead of a sheet
  GET    /api/survey-dashboards/{id}/summary         counts by quota
  GET    /api/survey-dashboards/{id}/download        full data as CSV (?completed=true for completes only)
  POST   /api/survey-dashboards/{id}/client-access   new client link + passcode (replaces the old one)
  DELETE /api/survey-dashboards/{id}/client-access   close the client page
  POST   /api/quota-view/{slug}                      PUBLIC, passcode in the body: counts only

Logic: services/survey_dashboards.py. Sync: every 10 minutes (background_job_scheduler).
"""
import re
from datetime import datetime
from typing import Any, Dict
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from services import survey_dashboards as S
from session_state import verify_session

router = APIRouter(prefix="/api/survey-dashboards", tags=["Survey dashboards"], dependencies=[Depends(verify_session)])
public_router = APIRouter(prefix="/api/quota-view", tags=["Survey dashboards (client page)"])

NO_STORE = {"Cache-Control": "no-store"}


def _get(dashboard_id: str) -> Dict[str, Any]:
    dash = S.get(dashboard_id)
    if not dash:
        raise HTTPException(404, "Dashboard not found")
    return dash


def _out(d: Dict[str, Any]) -> Dict[str, Any]:
    client = d.get("client") or {}
    return {
        "id": str(d["_id"]), "name": d["name"],
        "sheetLink": f"https://docs.google.com/spreadsheets/d/{d['sheet_id']}/edit" if d.get("sheet_id") else "",
        "tab": d.get("tab") or "", "autoSync": d.get("auto_sync", True), "columns": d["columns"],
        "completed": d["completed"], "ageBands": ", ".join(b["label"] for b in d["age_bands"]),
        "responses": d.get("responses", 0), "lastSyncAt": S.iso(d.get("last_sync_at")),
        "lastError": d.get("last_error"), "clientPath": f"/quotas/{client['slug']}" if client else None,
    }


def _run(fn, *args):
    try:
        return fn(*args)
    except S.DashboardError as e:
        raise HTTPException(400, str(e))


@router.get("")
def list_dashboards():
    try:
        account = S.google_account().get("client_email")
    except S.DashboardError:
        account = None
    return JSONResponse({"googleAccount": account,
                         "dashboards": [_out(d) for d in S.dashboards().find({}).sort("created_at", -1)]}, headers=NO_STORE)


@router.post("")
def create(body: Dict[str, Any] = Body(...), user: str = Depends(verify_session)):
    doc = {**_run(S.clean_settings, body), "created_at": datetime.utcnow(), "created_by": user}
    doc["_id"] = S.dashboards().insert_one(doc).inserted_id
    S.ensure_indexes()
    return _out(doc)


@router.put("/{dashboard_id}")
def edit(dashboard_id: str, body: Dict[str, Any] = Body(...)):
    dash = _get(dashboard_id)
    S.dashboards().update_one({"_id": dash["_id"]}, {"$set": _run(S.clean_settings, body, dash)})
    return _out(_get(dashboard_id))


@router.delete("/{dashboard_id}")
def remove(dashboard_id: str):
    S.delete(_get(dashboard_id))
    return {"deleted": True}


@router.post("/{dashboard_id}/sync")
def sync_now(dashboard_id: str):
    return _run(S.sync, _get(dashboard_id))


@router.post("/{dashboard_id}/upload")
def upload(dashboard_id: str, file: UploadFile = File(...)):
    dash = _get(dashboard_id)
    if dash.get("sheet_id"):
        raise HTTPException(400, "This dashboard copies a Google Sheet. Remove the sheet link before uploading a file.")
    return _run(S.load, dash, lambda: S.file_rows(file.filename or "", file.file.read()))


@router.get("/{dashboard_id}/summary")
def get_summary(dashboard_id: str):
    return JSONResponse(S.summary(_get(dashboard_id)), headers=NO_STORE)


@router.get("/{dashboard_id}/download")
def download(dashboard_id: str, completed: bool = Query(False)):
    dash = _get(dashboard_id)
    name = re.sub(r'[\\/:*?"<>|\r\n]+', " ", dash["name"]).strip() + (" - completed" if completed else " - all data")
    return StreamingResponse(S.csv_lines(dash, completed), media_type="text/csv; charset=utf-8", headers={
        **NO_STORE, "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name + '.csv')}"})


@router.post("/{dashboard_id}/client-access")
def open_client(dashboard_id: str):
    access = S.open_client_access(_get(dashboard_id))
    return JSONResponse({"clientPath": f"/quotas/{access['slug']}", "passcode": access["passcode"]}, headers=NO_STORE)


@router.delete("/{dashboard_id}/client-access")
def close_client(dashboard_id: str):
    S.close_client_access(_get(dashboard_id))
    return {"closed": True}


@public_router.post("/{slug}")
def client_view(slug: str, body: Dict[str, Any] = Body(...)):
    result = S.client_summary(slug, str(body.get("passcode") or "").strip().lower())
    if result is None:  # same answer for a wrong passcode, a closed page and an unknown link
        raise HTTPException(401, "Wrong passcode, or this page is closed")
    return JSONResponse(result, headers=NO_STORE)
