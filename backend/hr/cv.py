"""The stored CV format: cleans the model's answer and works out experience, gaps and CTC by rule (owner, 2027-01-01).

profile = {
  headline, summary, city, state, country, level,
  work: [{company, title, type, city, start, end, current, duties[], achievements[], tools[], months}],
  education: [{level, degree, subject, institution, start, end, marks, marks_percent}],
  skills[] (all, standard names), skill_groups{research, tools, programming, business, soft},
  projects: [{name, about, tools[], link, date}], certifications: [{name, issuer, date}],
  languages: [{language, level}], awards[], publications[], leadership[],
  current_ctc, expected_ctc (as written), current_ctc_lpa, expected_ctc_lpa, notice_period, notice_days, available_from, relocation, work_mode,
  current_title, current_company, past_companies[], experience_years, internship_months, average_stay_months, gaps[], unverified[]
}
Dates are "YYYY-MM", or "YYYY" when the CV gives no month."""
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

WORK_TYPES = ["full-time", "part-time", "internship", "freelance", "contract"]
LEVELS = ["PhD", "Master's", "Bachelor's", "Diploma", "12th", "10th", "Other"]
GROUPS = ["research", "tools", "programming", "business", "soft"]
TEXT = ["headline", "summary", "city", "state", "country", "current_ctc", "expected_ctc", "notice_period", "available_from", "relocation", "work_mode"]
LISTS = ["awards", "publications", "leadership"]

_SAME = {   # one name per skill, so one search finds everyone
    "excel": ["ms excel", "microsoft excel", "advanced excel", "advanced ms excel", "advanced microsoft excel", "ms-excel", "excel (advanced)", "microsoft excel (advanced)"],
    "power bi": ["powerbi", "microsoft power bi", "ms power bi", "power-bi"], "sql": ["structured query language", "sql queries"],
    "powerpoint": ["ms powerpoint", "microsoft powerpoint", "ms-powerpoint", "power point"], "word": ["ms word", "microsoft word", "ms-word"],
    "microsoft office": ["ms office", "ms-office", "microsoft office suite", "ms office suite"], "python": ["python programming", "core python", "python 3"],
    "spss": ["ibm spss", "spss statistics", "ibm spss statistics"], "r": ["r programming", "r language", "r studio", "rstudio"],
    "google sheets": ["google sheet", "gsheets"], "javascript": ["java script", "js"], "mysql": ["my sql"], "postgresql": ["postgres"],
    "data visualisation": ["data visualization", "data visualizations"], "communication": ["communication skills", "effective communication"],
    "machine learning": ["ml"], "tableau": ["tableau desktop"], "crm": ["crm tools", "crm software"],
}
_ALIAS = {a: k for k, v in _SAME.items() for a in v}
_SHOW = {"sql": "SQL", "spss": "SPSS", "r": "R", "mysql": "MySQL", "postgresql": "PostgreSQL", "javascript": "JavaScript", "power bi": "Power BI",
         "powerpoint": "PowerPoint", "crm": "CRM", "google sheets": "Google Sheets", "microsoft office": "Microsoft Office"}


def skill(s: str) -> str:
    s = re.sub(r"\s+", " ", str(s)).strip(" .,;:-•")
    k = _ALIAS.get(s.lower(), s.lower())
    return _SHOW.get(k) or (k.capitalize() if k in _SAME else s)


def unique(items: List[str]) -> List[str]:
    seen, out = set(), []
    for x in items:
        if x and x.lower() not in seen:
            seen.add(x.lower())
            out.append(x)
    return out


def txt(v: Any, limit: int = 300) -> Optional[str]:
    v = re.sub(r"\s+", " ", str(v if v is not None else "")).strip()
    return v[:limit] if v and v.lower() not in ("null", "none", "n/a", "na", "not stated", "not mentioned", "-") else None


def texts(v: Any, n: int, limit: int = 300) -> List[str]:
    return [x for x in (txt(i, limit) for i in (v if isinstance(v, list) else [])[:n]) if x]


def when(v: Any) -> Optional[str]:
    m = re.fullmatch(r"(19[5-9]\d|20[0-4]\d)(?:-(0[1-9]|1[0-2]))?(?:-\d\d)?", str(v or "").strip())
    return (m.group(1) + (f"-{m.group(2)}" if m.group(2) else "")) if m else None


def _n(d: str) -> int:
    return int(d[:4]) * 12 + (int(d[5:7]) - 1 if len(d) > 4 else 0)


