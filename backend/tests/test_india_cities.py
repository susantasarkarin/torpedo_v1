"""India city list: one name per place for answers and project targets (2026-12-06)."""
import re

from services import india_cities, respondent_profile as rp


def _key(s):
    return re.sub(r"[^a-z]", "", s.lower())


def test_no_alias_points_at_two_cities():
    seen = {}
    for c in india_cities.data()["cities"]:
        assert set(c["states"]) <= set(india_cities.data()["states"]), c["name"]
        for name in [c["name"], *c["aliases"]]:
            assert seen.setdefault(_key(name), c["name"]) == c["name"], name


def test_spellings_and_suburbs_map_to_the_list_name():
    assert india_cities.canonical_city("Bangalore") == "Bengaluru"
    assert india_cities.canonical_city("Gurgaon") == "Delhi NCR"
    assert india_cities.canonical_city("Navi Mumbai") == "Mumbai"
    assert india_cities.canonical_city("Siwan") == "Siwan"  # not listed: unchanged
    assert india_cities.canonical_state("National Capital Territory of Delhi") == "Delhi"


def test_targets_match_any_spelling_of_the_same_city():
    crit = rp.criteria({"cities": ["Delhi", "Bangalore"]})
    assert rp.reasons(crit, {"city": "Noida"}) == []
    assert rp.reasons(crit, {"city": "Bengaluru"}) == []
    assert rp.reasons(crit, {"city": "Pune"}) == ["city"]
    assert rp.reasons(crit, {"city": "__other__"}) == ["city"]


def test_panel_city_answers_are_read_as_list_names():
    assert rp.from_panel_answers({"CORE_05": "Delhi", "CORE_06": "Dwarka"})["city"] == "Delhi NCR"
