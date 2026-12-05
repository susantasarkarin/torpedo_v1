"""
River sampling: publisher admin and the publisher's own dashboard (2026-12-05).
Business rules live in services/river.py; routing in services/survey_routing.py.

Admin (session):
  GET  /api/river/publishers                    publishers with settings, links, 30-day stats
  PUT  /api/river/publishers/{vid}              edit settings (makes the vendor a Publisher)
  POST /api/river/publishers/{vid}/rotate-token new dashboard link
  POST /api/river/publishers/{vid}/pause        {"paused": bool, "reason": str}
  GET  /api/river/publishers/{vid}/stats        ?days=30
  GET  /api/river/payouts                       ?vid=&status=&limit=
  POST /api/river/reconcile                     ?vid=  decide held completes of reconciled projects
  POST /api/river/payouts/mark-paid             {"vid", "reference"}
Publisher (token in the URL, read-only, no respondent identifiers):
  GET  /api/river/p/{token}            HTML dashboard
  GET  /api/river/p/{token}/stats.json
"""
import html
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse

from database import (
    COL_PROJECTS,
    DB_EMAIL_AUTOMATION,
    get_async_collection,
    get_async_url_parameters_collection,
    get_async_vendors_collection,
)
from services import river
from session_state import verify_session

router = APIRouter(tags=["River sampling"])
NO_STORE = {"Cache-Control": "no-store"}


def _db():
    return get_async_url_parameters_collection().database


def _projects():
    return get_async_collection(DB_EMAIL_AUTOMATION, COL_PROJECTS)


async def _vendor_or_404(vid: str) -> Dict[str, Any]:
    vendor = await river._find_vendor(get_async_vendors_collection(), vid)
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")
    return vendor


def _public(vendor: Dict[str, Any]) -> Dict[str, Any]:
    s = river.settings(vendor)
    return {
        "vid": str(vendor.get("vid") or ""),
        "vendorName": vendor.get("vendorName") or "",
        "status": vendor.get("status") or "",
        "settings": {k: v for k, v in s.items() if k != "dashboardToken"},
        "entryLink": river.entry_link(vendor),
        "dashboardLink": river.dashboard_link(vendor),
    }


@router.get("/api/river/publishers", dependencies=[Depends(verify_session)])
async def list_publishers(days: int = Query(30)):
    vendors_col = get_async_vendors_collection()
    if river.reconcile_due():
        try:
            await river.reconcile(_db(), _projects(), vendors_col)
        except Exception as e:
            print(f"[warn] river lazy reconcile failed: {e}")
    vendors = await vendors_col.find({"vendorType": river.PUBLISHER_TYPE}).to_list(length=500)
    out = []
    for v in vendors:
        item = _public(v)
        try:
            item["stats"] = await river.stats(_db(), v, days)
        except Exception as e:
            item["stats"] = None
            print(f"[warn] river stats for {v.get('vid')} failed: {e}")
        out.append(item)
    out.sort(key=lambda i: i["vendorName"].lower())
    return JSONResponse({"publishers": out}, headers=NO_STORE)


@router.put("/api/river/publishers/{vid}", dependencies=[Depends(verify_session)])
async def update_publisher(vid: str, body: Dict[str, Any] = Body(...)):
    vendor = await _vendor_or_404(vid)
    cleaned, err = river.clean_settings(body, vendor.get("river"))
    if err:
        raise HTTPException(status_code=400, detail=err)
    await get_async_vendors_collection().update_one(
        {"_id": vendor["_id"]}, {"$set": {"vendorType": river.PUBLISHER_TYPE, "river": cleaned}})
    return _public({**vendor, "vendorType": river.PUBLISHER_TYPE, "river": cleaned})


@router.post("/api/river/publishers/{vid}/rotate-token", dependencies=[Depends(verify_session)])
async def rotate_token(vid: str):
    vendor = await _vendor_or_404(vid)
    if not river.is_publisher(vendor):
        raise HTTPException(status_code=400, detail="Not a publisher")
    token = river.new_token()
    await get_async_vendors_collection().update_one({"_id": vendor["_id"]}, {"$set": {"river.dashboardToken": token}})
    return {"dashboardLink": river.dashboard_link({**vendor, "river": {**river.settings(vendor), "dashboardToken": token}})}


