"""Ad platform results for the Panel journey chart (services/panel_ads.py)."""
from datetime import datetime

import pytest

from services import panel_ads

ROW = {"platform": "Quora", "date": "2026-12-10", "campaignId": "1", "campaign": "India", "currency": "inr",
       "impressions": "7052", "clicks": "84", "spend": "448.83"}


def test_clean_row():
    r = panel_ads.clean_row(ROW)
    assert (r["platform"], r["currency"], r["clicks"], r["spend"]) == ("quora", "INR", 84, 448.83)
    for bad in ({"platform": "bing"}, {"date": "10/12/2026"}, {"date": "2026-13-01"}, {"campaignId": ""}, {"currency": ""}, {"clicks": "-1"}):
        with pytest.raises(ValueError):
            panel_ads.clean_row({**ROW, **bad})


def test_window_uses_india_days():
    assert panel_ads.since_date(7, datetime(2026, 12, 10, 20, 0)) == "2026-12-05"   # already 11 Dec in India
    assert panel_ads.since_date(0, datetime(2026, 12, 10)) is None


def test_summary_per_channel_in_inr():
    rows = [panel_ads.clean_row(ROW), panel_ads.clean_row({**ROW, "date": "2026-12-09", "clicks": 16, "spend": 51.17}),
            panel_ads.clean_row({**ROW, "platform": "reddit", "currency": "USD", "clicks": 200, "spend": 10})]
    by = {c["name"]: c for c in panel_ads.summarise(rows, {"INR": 1.0, "USD": 90.0})["channels"]}
    assert by["Quora"]["clicks"] == 100 and by["Quora"]["spendInr"] == 500.0 and by["Quora"]["dataTo"] == "2026-12-10"
    assert by["Reddit"]["spendInr"] == 900.0
    no_rate = {c["name"]: c for c in panel_ads.summarise(rows, {"INR": 1.0})["channels"]}
    assert no_rate["Reddit"]["spendInr"] is None and no_rate["Reddit"]["clicks"] == 200
