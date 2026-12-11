"""Survey engagement of SurveyFieldwork Panel members (Panel > Overview, one funnel
since 2026-12-11): Clicked a survey -> Reached the question page -> Sent into a
survey -> outcome.

One "start" is one respondent ID (rid): the Panel makes it at the click, and every
survey the member is routed through keeps it. A start counts once, at the best
outcome it got. Steps are counted in members and in starts.

  sent and outcome   Torpedo's survey attempts - complete for any time frame
  clicked, reached   Panel start clicks and Torpedo's question page, recorded only
                     since TRACKED_FROM; None when the time frame starts earlier

"Completed" here is the one definition the whole Overview uses: members with at
least one completed start in the time frame. Counting is pure, so it can be tested
without a database.
"""
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

TRACKED_FROM = datetime(2026, 11, 29, 10)   # UTC; first recorded click was minutes earlier

COMPLETE = {"COMPLETE"}
QUOTA = {"OVERQUOTA", "QUOTA_FULL"}
SCREENED = {"TERMINATED", "QUALITY_TERM", "SECURITY_TERM", "SECURITY_TERMINATED", "CPX_TERMINATED_CINT_FALLBACK",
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


def _questions(starts: List[Dict[str, Any]]) -> Dict[str, int]:
    """Profile questions shown between the click and the question page."""
    quick = sum(1 for s in starts if s.get("gate") in ("QUICK", "NAME"))
    asked = [s for s in starts if s.get("gate") and s["gate"] not in ("QUICK", "NAME")]
    answered = sum(1 for s in asked if s.get("gateOutcome") == "answered")
    skipped = sum(1 for s in asked if s.get("gateOutcome") == "skipped")
    return {"sectionAsked": len(asked), "answered": answered, "skipped": skipped,
            "left": len(asked) - answered - skipped, "quickStartAsked": quick}


def compute(attempts: List[Dict[str, Any]], starts: List[Dict[str, Any]], landed: Iterable[str],
            since: Optional[datetime]) -> Dict[str, Any]:
    """attempts: {respondentId, panelId, status} in the time frame; starts: Panel clicks in it;
    landed: rids that opened the question page; since: start of the time frame (None = all time)."""
    landed = set(landed)
    statuses: Dict[str, List[str]] = {}
    member: Dict[str, str] = {s["rid"]: s.get("panelistId") or s["rid"] for s in starts}
    for a in attempts:
        statuses.setdefault(a["respondentId"], []).append(a.get("status"))
        member[a["respondentId"]] = a["panelId"]
    results = {rid: outcome(v) for rid, v in statuses.items()}
    outcomes = {"complete": 0, "screened_out": 0, "quota_full": 0, "no_result": 0}
    completes: Dict[str, int] = {}
    for rid, r in results.items():
        outcomes[r] += 1
        if r == "complete":
            completes[member[rid]] = completes.get(member[rid], 0) + 1

    def step(key: str, label: str, rids) -> Dict[str, Any]:
        rids = set(rids)
        return {"key": key, "label": label, "members": len({member[r] for r in rids}), "starts": len(rids)}

    tracked = since is not None and since >= TRACKED_FROM
    # A few members reach a survey without a recorded click (it is sent in the background): count them in.
    clicked = set(statuses) | {s["rid"] for s in starts}
    reached = set(statuses) | {s["rid"] for s in starts if s["rid"] in landed}
    steps = []
    if tracked:
        steps += [step("clicked", "Clicked a survey", clicked), step("reached", "Reached the question page", reached)]
    steps += [
        step("sent", "Sent into a survey", statuses),
        step("completed", "Completed a survey", [r for r, o in results.items() if o == "complete"]),
        {"key": "repeat", "label": "2+ completes", "members": sum(1 for n in completes.values() if n > 1), "starts": None},
    ]
    return {
        "steps": steps,
        "completed": {"members": len(completes), "surveys": outcomes["complete"]},
        "outcomes": outcomes,
        # Starts that never got into a survey. Same start clicks as the steps when tracked, else since TRACKED_FROM.
        "beforeSurvey": {"clicks": len(clicked) if tracked else len(starts),
                         "leftBeforeQuestionPage": sum(1 for s in starts if s["rid"] not in reached),
                         "leftAtQuestionPage": sum(1 for s in starts if s["rid"] in reached and s["rid"] not in statuses)},
        "profileQuestions": _questions(starts),
        "tracked": tracked,
        "trackedFrom": TRACKED_FROM.strftime("%Y-%m-%d"),
    }