@router.post("/api/river/publishers/{vid}/pause")
async def pause_publisher(vid: str, body: Dict[str, Any] = Body(...), username: str = Depends(verify_session)):
    vendor = await _vendor_or_404(vid)
    if not river.is_publisher(vendor):
        raise HTTPException(status_code=400, detail="Not a publisher")
    paused = bool(body.get("paused"))
    reason = str(body.get("reason") or ("paused by " + str(username or "admin")) if paused else "")[:200]
    await get_async_vendors_collection().update_one(
        {"_id": vendor["_id"]}, {"$set": {"river.paused": paused, "river.pausedReason": reason}})
    return {"paused": paused, "pausedReason": reason}


@router.get("/api/river/publishers/{vid}/stats", dependencies=[Depends(verify_session)])
async def publisher_stats(vid: str, days: int = Query(30)):
    vendor = await _vendor_or_404(vid)
    return JSONResponse(await river.stats(_db(), vendor, days), headers=NO_STORE)


@router.get("/api/river/payouts", dependencies=[Depends(verify_session)])
async def list_payouts(vid: Optional[str] = None, status: Optional[str] = None, limit: int = Query(200)):
    flt: Dict[str, Any] = {}
    if vid:
        flt["vid"] = str(vid)
    if status:
        if status not in river.STATUSES:
            raise HTTPException(status_code=400, detail=f"status must be one of {', '.join(river.STATUSES)}")
        flt["status"] = status
    rows = await _db()[river.LEDGER].find(flt).sort("completedAt", -1).to_list(length=max(1, min(limit, 2000)))
    for r in rows:
        for k in ("completedAt", "decidedAt", "paidAt", "createdAt"):
            if r.get(k):
                r[k] = r[k].isoformat()
        r.pop("history", None)
        r["postbacks"] = [{**p, "at": p["at"].isoformat() if p.get("at") else None} for p in r.get("postbacks") or []]
    return JSONResponse({"payouts": rows}, headers=NO_STORE)


@router.post("/api/river/reconcile", dependencies=[Depends(verify_session)])
async def run_reconcile(vid: Optional[str] = None):
    return await river.reconcile(_db(), _projects(), get_async_vendors_collection(), vid)


@router.post("/api/river/payouts/mark-paid")
async def mark_paid(body: Dict[str, Any] = Body(...), username: str = Depends(verify_session)):
    vid = str(body.get("vid") or "").strip()
    reference = str(body.get("reference") or "").strip()
    if not vid or not reference:
        raise HTTPException(status_code=400, detail="vid and a payment reference are required")
    await _vendor_or_404(vid)
    n = await river.mark_paid(_db(), vid, reference, by=str(username or ""))
    return {"markedPaid": n}


# ---------------------------------------------------------------------------
# Publisher dashboard (token)
# ---------------------------------------------------------------------------

async def _vendor_by_token(token: str) -> Dict[str, Any]:
    if not token or len(token) < 32:
        raise HTTPException(status_code=404, detail="Not found")
    vendor = await get_async_vendors_collection().find_one({"river.dashboardToken": token})
    if not vendor or not river.is_publisher(vendor):
        raise HTTPException(status_code=404, detail="Not found")
    return vendor


@router.get("/api/river/p/{token}/stats.json")
async def publisher_stats_public(token: str, days: int = Query(30)):
    vendor = await _vendor_by_token(token)
    return JSONResponse(await river.stats(_db(), vendor, days), headers=NO_STORE)


@router.get("/api/river/p/{token}", response_class=HTMLResponse)
async def publisher_dashboard(token: str):
    vendor = await _vendor_by_token(token)
    name = html.escape(vendor.get("vendorName") or "Publisher")
    return HTMLResponse(_DASHBOARD_HTML.replace("__NAME__", name), headers={
        **NO_STORE, "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"})


