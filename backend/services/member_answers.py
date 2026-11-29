"""Study-question answers a SurveyFieldwork Panel member gave on the landing page
(employment, industry, question-bank q_* questions), remembered per member so the
same question is not asked again for KEEP_DAYS (owner, 2026-11-29).

Stored in the traffic db, collection panel_member_answers:
  {_id: <panelId>, answers: {<question id>: {value, at}}, updatedAt}
Remembered answers are merged under the new ones on /api/store, so routing still
sees them. Targeting (p_*) and panel-profile (pq_*) answers live elsewhere.
"""
from datetime import datetime, timedelta
from typing import Any, Dict

from services import survey_routing

COLLECTION = "panel_member_answers"
KEEP_DAYS = 180


def study_answers(answers: Dict[str, Any]) -> Dict[str, str]:
    return {k: v for k, v in (answers or {}).items()
            if survey_routing.is_study_question(k) and str(v or "").strip()}


async def recall(db, panel_id: str, now: datetime = None) -> Dict[str, str]:
    if not panel_id:
        return {}
    doc = await db[COLLECTION].find_one({"_id": panel_id}) or {}
    cutoff = (now or datetime.utcnow()) - timedelta(days=KEEP_DAYS)
    return {k: a.get("value") for k, a in (doc.get("answers") or {}).items()
            if isinstance(a, dict) and a.get("at") and a["at"] >= cutoff and a.get("value")}


async def remember(db, panel_id: str, answers: Dict[str, Any], now: datetime = None) -> None:
    fresh = study_answers(answers)
    if not panel_id or not fresh:
        return
    now = now or datetime.utcnow()
    doc = await db[COLLECTION].find_one({"_id": panel_id}) or {}
    merged = dict(doc.get("answers") or {})
    merged.update({k: {"value": v, "at": now} for k, v in fresh.items()})
    await db[COLLECTION].update_one({"_id": panel_id}, {"$set": {"answers": merged, "updatedAt": now}}, upsert=True)
