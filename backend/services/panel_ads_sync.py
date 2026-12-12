"""
Refreshes the ad results on Panel > Overview (services/panel_ads.py) straight from each ad
platform's own API: ChatGPT, Reddit, Facebook (Meta) and Google Ads.

Access is entered on Marketing > Integrations; a platform without it is skipped. Every run
re-reads the last 14 days, because platforms correct recent spend and clicks. A platform
that fails keeps its stored rows, and its card on that page says why.
Quora has no connection here: its reporting API needs access from Quora; until then
scripts/import_panel_ads.py loads its figures.
"""
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

from services import chatgpt_ads, google_panel_ads, meta_panel_ads, panel_ads, reddit_ads

# integration -> secrets it cannot work without, and fetch(credentials, now, http, gd) -> clean rows
SOURCES: Dict[str, Dict[str, Any]] = {
    "chatgpt_ads": {"needs": ("api_key",), "fetch": chatgpt_ads.fetch},
    "reddit_ads": {"needs": ("refresh_token", "client_secret"), "fetch": reddit_ads.fetch},
    "meta": {"needs": ("system_user_token",), "fetch": meta_panel_ads.fetch},
    "google_ads": {"needs": ("developer_token", "client_secret", "refresh_token"), "fetch": google_panel_ads.fetch},
}


def hide_secrets(text: str, cred: Dict[str, Any]) -> str:
    """Error text goes to the Integrations page and the log: take every stored secret out of it."""
    for value in cred.values():
        if isinstance(value, str) and value:
            text = text.replace(value, "***").replace(quote(value, safe=""), "***")
    return text


def run(gd: Optional[Callable] = None, *, http=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """{platform: rows loaded, or the error}. Platforms without access are left out."""
    if gd is None:
        from database import get_database as gd
    if http is None:
        import requests as http
    from marketing import credentials
    now = now or datetime.utcnow()
    col = gd("email_automation")[credentials.COLLECTION]
    rep: Dict[str, Any] = {}
    for name, source in SOURCES.items():
        stored = (col.find_one({"_id": name}) or {}).get("secrets") or {}
        if not all(stored.get(k) for k in source["needs"]):
            continue
        cred: Dict[str, Any] = {}
        try:
            cred = credentials.secrets(name, gd)
            rows: List[Dict[str, Any]] = source["fetch"](cred, now, http, gd)
            panel_ads.store(gd("email_automation"), rows, now)
            credentials.mark(name, ok=True, gd=gd)
            rep[name] = len(rows)
        except Exception as e:
            rep[name] = hide_secrets(f"{str(e) or type(e).__name__}", cred)[:250]
            credentials.mark(name, ok=False, error=f"Panel ad results: {rep[name]}", gd=gd)
    return rep
