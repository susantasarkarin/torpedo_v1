from services import start_funnel as f


def test_outcome_priority():
    assert f.outcome(["TERMINATED", "COMPLETE"]) == "complete"
    assert f.outcome(["OVERQUOTA", "CPX_TERMINATED_CINT_FALLBACK"]) == "screened_out"
    assert f.outcome(["OVERQUOTA"]) == "quota_full"
    assert f.outcome(["INCOMPLETE"]) == "no_result"


def test_compute_steps_and_losses():
    starts = [
        {"rid": "a", "gate": "BNK", "gateOutcome": "answered"},
        {"rid": "b", "gate": "BNK", "gateOutcome": "skipped"},
        {"rid": "c", "gate": "INS", "gateOutcome": None},       # left at the profile questions
        {"rid": "d", "gate": None},
        {"rid": "e", "gate": "QUICK"},
    ]
    landed = {"a", "b", "d"}
    statuses = {"a": ["TERMINATED", "COMPLETE"], "b": ["OVERQUOTA"]}
    r = f.compute(starts, landed, statuses)
    counts = {s["key"]: s["count"] for s in r["steps"]}
    assert counts == {"clicked": 5, "reached": 3, "entered": 2, "complete": 1}
    assert r["profileQuestions"] == {"sectionAsked": 3, "answered": 1, "skipped": 1, "left": 1, "quickStartAsked": 1}
    assert r["lostBeforeQuestionPage"] == 2 and r["lostAtQuestionPage"] == 1
    assert r["results"]["complete"] == 1 and r["results"]["quota_full"] == 1
    assert r["steps"][1]["lostFromPrevious"] == 2 and r["steps"][0]["pctOfClicks"] == 100.0


def test_empty():
    r = f.compute([], set(), {})
    assert r["starts"] == 0 and all(s["pctOfClicks"] == 0 for s in r["steps"])
