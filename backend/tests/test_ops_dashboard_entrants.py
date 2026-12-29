"""Operations dashboard: an entrant is one visit that entered a survey (owner, 2026-12-29)."""
from routers import ops_dashboard as od


def test_people_without_a_survey_are_not_entrants():
    r = od._rates({"complete": 5, "terminate": 40, "quota": 5, "notRouted": 950})
    assert (r["entrants"], r["noSurvey"], r["conversion"], r["terminationRate"]) == (50, 950, 10.0, 80.0)


def test_only_no_survey_visits_gives_no_rates():
    r = od._rates({"notRouted": 3})
    assert (r["entrants"], r["conversion"]) == (0, None)


def test_visits_group_on_the_routing_session():
    project, group, _ = od._visit_stages()
    assert project["$project"]["visit"] == {"$ifNull": ["$routingSessionId", "$_id"]}
    assert group["$group"]["_id"] == "$visit"
