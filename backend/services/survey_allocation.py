"""
Survey allocation: which eligible survey a routed respondent is offered first (2026-10-19).

Before this, the router took the first eligible project by routingPriority / age.
On the first day with routing on (19 Oct), 9 of 18 routed people were sent to
surveys the client had already closed (quota full) and none completed.

Routed vendor traffic goes to the least-loaded study first (owner, 2026-12-17): the
study with the fewest entrants in the last 24 h, counted over all its supplier links,
then its least-used link. Before that the order was CPI x P(complete), which kept
sending everyone to one study. P(complete) still orders Panel members and ad traffic,
breaks ties, and is stored with each decision:

  P(complete)  last 48 h of client outcomes for the project, smoothed towards a
               prior (a quarter of the client's stated IR -- 46973 claims 80% and
               converts 7% -- or 10%), then narrowed to the
               respondent's segment (gender + age band) -- a project that keeps
               terminating men 18-24 stops getting them, without anyone writing
               that rule down. Entries still open after 60 min count as drop-outs.
  quota closed skipped altogether: recent returns (last 45 min) are quota-full with
               no complete, or 10+ returns in 48 h are 80%+ quota-full with no
               complete (21390 on 19 Oct: 18 returns, 18 quota-full).
  cell closed  the client closes quota cells one at a time, and other vendors fill
               them too: if the last 3 returns for this person's gender + age band
               were quota-full, the latest within 40 min, the project is skipped for
               this person. 40 min after the last quota-full one person goes through
               as a probe (never two at once); a complete or terminate reopens it.

Checked by replaying 12 days of real returns (20 Oct, 22,958 returns): the cell
rule takes quota-full sends avoided from 306 to 583 of 2,053, at 16 more of 878
completes turned away. A cross-study lookalike (how people like this one do on
the same client's other studies) and shorter memories (6-24 h) were tried in the
same replay and ranked no better -- worse on new studies -- so they are not used.

routingPriority still wins where set (lower = first); load orders within it.
Projects with no CPI get the median CPI of the other candidates.
The decision is stored on the traffic record as "allocation".

Switch (backend/.env):
  SURVEY_ALLOCATION   "score" (default) or "priority" (previous behaviour)
"""
import os
import time
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

STATS_HOURS = 48
RECENT_MINUTES = 45
STALE_MINUTES = 60
PROJECT_WEIGHT = 20   # pseudo-entries behind the prior
SEGMENT_WEIGHT = 8    # pseudo-entries behind the project rate
CLOSED_MIN_OVERQUOTA = 3
CLOSED_MIN_RETURNS_48H = 10
CLOSED_OQ_SHARE_48H = 0.8
CACHE_SECONDS = 120
CELL_RUN = 3
CELL_WINDOW_HOURS = 6
LOAD_HOURS = 24
PROBE_MINUTES = 40
RECENT_CACHE_SECONDS = 15

REACHED_CLIENT = ("COMPLETE", "TERMINATED", "OVERQUOTA", "SECURITY_TERM", "INCOMPLETE")

_CACHE: Dict[Tuple[str, ...], Tuple[float, Dict[str, Any]]] = {}


async def _by_date(pipeline: List[Dict[str, Any]], url_col) -> List[Dict[str, Any]]:
    """Run a url_parameters aggregate on the createdAt index. Left alone, Mongo picked
    status_1__id_-1 and read ~720k records (4 s per query), so the 5 s routing lookup timed
    out and diverted people were terminated (2026-12-19). If the hint is ever refused
    (index dropped, or a second index on the same key), run unhinted: slow beats failing."""
    try:
        return [row async for row in url_col.aggregate(pipeline, hint={"createdAt": -1})]
    except Exception:
        return [row async for row in url_col.aggregate(pipeline)]


def mode() -> str:
    return "priority" if os.getenv("SURVEY_ALLOCATION", "score").strip().lower() == "priority" else "score"


def _num(value: Any) -> Optional[float]:
    try:
        n = float(str(value).strip())
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def age_band(age: Optional[int]) -> str:
    if age is None:
        return "?"
    for top, label in ((24, "18-24"), (34, "25-34"), (44, "35-44"), (54, "45-54")):
        if age <= top:
            return label
    return "55+"


def segment_of(profile: Dict[str, Any], today: Optional[date] = None) -> str:
    profile = profile or {}
    gender = str(profile.get("gender") or "").lower()[:1] or "?"
    try:
        age = (today or date.today()).year - int(profile.get("birthday_year"))
    except (TypeError, ValueError):
        age = None
    return f"{gender}|{age_band(age)}"


def _empty() -> Dict[str, Any]:
    return {"completes": 0, "decided": 0, "overquota": 0, "recent_oq": 0, "recent_completes": 0, "segments": {}}


