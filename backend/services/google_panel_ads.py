"""
Google Ads results for Panel > Overview, with the access on Marketing > Integrations >
Google Ads. Only campaigns whose ads open the Panel are kept.
"""
from datetime import datetime
from typing import Any, Dict, List

from services import panel_ads


def accounts(setting: Any) -> List[str]:
    """The customer_ids setting: text, a list, or a map per business unit. Digits only."""
    found = list(setting.values()) if isinstance(setting, dict) else [setting]
    flat = [x for v in found for x in (v if isinstance(v, list) else str(v or "").split(","))]
    return [i for i in ("".join(ch for ch in str(x) if ch.isdigit()) for x in flat) if i]


def fetch(cred: Dict[str, Any], now: datetime, http, gd) -> List[Dict[str, Any]]:
    from marketing import google_ads
    cl = google_ads.Client(cred, http)
    ids = accounts(cred["settings"].get("customer_ids"))
    if not ids:
        raise RuntimeError("enter the Google Ads customer ID")
    window = f"segments.date BETWEEN '{panel_ads.since_date(panel_ads.WINDOW_DAYS, now)}' AND '{panel_ads.since_date(1, now)}'"
    rows: List[Dict[str, Any]] = []
    for cid in ids:
        days = cl.search(cid, "SELECT campaign.id, campaign.name, customer.currency_code, segments.date, metrics.impressions, "
                              f"metrics.clicks, metrics.cost_micros FROM campaign WHERE {window} AND metrics.impressions > 0")
        if not days:
            continue
        panel = panel_ads.known_campaigns(gd, "google")
        for r in cl.search(cid, "SELECT campaign.id, ad_group_ad.ad.final_urls FROM ad_group_ad"):
            if panel_ads.opens_panel((r.get("adGroupAd") or {}).get("ad")):
                panel.add(str(r["campaign"]["id"]))
        for r in cl.search(cid, "SELECT campaign.id, asset_group.final_urls FROM asset_group"):      # Performance Max
            if panel_ads.opens_panel(r.get("assetGroup")):
                panel.add(str(r["campaign"]["id"]))
        for r in days:
            c, m = r["campaign"], r.get("metrics") or {}
            if str(c["id"]) in panel:
                rows.append(panel_ads.clean_row({
                    "platform": "google", "date": r["segments"]["date"], "currency": r["customer"]["currencyCode"],
                    "campaignId": c["id"], "campaign": c.get("name"), "impressions": m.get("impressions"),
                    "clicks": m.get("clicks"), "spend": int(m.get("costMicros") or 0) / 1e6}))
    return rows
