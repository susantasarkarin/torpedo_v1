"""
Facebook ad results for Panel > Overview from the Marketing API, with the access token on
Marketing > Integrations > Meta. Only campaigns whose ads open the Panel are kept (the same
accounts also run ads that go elsewhere, e.g. to WhatsApp). Clicks are link clicks.
"""
import json
from datetime import datetime
from typing import Any, Dict, List

from services import panel_ads

# The Panel's own ad accounts, used until others are entered on the Integrations page.
ACCOUNTS = ("act_113922662499513", "act_567952238752994")
CREATIVE = "creative{link_url,object_story_spec,asset_feed_spec,template_url}"


def accounts(setting: Any) -> List[str]:
    """The ad_account_ids setting: text, a list, or a map per business unit."""
    found = list(setting.values()) if isinstance(setting, dict) else [setting]
    flat = [x for v in found for x in (v if isinstance(v, list) else str(v or "").split(","))]
    ids = [str(x).strip() for x in flat if str(x).strip()]
    return [i if i.startswith("act_") else f"act_{i}" for i in ids] or list(ACCOUNTS)


def fetch(cred: Dict[str, Any], now: datetime, http, gd) -> List[Dict[str, Any]]:
    from marketing import meta
    cl = meta.Client(cred, http)
    span = json.dumps({"since": panel_ads.since_date(panel_ads.WINDOW_DAYS, now), "until": panel_ads.since_date(1, now)})
    rows: List[Dict[str, Any]] = []
    for act in accounts(cred["settings"].get("ad_account_ids")):
        days = cl.paged(f"{act}/insights", level="campaign", time_increment=1, limit=500, time_range=span,
                        fields="campaign_id,campaign_name,account_currency,impressions,inline_link_clicks,spend")
        if not days:
            continue
        panel = panel_ads.known_campaigns(gd, "meta")
        for ad in cl.paged(f"{act}/ads", fields=f"campaign_id,{CREATIVE}", limit=100):
            if panel_ads.opens_panel(ad.get("creative")):
                panel.add(str(ad.get("campaign_id")))
        rows += [panel_ads.clean_row({"platform": "meta", "date": r.get("date_start"), "currency": r.get("account_currency"),
                                      "campaignId": r.get("campaign_id"), "campaign": r.get("campaign_name"),
                                      "impressions": r.get("impressions"), "clicks": r.get("inline_link_clicks"), "spend": r.get("spend")})
                 for r in days if str(r.get("campaign_id")) in panel]
    return rows