async def project_stats(url_col, survey_nos: List[str], now: Optional[datetime] = None) -> Dict[str, Dict[str, Any]]:
    """Per survey: completes / decided outcomes (48 h), recent quota-fulls, per-segment counts."""
    key = tuple(sorted(survey_nos))
    cached = _CACHE.get(key)
    if cached and cached[0] > time.time():
        return cached[1]
    now = now or datetime.utcnow()
    since, recent, stale = (now - timedelta(hours=STATS_HOURS), now - timedelta(minutes=RECENT_MINUTES),
                            now - timedelta(minutes=STALE_MINUTES))
    pipeline = [
        {"$match": {"params.pid": {"$in": list(key)}, "params.api": "false",
                    "createdAt": {"$gte": since}, "status": {"$in": list(REACHED_CLIENT)}}},
        {"$group": {"_id": {
            "pid": "$params.pid", "status": "$status",
            "g": {"$toLower": {"$substrCP": [{"$ifNull": [{"$toString": "$profilingData.gender"}, ""]}, 0, 1]}},
            "y": "$profilingData.birthday_year",
            "recent": {"$gte": ["$createdAt", recent]},
            "stale": {"$lt": ["$createdAt", stale]},
        }, "n": {"$sum": 1}}},
    ]
    out = {no: _empty() for no in key}
    today = now.date()
    for row in await _by_date(pipeline, url_col):
        k, n = row["_id"], row["n"]
        s = out.get(str(k.get("pid")))
        if s is None:
            continue
        status = k.get("status")
        if status == "INCOMPLETE" and not k.get("stale"):
            continue  # still in the survey
        if k.get("recent") and status == "OVERQUOTA":
            s["recent_oq"] += n
        if k.get("recent") and status == "COMPLETE":
            s["recent_completes"] += n
        if status == "OVERQUOTA":
            s["overquota"] += n
            continue  # a full quota says nothing about this person's chance
        seg = segment_of({"gender": k.get("g"), "birthday_year": k.get("y")}, today)
        seg_stats = s["segments"].setdefault(seg, [0, 0])
        s["decided"] += n
        seg_stats[1] += n
        if status == "COMPLETE":
            s["completes"] += n
            seg_stats[0] += n
    _CACHE[key] = (time.time() + CACHE_SECONDS, out)
    return out


def quota_closed(stats: Dict[str, Any]) -> bool:
    if stats["recent_oq"] >= CLOSED_MIN_OVERQUOTA and stats["recent_completes"] == 0:
        return True
    returns = stats["decided"] + stats["overquota"]
    return (stats["completes"] == 0 and returns >= CLOSED_MIN_RETURNS_48H
            and stats["overquota"] >= CLOSED_OQ_SHARE_48H * returns)


def cell_state(rows: List[Tuple[datetime, str]], now: datetime, run: int = CELL_RUN) -> str:
    """rows: (entered_at, status) for one gender/age cell, newest first. 'open', 'closed' or 'probe'."""
    returned = [(t, s) for t, s in rows if s in ("COMPLETE", "TERMINATED", "SECURITY_TERM", "OVERQUOTA")]
    if len(returned) < run or any(s != "OVERQUOTA" for _, s in returned[:run]):
        return "open"
    last_oq = returned[0][0]
    if now - last_oq < timedelta(minutes=PROBE_MINUTES):
        return "closed"
    probe_in_flight = any(s == "INCOMPLETE" and t > last_oq and now - t < timedelta(minutes=PROBE_MINUTES)
                          for t, s in rows)
    return "closed" if probe_in_flight else "probe"


async def recent_by_cell(url_col, survey_nos: List[str], now: Optional[datetime] = None):
    """{survey: {cell: [(entered_at, status), ...newest first]}} over the last 6 h (cached 15 s)."""
    key = ("cells",) + tuple(sorted(survey_nos))
    cached = _CACHE.get(key)
    if cached and cached[0] > time.time():
        return cached[1]
    now = now or datetime.utcnow()
    out: Dict[str, Dict[str, List[Tuple[datetime, str]]]] = {no: {} for no in survey_nos}
    cursor = url_col.find(
        {"params.pid": {"$in": list(survey_nos)}, "params.api": "false",
         "createdAt": {"$gte": now - timedelta(hours=CELL_WINDOW_HOURS)}, "status": {"$in": list(REACHED_CLIENT)}},
        {"params.pid": 1, "status": 1, "createdAt": 1, "profilingData.gender": 1, "profilingData.birthday_year": 1},
    ).sort("createdAt", -1).limit(3000)
    today = now.date()
    async for d in cursor:
        cells = out.get(str((d.get("params") or {}).get("pid")))
        if cells is not None:
            cells.setdefault(segment_of(d.get("profilingData") or {}, today), []).append((d["createdAt"], d.get("status")))
    _CACHE[key] = (time.time() + RECENT_CACHE_SECONDS, out)
    return out


