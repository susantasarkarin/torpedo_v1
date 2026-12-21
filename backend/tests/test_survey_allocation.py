"""A study that keeps answering quota full is still offered (owner, 2026-12-22)."""
import asyncio

from services import survey_allocation as alloc


def _rank(monkeypatch, returns, load, projects, objective="balanced"):
    async def rows(pipeline, _col):
        if isinstance(pipeline[1]["$group"]["_id"], str):  # recent_entrants
            return [{"_id": no, "n": n} for no, n in load.items()]
        return [{"_id": {"pid": no, "status": status, "g": "m", "y": 1990, "stale": False}, "n": n}
                for no, status, n in returns]
    monkeypatch.setattr(alloc, "_by_date", rows)
    monkeypatch.setattr(alloc, "_CACHE", {})
    return asyncio.run(alloc.rank(None, projects, {"gender": "m", "birthday_year": 1990}, objective))


def test_quota_full_returns_never_remove_a_study(monkeypatch):
    returns = [("72920", "OVERQUOTA", 25), ("61684", "TERMINATED", 5)]
    for objective in ("balanced", "conversion"):
        ranked = _rank(monkeypatch, returns, {"72920": 25, "61684": 5},
                       [{"surveyNo": "72920"}, {"surveyNo": "61684"}], objective)
        assert {p["surveyNo"] for p in ranked} == {"72920", "61684"}
        assert all(p["_alloc"]["of"] == 2 for p in ranked)  # ranked on stats, not the error fallback


def test_least_loaded_first_and_priority_wins(monkeypatch):
    load = {"72920": 3, "61684": 9, "24842": 50}
    ranked = _rank(monkeypatch, [], load, [{"surveyNo": "61684"}, {"surveyNo": "72920"},
                                          {"surveyNo": "24842", "routingPriority": "1"}])
    assert [p["surveyNo"] for p in ranked] == ["24842", "72920", "61684"]