_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>__NAME__ · Traffic report</title>
<style>
:root{--o:#E8890B;--ink:#1A1A1A;--mut:#6B6B6B;--line:#E6E6E6;--bg:#FAFAF8}
*{box-sizing:border-box}body{margin:0;font-family:Inter,system-ui,-apple-system,Segoe UI,sans-serif;color:var(--ink);background:var(--bg)}
header{padding:24px 32px;border-bottom:3px solid var(--o);background:#fff}h1{margin:0;font-size:20px}
.sub{color:var(--mut);font-size:13px;margin-top:4px}main{max-width:1000px;margin:0 auto;padding:24px 32px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}
.tile{background:#fff;border:1px solid var(--line);border-radius:8px;padding:16px}.tile b{display:block;font-size:24px;margin-top:6px;font-variant-numeric:tabular-nums}
.tile span{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:8px;margin-top:20px}
th,td{padding:10px 14px;text-align:left;border-bottom:1px solid var(--line);font-size:14px}th{color:var(--mut);font-weight:600;font-size:12px}
td.n{text-align:right;font-variant-numeric:tabular-nums}.warn{background:#FFF4E5;border:1px solid var(--o);padding:12px 16px;border-radius:8px;margin-bottom:16px}
select{font:inherit;padding:6px 8px;border:1px solid var(--line);border-radius:6px}.note{color:var(--mut);font-size:13px;margin-top:20px;line-height:1.5}
</style></head><body>
<header><h1>__NAME__</h1><div class="sub">Traffic report · Cogentix Research</div></header>
<main>
<p><label>Period <select id="days"><option value="7">Last 7 days</option><option value="30" selected>Last 30 days</option><option value="90">Last 90 days</option></select></label></p>
<div id="paused"></div><div class="tiles" id="tiles"></div>
<table><thead><tr><th>Country</th><th class="n">Completes</th><th class="n">Rejected by client</th></tr></thead><tbody id="cc"></tbody></table>
<p class="note">Completes are <b>pending</b> until the client closes the project. They then become <b>approved</b> (payable) or
<b>rejected</b> (the client rejected that respondent). Only approved completes are paid.</p>
</main>
<script>
const money=(c,cur)=>new Intl.NumberFormat(undefined,{style:'currency',currency:cur||'USD'}).format((c||0)/100);
const pct=v=>v==null?'—':(v*100).toFixed(1)+'%';
async function load(){
  const d=document.getElementById('days').value;
  const r=await fetch(location.pathname.replace(/\\/$/,'')+'/stats.json?days='+d,{cache:'no-store'});
  if(!r.ok){document.getElementById('tiles').textContent='Report unavailable.';return}
  const s=await r.json(),b=s.byStatus;
  document.getElementById('paused').innerHTML=s.paused?'<div class="warn">Traffic from this source is paused. Please contact your Cogentix account manager.</div>':'';
  const t=[['Visits',s.visits],['Completes',s.completes],['Visit → complete',pct(s.conversionRate)],
    ['Pending',b.held.count+' · '+money(s.pendingCents,s.currency)],['Approved',b.approved.count+' · '+money(s.payableCents,s.currency)],
    ['Rejected',b.rejected.count+' ('+pct(s.rejectRate)+')'],['Paid',b.paid.count+' · '+money(s.paidCents,s.currency)]];
  document.getElementById('tiles').innerHTML=t.map(([k,v])=>`<div class="tile"><span>${k}</span><b>${v}</b></div>`).join('');
  const rows=Object.entries(s.byCountry).sort((a,b)=>b[1].completes-a[1].completes);
  document.getElementById('cc').innerHTML=rows.length?rows.map(([c,v])=>`<tr><td>${c}</td><td class="n">${v.completes}</td><td class="n">${v.rejected}</td></tr>`).join(''):'<tr><td colspan="3">No completes in this period.</td></tr>';
}
document.getElementById('days').onchange=load;load();
</script></body></html>"""
