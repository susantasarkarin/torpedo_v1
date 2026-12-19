"""
Survey dashboards: completes by quota, from Zoho Survey's webhook and uploaded exports.

  GET    /api/survey-dashboards                      list
  POST   /api/survey-dashboards                      create {name, ageBands?, columns?, completed?, countNoStatus?}
  PUT    /api/survey-dashboards/{id}                 edit
  DELETE /api/survey-dashboards/{id}                 remove it and its responses
  POST   /api/survey-dashboards/{id}/webhook-key     new webhook key (replaces the old one)
  POST   /api/survey-dashboards/{id}/upload          load a .csv / .xlsx export
  GET    /api/survey-dashboards/{id}/summary         counts by quota
  GET    /api/survey-dashboards/{id}/download        data as CSV (?completed=true for completes only)
  POST   /api/survey-dashboards/{id}/client-access   new client link (replaces the old one)
  DELETE /api/survey-dashboards/{id}/client-access   close the client page
  POST   /api/webhooks/zoho-survey/{id}              PUBLIC, no key: one response for that dashboard
  POST   /api/webhooks/zoho-survey                   PUBLIC, no key: the newest dashboard (an old X-Survey-Key still picks its own)
  GET    /api/quota-view/{slug}                      PUBLIC, random link: counts only

Logic: services/survey_dashboards.py.
"""
import re
from datetime import datetime
from typing import Any, Dict
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse

from services import survey_dashboards as S
from session_state import verify_session

router = APIRouter(prefix="/api/survey-dashboards", tags=["Survey dashboards"], dependencies=[Depends(verify_session)])
public_router = APIRouter(tags=["Survey dashboards (public)"])

NO_STORE = {"Cache-Control": "no-store"}
WEBHOOK_PATH = "/api/webhooks/zoho-survey"
MAX_WEBHOOK_BYTES = 1_000_000


def _get(dashboard_id: str) -> Dict[str, Any]:
    dash = S.get(dashboard_id)
    if not dash:
        raise HTTPException(404, "Dashboard not found")
    return dash


def _out(d: Dict[str, Any]) -> Dict[str, Any]:
    client = d.get("client") or {}
    return {
        "id": str(d["_id"]), "name": d["name"], "columns": d["columns"], "completed": d["completed"],
        "countNoStatus": d.get("count_no_status", False), "ageBands": ", ".join(b["label"] for b in d["age_bands"]),
        "webhookPath": f"{WEBHOOK_PATH}/{d['_id']}", "hasWebhookKey": bool(d.get("webhook")),
        "lastLiveAt": S.iso(d.get("last_live_at")), "lastLiveError": d.get("last_live_error"),
        "liveMissing": d.get("live_missing") or [], "lastFileAt": S.iso(d.get("last_file_at")),
        "clientPath": f"/quotas/{client['slug']}" if client else None,
    }


def _run(fn, *args):
    try:
        return fn(*args)
    except S.DashboardError as e:
        raise HTTPException(400, str(e))


@router.get("")
def list_dashboards():
    return JSONResponse({"dashboards": [_out(d) for d in S.dashboards().find({}).sort("created_at", -1)]}, headers=NO_STORE)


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


@router.post("/{dashboard_id}/webhook-key")
def webhook_key(dashboard_id: str):
    return JSONResponse({"key": S.new_webhook_key(_get(dashboard_id))}, headers=NO_STORE)


@router.post("/{dashboard_id}/upload")
def upload(dashboard_id: str, file: UploadFile = File(...)):
    dash = _get(dashboard_id)
    return _run(lambda: S.load_file(dash, S.file_rows(file.filename or "", file.file.read())))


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
    return {"clientPath": f"/quotas/{S.open_client_access(_get(dashboard_id))}"}


@router.delete("/{dashboard_id}/client-access")
def close_client(dashboard_id: str):
    S.close_client_access(_get(dashboard_id))
    return {"closed": True}


@public_router.post(WEBHOOK_PATH)
@public_router.post(WEBHOOK_PATH + "/{dashboard_id}")
async def zoho_survey(request: Request, dashboard_id: str = ""):
    key = (request.headers.get("x-survey-key") or "").strip()
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_WEBHOOK_BYTES:
            raise HTTPException(413, "Too large")
    result = await run_in_threadpool(_run, S.receive, key, raw, None, dashboard_id or None)
    if result is None:
        raise HTTPException(404, "Dashboard not found")
    return result


@public_router.get("/api/quota-view/{slug}")
def client_view(slug: str):
    result = S.client_summary(slug)
    if result is None:
        return JSONResponse({"error": "This page is closed"}, status_code=404, headers=NO_STORE)
    return JSONResponse(result, headers=NO_STORE)
