from datetime import datetime

from services import start_funnel as f

SINCE = datetime(2026, 12, 4)


def test_outcome_priority():
    assert f.outcome(["TERMINATED", "COMPLETE"]) == "complete"
    assert f.outcome(["OVERQUOTA", "CPX_TERMINATED_CINT_FALLBACK"]) == "screened_out"
    assert f.outcome(["SECURITY_TERM"]) == "screened_out"
    assert f.outcome(["OVERQUOTA"]) == "quota_full"
    assert f.outcome(["INCOMPLETE"]) == "no_result"


STARTS = [
    {"rid": "a", "panelistId": "P1", "gate": "BNK", "gateOutcome": "answered"},
    {"rid": "b", "panelistId": "P1", "gate": "BNK", "gateOutcome": "skipped"},
    {"rid": "c", "panelistId": "P2", "gate": "INS", "gateOutcome": None},       # left at the profile questions
    {"rid": "d", "panelistId": "P3", "gate": None},                              # left on the question page
    {"rid": "e", "panelistId": "P3", "gate": "QUICK"},
]
ATTEMPTS = [
    {"respondentId": "a", "panelId": "P1", "status": "TERMINATED"}, {"respondentId": "a", "panelId": "P1", "status": "COMPLETE"},
    {"respondentId": "b", "panelId": "P1", "status": "COMPLETE"},
    {"respondentId": "x", "panelId": "P4", "status": "OVERQUOTA"},               # no recorded click
]


def test_one_funnel_in_members_and_starts_that_adds_up():
    r = f.compute(ATTEMPTS, STARTS, {"a", "b", "d"}, SINCE)
    assert [(s["key"], s["members"], s["starts"]) for s in r["steps"]] == [
        ("clicked", 4, 6), ("reached", 3, 4), ("sent", 2, 3), ("completed", 1, 2), ("repeat", 1, None)]
    assert r["completed"] == {"members": 1, "surveys": 2}
    assert r["outcomes"] == {"complete": 2, "screened_out": 0, "quota_full": 1, "no_result": 0}
    b = r["beforeSurvey"]
    assert (b["leftBeforeQuestionPage"], b["leftAtQuestionPage"]) == (2, 1)
    assert sum(r["outcomes"].values()) + b["leftBeforeQuestionPage"] + b["leftAtQuestionPage"] == b["clicks"] == 6
    assert r["profileQuestions"] == {"sectionAsked": 3, "answered": 1, "skipped": 1, "left": 1, "quickStartAsked": 1}


def test_clicks_are_left_out_when_the_time_frame_starts_before_tracking():
    for since in (datetime(2026, 11, 11), None):
        r = f.compute(ATTEMPTS, STARTS, {"a"}, since)
        assert [s["key"] for s in r["steps"]] == ["sent", "completed", "repeat"] and not r["tracked"]
        assert r["beforeSurvey"]["clicks"] == 5


def test_empty():
    r = f.compute([], [], set(), SINCE)
    assert all(s["members"] == 0 for s in r["steps"]) and r["completed"] == {"members": 0, "surveys": 0}
