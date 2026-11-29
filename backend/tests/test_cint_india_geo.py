"""India state / city / PIN go to Cint as its question-library codes (2026-11-29)."""
from routers import traffic as t


def test_state_city_pin_codes():
    p = t._build_geo_profiling_params("IN", "Maharashtra", "400001", "Mumbai")
    assert p == {"79400": "21", "79332": t._IN_CITY_PRECODES["MUMBAI"], "79365": "400001"}


def test_aliases_and_ipinfo_names():
    p = t._build_geo_profiling_params("in", "National Capital Territory of Delhi", "", "New Delhi")
    assert p["79400"] == "10" and p["79332"] == "78" and "79365" not in p
    assert t._build_geo_profiling_params("IN", "Karnataka", "", "Bengaluru")["79332"] == "9"
    assert t._build_geo_profiling_params("IN", "Jammu & Kashmir", "", "")["79400"] == "15"


def test_unlisted_city_is_rest_of_india_and_unknown_state_skipped():
    p = t._build_geo_profiling_params("IN", "Atlantis", "12345", "Some Small Town")
    assert p == {"79332": t._IN_CITY_REST}
    assert t._build_geo_profiling_params("IN", "", "", "") == {}


def test_us_unchanged():
    assert t._build_geo_profiling_params("US", "CA", "94105", "") == {"45": "6", "47": "94105"}