async def recent_entrants(url_col, survey_nos: List[str], now: Optional[datetime] = None) -> Dict[str, int]:
    """People sent into each survey link over the last 24 h, whatever the outcome (cached 15 s)."""
    key = ("load",) + tuple(sorted(survey_nos))
    cached = _CACHE.get(key)
    if cached and cached[0] > time.time():
        return cached[1]
    now = now or datetime.utcnow()
    out = {no: 0 for no in survey_nos}
    for row in await _by_date([
        {"$match": {"params.pid": {"$in": list(survey_nos)}, "params.api": "false",
                    "createdAt": {"$gte": now - timedelta(hours=LOAD_HOURS)},
                    "assignedSurveyId": {"$type": "string"}, "status": {"$in": list(REACHED_CLIENT)}}},
        {"$group": {"_id": "$params.pid", "n": {"$sum": 1}}},
    ], url_col):
        out[str(row["_id"])] = row["n"]
    _CACHE[key] = (time.time() + RECENT_CACHE_SECONDS, out)
    return out


def prior_rate(project: Dict[str, Any]) -> float:
    ir = _num(project.get("clientIR"))
    return min(0.5, max(0.02, ir / 100.0 * 0.25)) if ir else 0.10


def score(project: Dict[str, Any], stats: Dict[str, Any], segment: str, cpi: float) -> Dict[str, Any]:
    prior = prior_rate(project)
    p_project = (stats["completes"] + PROJECT_WEIGHT * prior) / (stats["decided"] + PROJECT_WEIGHT)
    seg_c, seg_n = stats["segments"].get(segment, [0, 0])
    p_segment = (seg_c + SEGMENT_WEIGHT * p_project) / (seg_n + SEGMENT_WEIGHT)
    return {"surveyNo": str(project.get("surveyNo")), "cpi": round(cpi, 2), "pProject": round(p_project, 4),
            "pSegment": round(p_segment, 4), "value": round(cpi * p_segment, 4), "segment": segment,
            "completes48h": stats["completes"], "decided48h": stats["decided"], "segmentN": seg_n}


def _priority(project: Dict[str, Any]) -> int:
    try:
        return int(str(project.get("routingPriority")).strip())
    except (TypeError, ValueError):
        return 1000


async def rank(url_col, projects: List[Dict[str, Any]], profile: Dict[str, Any],
               objective: str = "balanced") -> List[Dict[str, Any]]:
    """Eligible projects best-first; quota-closed ones dropped. Each gets project["_alloc"].

    objective "balanced" (default): routingPriority, then fewest recent entrants.
    objective "conversion" (SurveyFieldwork Panel members, 2026-11-24, and ad traffic):
    P(complete) for this person's segment only -- no load, no routingPriority.
    project["_links"]: every supplier link of the same client study (default: just its own)."""
    if len(projects) == 0 or mode() == "priority":
        return projects
    now = datetime.utcnow()
    survey_nos = [str(p.get("surveyNo")) for p in projects]
    try:
        stats = await project_stats(url_col, survey_nos, now)
        cells = await recent_by_cell(url_col, survey_nos, now)
        links = {str(p.get("surveyNo")): p.get("_links") or [str(p.get("surveyNo"))] for p in projects}
        load = await recent_entrants(url_col, sorted({no for nos in links.values() for no in nos}), now)
    except Exception as err:  # never block a respondent over the scoring
        print(f"[warn] allocation stats failed, using priority order: {err}")
        return projects
    cpis = [c for c in (_num(p.get("cpi")) for p in projects) if c]
    fallback_cpi = median(cpis) if cpis else 1.0
    segment = segment_of(profile, now.date())
    ranked = []
    for p in projects:
        s = stats.get(str(p.get("surveyNo"))) or _empty()
        if quota_closed(s):
            print(f"[info] allocation: skipping {p.get('surveyNo')} -- quota closed at client "
                  f"({s['recent_oq']} quota-full in {RECENT_MINUTES} min, {s['overquota']}/{s['overquota'] + s['decided']} in 48 h, no completes)")
            continue
        cell = cell_state((cells.get(str(p.get("surveyNo"))) or {}).get(segment) or [], now)
        if cell == "closed":
            print(f"[info] allocation: skipping {p.get('surveyNo')} for {segment} -- that quota cell is full at client")
            continue
        p["_alloc"] = score(p, s, segment, _num(p.get("cpi")) or fallback_cpi)
        p["_alloc"]["cell"] = cell
        p["_alloc"]["objective"] = objective
        own = str(p.get("surveyNo"))
        p["_alloc"]["studyLoad24h"] = sum(load.get(no, 0) for no in links[own])
        p["_alloc"]["linkLoad24h"] = load.get(own, 0)
        ranked.append(p)
    if objective == "conversion":
        ranked.sort(key=lambda p: -p["_alloc"]["pSegment"])
    else:
        ranked.sort(key=lambda p: (_priority(p), p["_alloc"]["studyLoad24h"], p["_alloc"]["linkLoad24h"],
                                   -p["_alloc"]["pSegment"]))
    for i, p in enumerate(ranked):
        p["_alloc"]["rank"] = i + 1
        p["_alloc"]["of"] = len(ranked)
    return ranked