def span(w: Dict[str, Any], today: datetime) -> Optional[Tuple[int, int]]:
    """Months [from, to) of one job. Year-only dates count whole years between them, and half a year inside one year."""
    a, b = w.get("start"), w.get("end")
    now = today.year * 12 + today.month
    if not a or not (b or w.get("current")):
        return None
    lo = _n(a)
    if w.get("current") and not b:
        hi = now
    elif len(b) > 4:
        hi = _n(b) + 1
    else:
        hi = _n(b) if b[:4] != a[:4] else _n(b) + 6
    return (lo, min(hi, now)) if min(hi, now) > lo else None


def merged(spans: List[Tuple[int, int]]) -> List[List[int]]:
    out: List[List[int]] = []
    for lo, hi in sorted(spans):
        if out and lo <= out[-1][1]:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return out


def _ym(n: int) -> str:
    return f"{n // 12}-{n % 12 + 1:02d}"


def lpa(v: Optional[str]) -> Optional[float]:
    """"6 LPA", "Rs 6,00,000", "50k per month" -> lakh rupees a year. None when it is not clearly rupees or not one figure."""
    s = (v or "").lower().replace(",", "")
    if not s or re.search(r"\$|usd|€|eur|£|gbp|aed|sgd|aud", s):
        return None
    nums = re.findall(r"\d+(?:\.\d+)?", s)
    if not nums:
        return None
    x = float(nums[-1])                     # of a range, the upper figure
    month = bool(re.search(r"month|p\.?m\b|/m\b", s))
    if re.search(r"lpa|lakh|lac|\d\s*l\b", s):
        y = x
    elif re.search(r"\d\s*(k\b|thousand)", s):
        y = x / 100
    elif x >= 1000:
        y = x / 100000
    else:
        return None
    y = y * 12 if month else y
    return round(y, 2) if 0.3 <= y <= 300 else None


def notice(v: Optional[str]) -> Optional[int]:
    s = (v or "").lower()
    if not s:
        return None
    m = re.search(r"(\d+)\s*(?:-|to)?\s*(\d+)?\s*(day|week|month)", s)
    if m:
        return int(m.group(2) or m.group(1)) * {"day": 1, "week": 7, "month": 30}[m.group(3)]
    return 0 if re.search(r"immediate|no notice|nil|serving.*complete", s) else None


def clean_work(rows: Any) -> List[Dict[str, Any]]:
    out = []
    for w in (rows if isinstance(rows, list) else [])[:15]:
        if not isinstance(w, dict) or not (txt(w.get("company")) or txt(w.get("title"))):
            continue
        a, b, cur = when(w.get("start")), when(w.get("end")), bool(w.get("current"))
        if a and b and _n(b) < _n(a):
            b = None
        kind = str(w.get("type") or "").lower()
        if re.search(r"\bintern(ship)?\b", str(w.get("title") or ""), re.I):
            kind = "internship"
        out.append({"company": txt(w.get("company"), 120), "title": txt(w.get("title"), 120), "type": kind if kind in WORK_TYPES else "full-time",
                    "city": txt(w.get("city"), 60), "start": a, "end": None if cur else b, "current": cur,
                    "duties": texts(w.get("duties"), 6), "achievements": texts(w.get("achievements"), 6), "tools": unique([skill(x) for x in texts(w.get("tools"), 12, 60)])})
    return sorted(out, key=lambda w: (w["current"], w["end"] or w["start"] or "", w["start"] or ""), reverse=True)


def clean_education(rows: Any) -> List[Dict[str, Any]]:
    out = []
    for e in (rows if isinstance(rows, list) else [])[:8]:
        if not isinstance(e, dict) or not (txt(e.get("degree")) or txt(e.get("institution"))):
            continue
        pc = e.get("marks_percent")
        out.append({"level": e.get("level") if e.get("level") in LEVELS else "Other", "degree": txt(e.get("degree"), 120), "subject": txt(e.get("subject"), 120),
                    "institution": txt(e.get("institution"), 160), "start": when(e.get("start")), "end": when(e.get("end")), "marks": txt(e.get("marks"), 40),
                    "marks_percent": round(float(pc), 1) if isinstance(pc, (int, float)) and not isinstance(pc, bool) and 0 < pc <= 100 else None})
    return sorted(out, key=lambda e: LEVELS.index(e["level"]))


