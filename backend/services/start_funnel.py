"""Drop-off report for SurveyFieldwork Panel members (2026-11-29): for every
"Start survey" click, how far the member got.

  1. Clicked Start                      (Panel: survey_starts)
  2. Before-survey profile questions    shown -> answered / skipped / left
  3. Reached Torpedo's question page    (traffic db: landing_views)
  4. Sent into a survey                 (url_parameters with this rid)
  5. Survey result                      complete / screened out / quota full / no result yet

The join key is the respondent ID (rid) on the Panel's Torpedo link. Counting is
pure (compute) so it can be tested without a database.
"""
from typing import Any, Dict, Iterable, List

COMPLETE = {"COMPLETE"}
QUOTA = {"OVERQUOTA", "QUOTA_FULL"}
SCREENED = {"TERMINATED", "QUALITY_TERM", "SECURITY_TERMINATED", "CPX_TERMINATED_CINT_FALLBACK",
            "SFW_BLOCKED", "NOT_ROUTED"}


def outcome(statuses: Iterable[str]) -> str:
    """Best result across all the surveys one start went through."""
    s = {str(x or "").upper() for x in statuses}
    if s & COMPLETE:
        return "complete"
    if s & SCREENED:
        return "screened_out"
    if s & QUOTA:
        return "quota_full"
    return "no_result"


def _pct(n: int, d: int) -> float:
    return round(100.0 * n / d, 1) if d else 0.0


def compute(starts: List[Dict[str, Any]], landed: Iterable[str], statuses_by_rid: Dict[str, List[str]]) -> Dict[str, Any]:
    landed = set(landed)
    total = len(starts)
    gated = [s for s in starts if s.get("gate")]
    quick = [s for s in gated if s.get("gate") in ("QUICK", "NAME")]
    sections = [s for s in gated if s.get("gate") not in ("QUICK", "NAME")]
    answered = sum(1 for s in sections if s.get("gateOutcome") == "answered")
    skipped = sum(1 for s in sections if s.get("gateOutcome") == "skipped")
    reached = [s for s in starts if s["rid"] in landed or s["rid"] in statuses_by_rid]
    entered = [s for s in starts if s["rid"] in statuses_by_rid]
    results = {"complete": 0, "screened_out": 0, "quota_full": 0, "no_result": 0}
    for s in entered:
        results[outcome(statuses_by_rid[s["rid"]])] += 1

    steps = [
        {"key": "clicked", "label": "Clicked Start", "count": total},
        {"key": "reached", "label": "Reached the question page", "count": len(reached)},
        {"key": "entered", "label": "Sent into a survey", "count": len(entered)},
        {"key": "complete", "label": "Completed a survey", "count": results["complete"]},
    ]
    prev = None
    for st in steps:
        st["pctOfClicks"] = _pct(st["count"], total)
        st["lostFromPrevious"] = (prev - st["count"]) if prev is not None else 0
        prev = st["count"]
    return {
        "starts": total,
        "steps": steps,
        "profileQuestions": {
            "sectionAsked": len(sections), "answered": answered, "skipped": skipped,
            "left": len(sections) - answered - skipped,
            "quickStartAsked": len(quick),
        },
        "results": {**results, "pct": {k: _pct(v, len(entered)) for k, v in results.items()}},
        # Left before the question page: lost at the Panel (profile questions, or the tab was closed).
        "lostBeforeQuestionPage": total - len(reached),
        # Reached the question page but never sent into a survey: gave up there, or nothing fit.
        "lostAtQuestionPage": len(reached) - len(entered),
    }
