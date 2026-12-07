"""Async client for the local kb-search service (localhost only, no auth)."""

import logging
import os
from typing import Any, Dict, Optional

import httpx
from fastapi import HTTPException

logger = logging.getLogger(__name__)

TIMEOUT_S = 30.0
UNAVAILABLE = "Knowledge base service unavailable"


def base_url() -> str:
    return (os.getenv("KB_SEARCH_URL") or "http://127.0.0.1:8765").rstrip("/")


def _unavailable() -> HTTPException:
    return HTTPException(status_code=503, detail=UNAVAILABLE)


async def get_json(path: str, params: Optional[Dict[str, Any]] = None,
                   passthrough_404: bool = False) -> Any:
    """GET kb-search `path`. Connection errors, timeouts and 5xx -> 503.
    A 404 is passed through as 404 when `passthrough_404`."""
    clean = {k: v for k, v in (params or {}).items() if v not in (None, "", [])}
    try:
        async with httpx.AsyncClient(base_url=base_url(), timeout=TIMEOUT_S) as client:
            resp = await client.get(path, params=clean)
    except httpx.HTTPError as e:
        logger.warning("kb-search %s failed: %s", path, type(e).__name__)
        raise _unavailable()
    if resp.status_code == 404 and passthrough_404:
        detail = "Document not found"
        try:
            detail = resp.json().get("detail") or detail
        except Exception:
            pass
        raise HTTPException(status_code=404, detail=detail)
    if resp.status_code >= 400:
        logger.warning("kb-search %s returned %s", path, resp.status_code)
        raise _unavailable()
    try:
        return resp.json()
    except ValueError:
        raise _unavailable()


async def search(params: Dict[str, Any]) -> Dict[str, Any]:
    data = await get_json("/search", params)
    if not isinstance(data, dict):
        return {"results": []}
    data.setdefault("results", [])
    return data