def derive(p: Dict[str, Any], applied: datetime, edited=()) -> Dict[str, Any]:
    """Everything that follows from the rows. Run again after a person edits them."""
    work, edu = p.get("work") or [], p.get("education") or []
    jobs, interns = [], []
    for w in work:
        s = span(w, applied)
        w["months"] = s[1] - s[0] if s else None
        if s:
            (interns if w["type"] == "internship" else jobs).append(s)
    real = [w for w in work if w["type"] != "internship"]
    spells = merged(jobs)
    total = sum(b - a for a, b in spells)
    out: Dict[str, Any] = {"internship_months": sum(b - a for a, b in merged(interns)) or None,
                           "gaps": [{"from": _ym(a[1]), "to": _ym(b[0]), "months": b[0] - a[1]} for a, b in zip(spells, spells[1:]) if b[0] - a[1] >= 6],
                           "average_stay_months": round(sum(b - a for a, b in jobs) / len(jobs)) if jobs else None}
    if "experience_years" not in edited:
        said = p.get("stated_years")
        out["experience_years"] = round(total / 12, 1) if jobs else said if said is not None else None if real or not (work or edu) else 0
    now = next((w for w in real if w["current"]), None) or next((w for w in work if w["current"]), None)
    last = now or (real or work or [{}])[0]
    for k, src in (("current_title", "title"), ("current_company", "company")):
        if k not in edited:
            out[k] = last.get(src)
    out["working_now"] = bool(now)
    out["past_companies"] = unique([w["company"] for w in work if w is not now and w["company"] and w["company"] != (now or {}).get("company")])
    exp = {**p, **out}.get("experience_years")
    studying = any((e["end"] or "") > applied.strftime("%Y-%m") or (e["start"] and not e["end"]) for e in edu if e["level"] not in ("10th", "12th"))
    out["level"] = None if exp is None else ("Student" if studying else "Fresher") if exp < 0.5 else "Junior" if exp < 3 else "Mid" if exp < 8 else "Senior"
    out["highest_degree"] = edu[0]["level"] if edu else None
    for k in ("current_ctc", "expected_ctc"):
        out[f"{k}_lpa"] = lpa(p.get(k))
    out["notice_days"] = notice(p.get("notice_period"))
    return out


def unverified(p: Dict[str, Any], source: str) -> List[str]:
    """Companies, institutions and CTC that are not in the CV or mail: shown to a person, never silently trusted."""
    hay = re.sub(r"[^a-z0-9]", "", source.lower())
    out = []
    for v in [w["company"] for w in p.get("work") or []] + [e["institution"] for e in p.get("education") or []] + [p.get("current_ctc"), p.get("expected_ctc")]:
        ws = [x for x in re.findall(r"[a-z0-9]+", (v or "").lower()) if len(x) > 2 or x.isdigit()]
        if ws and sum(x in hay for x in ws) < len(ws) * 0.6:
            out.append(v)
    return unique(out)


def clean(data: Dict[str, Any], old: Dict[str, Any], edited, applied: datetime, source: str) -> Dict[str, Any]:
    """Model answer -> stored profile. A field a person edited keeps its value."""
    new: Dict[str, Any] = {k: txt(data.get(k), 1000 if k == "summary" else 200) for k in TEXT}
    new["work"], new["education"] = clean_work(data.get("work")), clean_education(data.get("education"))
    groups = data.get("skills") if isinstance(data.get("skills"), dict) else {}
    new["skill_groups"] = {g: unique([skill(x) for x in texts(groups.get(g), 20, 60)]) for g in GROUPS}
    new["skills"] = unique([s for g in GROUPS for s in new["skill_groups"][g]])
    rows = lambda k, n: [r for r in (data.get(k) if isinstance(data.get(k), list) else [])[:n] if isinstance(r, dict)]
    new["projects"] = [{"name": txt(r.get("name"), 160), "about": txt(r.get("about"), 400), "tools": unique([skill(x) for x in texts(r.get("tools"), 10, 60)]),
                        "link": r["link"] if re.match(r"https?://\S+$", str(r.get("link") or "")) else None, "date": when(r.get("date"))} for r in rows("projects", 10) if txt(r.get("name"))]
    new["certifications"] = [{"name": txt(r.get("name"), 160), "issuer": txt(r.get("issuer"), 120), "date": when(r.get("date"))} for r in rows("certifications", 15) if txt(r.get("name"))]
    new["languages"] = [{"language": txt(r.get("language"), 40), "level": txt(r.get("level"), 40)} for r in rows("languages", 10) if txt(r.get("language"))]
    for k in LISTS:
        new[k] = texts(data.get(k), 8)
    y = data.get("stated_years")
    new["stated_years"] = y if isinstance(y, (int, float)) and not isinstance(y, bool) and 0 <= y <= 60 else None
    for k in edited:
        if k in old:
            new[k] = old[k]
            if k == "skills":
                new["skill_groups"] = {}
    new.update(derive(new, applied, edited))
    new["unverified"] = unverified(new, source)
    return new
