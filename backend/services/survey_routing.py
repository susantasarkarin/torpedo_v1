"""
Survey qualification & routing engine (project / adhoc traffic).

  Traffic -> landing page (qualification questions; PII for Paid Ads)
          -> qualification check per project
          -> country check (Cloudflare IP country decides)
          -> eligible live projects in priority order
          -> survey attempt 1 .. ROUTING_MAX_ATTEMPTS (default 3)

Kept separate from SFW scoring (services/respondent_quality.py):
  qualification -> which surveys can this person enter?
  SFW-B         -> is this person behaving suspiciously?
  router        -> which eligible survey next?

Re-routing rules (after the client's redirect):
  COMPLETE                 stop
  TERMINATED / OVERQUOTA   next eligible survey, until attempts run out
  SECURITY_TERMINATED      stop (client fraud/quality terminate: /surveyterminate?...&type=security)
  SFW_BLOCKED              never routed

Project fields (email_automation.projects), all optional; absent = today's behaviour:
  qualification: {enabled, ageMin, ageMax, genders[], employment[], occupation[],
                  bank: [{id, qualifying[]}],          questions from the shared question bank
                  custom: [{id, text, options[], qualifying[]}]}   (legacy inline questions)
  ageRanges: [{min, max}]  any of these age ranges (ageMin / ageMax: one range, older projects)
  panelQuestions: [{id, qualifying[]}]   SurveyFieldwork Panel profiling questions, by answer
                  code -- see services/panel_questions.py
  states[], cities[], zipPrefixes[], childrenMin/Max, childAgeMin/Max
                  targeting profile -- see services/respondent_profile.py
  routingEnabled: bool     may receive routed respondents (default on; false = never)
  routingPriority: int     lower = offered first

Question bank (email_automation.qualification_questions): reusable study questions
  {_id: "q_<id>", text, options[], active, createdAt, createdBy}. Create once, use in any
  project. Archived questions stay evaluable for projects that already use them.

Entry tracking (url_parameters.entryType): pid_link (panel / vendor link to one project),
  router_link (no pid), rerouted_prescreen, rerouted_country, rerouted_after_terminated /
  rerouted_after_overquota.

Switches (backend/.env):
  SURVEY_ROUTING_ENABLED   router links + re-routing after terminate / quota (default off)
  COUNTRY_ROUTING_ENABLED  IP country must match the project's country (default off)
  IP_DUPLICATE_CHECK       one entry per IP address per study (default on)
  REPEAT_COMPLETE_CHECK    a device + date of birth that completed a study may not enter it
                           again (default on)
  ROUTING_MAX_ATTEMPTS     surveys one respondent may be offered (default 3); our own
                           (api=false) studies use adhoc_max_attempts() instead
"""
import os
import re
import time
from datetime import date, datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from bson import ObjectId

from services import panel_questions, respondent_profile

# Fixed, reusable qualification questions. Age and gender come from the date of
# birth / gender the landing page already asks; these are the extra ones.
QUESTION_LIBRARY: List[Dict[str, Any]] = [
    {
        "id": "employment",
        "text": "Which best describes your current employment status?",
        "options": [
            {"value": "employed_full_time", "label": "Employed full-time"},
            {"value": "employed_part_time", "label": "Employed part-time"},
            {"value": "self_employed", "label": "Self-employed"},
            {"value": "unemployed", "label": "Not currently employed"},
            {"value": "student", "label": "Student"},
            {"value": "homemaker", "label": "Homemaker"},
            {"value": "retired", "label": "Retired"},
        ],
    },
    {
        "id": "occupation",
        "text": "Which industry do you mainly work in?",
        "options": [
            {"value": "healthcare", "label": "Healthcare"},
            {"value": "hospitality", "label": "Hospitality / food service"},
            {"value": "retail", "label": "Retail"},
            {"value": "security", "label": "Security"},
            {"value": "transport_logistics", "label": "Transport / logistics"},
            {"value": "manufacturing", "label": "Manufacturing"},
            {"value": "emergency_services", "label": "Emergency services"},
            {"value": "education", "label": "Education"},
            {"value": "it_technology", "label": "IT / technology"},
            {"value": "finance", "label": "Banking / finance"},
            {"value": "government", "label": "Government / public sector"},
            {"value": "construction", "label": "Construction"},
            {"value": "agriculture", "label": "Agriculture"},
            {"value": "other", "label": "Other"},
            {"value": "not_working", "label": "I don't work"},
        ],
    },
]
_LIBRARY = {q["id"]: q for q in QUESTION_LIBRARY}
# Owner, 2026-12-17: what a project accepts while it has no age / gender criteria of its own.
DEFAULT_AGE_RANGE = (18, 99)
DEFAULT_GENDERS = ("m", "f")
PANEL_GENDER_ID = "CORE_03"
PANEL_GENDER_CODES = {"1": "m", "2": "f"}
_CUSTOM_ID = re.compile(r"^q_[A-Za-z0-9_]{3,40}$")

PII_CONSENT_VERSION = "2026-10-03b"
# Two separate purposes, two separate ticks (DPDP: consent must be specific and freely given).
VERIFY_CONSENT_TEXT = (
    "I agree that SurveyFieldwork may use my name, email and phone number to verify my "
    "participation in this survey and to contact me about it."
)
PANEL_CONSENT_TEXT = (
    "Optional: I'd like to join the SurveyFieldwork panel and be invited to future paid surveys. "
    "I can unsubscribe or ask for my data to be deleted at any time."
)
PII_CONSENT_TEXT = VERIFY_CONSENT_TEXT  # kept for callers of the old single-consent name


def _truthy(value: Optional[str]) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def routing_enabled() -> bool:
    return _truthy(os.getenv("SURVEY_ROUTING_ENABLED"))


def country_routing_enabled() -> bool:
    return _truthy(os.getenv("COUNTRY_ROUTING_ENABLED"))


def panel_projects_first(params: Dict[str, Any]) -> bool:
    """SurveyFieldwork Panel members are offered our own projects (2026-10-21). Since
    CPX / Cint ended (2026-12-19) those are the only surveys they get; `params` is
    kept for callers."""
    return routing_enabled() and str(os.getenv("PANEL_PROJECTS_FIRST", "true")).strip().lower() not in {"0", "false", "no", "off"}


def panel_vendor_id() -> str:
    """SurveyFieldwork Panel's vendor id. Panel members enter only through its links (2026-12-24)."""
    return str(os.getenv("SFW_PANEL_VENDOR_ID", "2656")).strip()


def panel_step_by_step(record: Dict[str, Any]) -> bool:
    """SurveyFieldwork Panel members take one step per click (owner, 2026-11-29):
    profile questions, then one of our Operations studies per click while any fits,
    and after every survey result they go back to the survey wall -- no automatic
    jump to the next study. PANEL_STEP_BY_STEP=false lets routing chain to the next study."""
    if str(os.getenv("PANEL_STEP_BY_STEP", "true")).strip().lower() in {"0", "false", "no", "off"}:
        return False
    pid = str(record.get("panelId") or (record.get("params") or {}).get("panel") or "").strip()
    return bool(pid) and not pid.startswith(("[", "{", "%"))


def max_attempts() -> int:
    try:
        return max(1, int(os.getenv("ROUTING_MAX_ATTEMPTS", "3")))
    except ValueError:
        return 3


def adhoc_max_attempts() -> int:
    return 20


def privacy_policy_url() -> str:
    return os.getenv("SFW_PRIVACY_POLICY_URL", "https://surveyfieldwork.com/privacy-policy")


def norm_country(value: Any) -> str:
    value = str(value or "").strip().upper()
    return "UK" if value == "GB" else value


def _str_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(v).strip() for v in value if str(v).strip()]


def _int_or_none(value: Any) -> Optional[int]:
    try:
        return int(str(value).strip()) if str(value).strip() else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Question bank
# ---------------------------------------------------------------------------

_BANK_CACHE: Dict[str, Any] = {"until": 0.0, "bank": {}}


def new_question_id() -> str:
    return f"q_{ObjectId()}"


def clean_bank_question(raw: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    raw = raw if isinstance(raw, dict) else {}
    text = str(raw.get("text") or "").strip()
    options = []
    for o in raw.get("options") or []:
        o = str(o).strip()[:120]
        if o and o not in options:
            options.append(o)
    if not text:
        return None, "Question text is required"
    if len(options) < 2:
        return None, "Give at least two answer options"
    return {"text": text[:300], "options": options[:20]}, ""


async def load_bank(projects_db, force: bool = False) -> Dict[str, Dict[str, Any]]:
    """All bank questions (incl. archived) by id, cached 60 s."""
    if not force and _BANK_CACHE["until"] > time.time():
        return _BANK_CACHE["bank"]
    docs = await projects_db["qualification_questions"].find({}).to_list(length=1000)
    bank = {str(d["_id"]): {"id": str(d["_id"]), "text": d.get("text", ""), "options": d.get("options") or [],
                            "active": d.get("active", True)} for d in docs}
    _BANK_CACHE.update(until=time.time() + 60, bank=bank)
    return bank


def invalidate_bank() -> None:
    _BANK_CACHE["until"] = 0.0


# ---------------------------------------------------------------------------
# Qualification
# ---------------------------------------------------------------------------

def project_qualification(project: Optional[Dict[str, Any]], bank: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Normalised qualification config; defensive because projects are free-form documents.
    Bank references are resolved to {id, text, options, qualifying} like inline questions.
    """
    raw = (project or {}).get("qualification") or {}
    if not isinstance(raw, dict):
        raw = {}
    custom = []
    for ref in raw.get("bank") or []:
        if not isinstance(ref, dict):
            continue
        question = (bank or {}).get(str(ref.get("id") or ""))
        if not question:
            continue  # unknown id: ignored rather than failing everyone
        qualifying = [o for o in _str_list(ref.get("qualifying")) if o in question["options"]]
        if qualifying:
            custom.append({"id": question["id"], "text": question["text"],
                           "options": list(question["options"]), "qualifying": qualifying})
    for q in raw.get("custom") or []:
        if not isinstance(q, dict):
            continue
        qid, text = str(q.get("id") or ""), str(q.get("text") or "").strip()
        options = _str_list(q.get("options"))
        qualifying = [o for o in _str_list(q.get("qualifying")) if o in options]
        if _CUSTOM_ID.match(qid) and text and options and qualifying:
            custom.append({"id": qid, "text": text[:300], "options": options[:20], "qualifying": qualifying})
    ranges = []
    for r in raw.get("ageRanges") or []:
        if isinstance(r, dict):
            lo, hi = _int_or_none(r.get("min")), _int_or_none(r.get("max"))
            if lo is not None or hi is not None:
                ranges.append((lo, hi))
    if not ranges and (_int_or_none(raw.get("ageMin")) is not None or _int_or_none(raw.get("ageMax")) is not None):
        ranges.append((_int_or_none(raw.get("ageMin")), _int_or_none(raw.get("ageMax"))))
    panel_qs = panel_questions.criteria(raw.get("panelQuestions"))
    genders = [g for g in _str_list(raw.get("genders")) if g in ("m", "f", "o")]
    # The panel's gender question (CORE_03) is the Gender criterion: one question, asked once.
    for q in [q for q in panel_qs if q["id"] == PANEL_GENDER_ID]:
        panel_qs.remove(q)
        picked = [PANEL_GENDER_CODES[c] for c in q["qualifying"] if c in PANEL_GENDER_CODES]
        genders = [g for g in picked if not genders or g in genders] or genders
    return {
        "enabled": bool(raw.get("enabled")),
        "ageMin": _int_or_none(raw.get("ageMin")),
        "ageMax": _int_or_none(raw.get("ageMax")),
        "ageRanges": ranges,
        "panelQuestions": panel_qs,
        "genders": genders,
        "employment": [v for v in _str_list(raw.get("employment"))
                       if v in {o["value"] for o in _LIBRARY["employment"]["options"]}],
        "occupation": [v for v in _str_list(raw.get("occupation"))
                       if v in {o["value"] for o in _LIBRARY["occupation"]["options"]}],
        "custom": custom,
        **respondent_profile.criteria(raw),
    }


def is_study_question(qid: Any) -> bool:
    """Employment / industry library question or a question-bank / custom q_* question."""
    return str(qid) in _LIBRARY or bool(_CUSTOM_ID.match(str(qid)))


def questions_for(projects: List[Dict[str, Any]], bank: Optional[Dict[str, Any]] = None,
                  limit: int = 16, known: Optional[Dict[str, Any]] = None, country: str = "",
                  known_answers: Optional[Dict[str, Any]] = None,
                  answered: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Landing-page questions the given projects' enabled criteria need (deduplicated).
    Targeting-profile questions (state, city, PIN, children) only for what
    `known` (a panel member's profile) does not already hold; panel questions only
    those `known_answers` (the member's panel answers) does not; study questions only
    those `answered` (a panel member's remembered landing answers) does not."""
    out, seen, crits = [], set(), []
    seen.update(k for k, v in (answered or {}).items() if v)
    for project in projects:
        qual = project_qualification(project, bank)
        if not qual["enabled"]:
            continue
        crits.append(qual)
        for lib_id in ("employment", "occupation"):
            if qual[lib_id] and lib_id not in seen:
                seen.add(lib_id)
                out.append({"id": lib_id, "text": _LIBRARY[lib_id]["text"], "options": _LIBRARY[lib_id]["options"]})
        for q in qual["custom"]:
            if q["id"] not in seen:
                seen.add(q["id"])
                out.append({"id": q["id"], "text": q["text"],
                            "options": [{"value": o, "label": o} for o in q["options"]]})
    out += respondent_profile.questions(crits, known or {}, country)
    out += panel_questions.questions([c["panelQuestions"] for c in crits], known_answers or {}, country)
    return out[:limit]


def entry_steps(projects: List[Dict[str, Any]], bank: Optional[Dict[str, Any]] = None,
                paid: bool = False) -> List[str]:
    """The landing page's own question pages these projects need, in page order. A question
    is asked only where one of the projects' Qualifications sets it, except:
      dob                   always -- under-18s are never sent to a survey
      state, city, gender   ad traffic: the base profile every ad visitor gives (2026-12-05)"""
    need = {"dob"} | ({"state", "city", "gender"} if paid else set())
    for project in projects:
        qual = project_qualification(project, bank)
        if qual["enabled"]:
            need |= {step for step, key in (("state", "states"), ("city", "cities"),
                                            ("postal", "zipPrefixes"), ("gender", "genders")) if qual[key]}
    return [step for step in ("dob", "state", "city", "postal", "gender") if step in need]


def needs_profile(projects: List[Dict[str, Any]], bank: Optional[Dict[str, Any]] = None) -> bool:
    """True when any of these projects screens on age or gender -- the landing
    page then asks date of birth and gender. It stopped asking everyone
    (2026-10-13), which left age/gender criteria impossible to meet: every
    entry would fail as "age_missing"."""
    for project in projects:
        qual = project_qualification(project, bank)
        if qual["enabled"] and (qual["ageRanges"] or qual["genders"]):
            return True
    return False


def age_on(profile: Dict[str, Any], today: Optional[date] = None) -> Optional[int]:
    try:
        born = date(int(profile.get("birthday_year")), int(profile.get("birthday_month")),
                    int(profile.get("birthday_day")))
    except (TypeError, ValueError):
        return None
    today = today or date.today()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def evaluate(project: Dict[str, Any], answers: Dict[str, Any], profile: Dict[str, Any],
             bank: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[str]]:
    """(qualifies, reasons it failed). Without its own age / gender criteria a project takes
    18-99, male and female; an unknown age or gender only fails criteria a project has set."""
    qual = project_qualification(project, bank)
    answers = answers or {}
    reasons = []
    if not (qual["enabled"] and qual["ageRanges"]):
        age = age_on(profile or {})
        if age is not None and not DEFAULT_AGE_RANGE[0] <= age <= DEFAULT_AGE_RANGE[1]:
            reasons.append("age")
    if not (qual["enabled"] and qual["genders"]):
        gender = str((profile or {}).get("gender") or "").lower()[:1]
        if gender and gender not in DEFAULT_GENDERS:
            reasons.append("gender")
    if not qual["enabled"]:
        return not reasons, reasons
    if qual["ageRanges"]:
        age = age_on(profile or {})
        if age is None:
            reasons.append("age_missing")
        elif not any((lo is None or age >= lo) and (hi is None or age <= hi) for lo, hi in qual["ageRanges"]):
            reasons.append("age")
    if qual["genders"]:
        gender = str((profile or {}).get("gender") or "").lower()[:1]
        if gender not in qual["genders"]:
            reasons.append("gender")
    for lib_id in ("employment", "occupation"):
        if qual[lib_id]:
            answer = str(answers.get(lib_id) or "")
            if not answer:
                reasons.append(f"{lib_id}_missing")
            elif answer not in qual[lib_id]:
                reasons.append(lib_id)
    for q in qual["custom"]:
        answer = str(answers.get(q["id"]) or "")
        if not answer:
            reasons.append(f"{q['id']}_missing")
        elif answer not in q["qualifying"]:
            reasons.append(q["id"])
    reasons += respondent_profile.reasons(qual, profile or {})
    if qual["panelQuestions"]:
        # the panel profile's answers first, then what the landing page asked
        given = {**panel_questions.landing_answers(answers), **((profile or {}).get("panelAnswers") or {})}
        reasons += panel_questions.reasons(qual["panelQuestions"], given)
    return not reasons, reasons


def clean_answers(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    for key, value in list(raw.items())[:30]:
        key = str(key)
        if key in _LIBRARY or _CUSTOM_ID.match(key):
            out[key] = str(value or "").strip()[:200]
    out.update(respondent_profile.clean_answers(raw))  # p_* targeting answers
    out.update(panel_questions.clean_answers(raw))     # pq_* panel questions
    return out


# ---------------------------------------------------------------------------
# Paid Ads PII
# ---------------------------------------------------------------------------

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")
_PHONE = re.compile(r"^\+?[0-9 ()-]{7,20}$")


def is_paid_ads(vendor: Optional[Dict[str, Any]], traffic_source: Optional[str]) -> bool:
    from services.ad_tracking import is_ad_platform
    if vendor and str(vendor.get("vendorType") or "").strip().lower() == "paid ads":
        return True
    return is_ad_platform(traffic_source)


def clean_pii(raw: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    (pii fields to store, error). Name, email, phone and the verification consent are
    required; joining the panel is a separate, optional consent. Only panel joiners get
    `email` (which the daily panelist-lead promotion turns into a panel invite);
    everyone's address is kept as `contactEmail` for verification.
    """
    raw = raw if isinstance(raw, dict) else {}
    first = str(raw.get("firstName") or "").strip()[:80]
    last = str(raw.get("lastName") or "").strip()[:80]
    email = str(raw.get("email") or "").strip().lower()[:254]
    phone = str(raw.get("phone") or "").strip()[:20]
    if not first or not last:
        return None, "Please enter your first and last name."
    if not _EMAIL.match(email):
        return None, "Please enter a valid email address."
    if not _PHONE.match(phone):
        return None, "Please enter a valid phone number."
    if raw.get("verifyConsent") is not True and raw.get("consent") is not True:
        return None, "Please agree to the use of your details for verification to continue."
    now = datetime.utcnow()
    joins_panel = raw.get("panelConsent") is True
    fields = {
        "firstName": first, "lastName": last, "contactEmail": email, "phone": phone,
        "verifyConsent": {"given": True, "at": now, "version": PII_CONSENT_VERSION,
                          "text": VERIFY_CONSENT_TEXT, "policyUrl": privacy_policy_url()},
        "panelConsent": {"given": joins_panel, "at": now, "version": PII_CONSENT_VERSION,
                         "text": PANEL_CONSENT_TEXT, "policyUrl": privacy_policy_url()},
    }
    if joins_panel:
        fields["email"] = email  # picked up by the daily panelist-lead promotion (double opt-in invite)
    return fields, ""


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

_FULL_CACHE: Dict[str, Tuple[float, bool]] = {}


async def is_full(url_col, project: Dict[str, Any]) -> bool:
    """Project has reached totalCompletesRequired (cached 60 s)."""
    target = _int_or_none(project.get("totalCompletesRequired"))
    survey_no = str(project.get("surveyNo") or "")
    if not target or not survey_no:
        return False
    cached = _FULL_CACHE.get(survey_no)
    if cached and cached[0] > time.time():
        return cached[1]
    completes = await url_col.count_documents(
        {"params.pid": survey_no, "params.api": "false", "status": "COMPLETE"}, limit=target)
    full = completes >= target
    _FULL_CACHE[survey_no] = (time.time() + 60, full)
    return full


async def routable_projects(projects_col, country: str, same_country_any_live: bool = False) -> List[Dict[str, Any]]:
    """Live, routing-enabled projects with a live link for this country, in priority order.
    The country must match exactly: no country on either side = no match.
    same_country_any_live: every live project, routing switch or not -- where traffic for a closed project goes (2026-12-03)."""
    query: Dict[str, Any] = {"is_deleted": {"$ne": True}}
    if not same_country_any_live:
        # on unless switched off: older and imported projects have no routingEnabled field (2026-11-28)
        query["routingEnabled"] = {"$ne": False}
    # Live links only, in the query: with 500+ links in all, a 500-row read left the newest
    # live links (SFW Panel / Ad Traffic twins) out of routing (found 2026-12-25).
    query["projectStatus"] = {"$regex": r"^\s*live\s*$", "$options": "i"}
    docs = await projects_col.find(query).to_list(length=500)
    out = []
    for p in docs:
        if str(p.get("projectStatus") or "").strip().lower() != "live":
            continue
        if not (p.get("liveLink") or p.get("clientLink")):
            continue
        if not country or norm_country(p.get("countryCode")) != country:
            continue
        out.append(p)
    out.sort(key=lambda p: (_int_or_none(p.get("routingPriority")) or 1000, str(p.get("createdAt") or "")))
    return out


def _client_link(project: Dict[str, Any]) -> str:
    return str(project.get("liveLink") or project.get("clientLink") or "").strip()


async def links_by_study(projects_col, projects: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """{client link: every surveyNo that opens it}. A study has one project per supplier,
    all pointing at the same client survey, so a person may enter only one of them."""
    links = sorted({_client_link(p) for p in projects})
    out: Dict[str, List[str]] = {link: [] for link in links}
    docs = await projects_col.find(
        {"$or": [{"liveLink": {"$in": links}}, {"clientLink": {"$in": links}}]}).to_list(length=1000)
    for d in docs:
        if _client_link(d) in out and d.get("surveyNo"):
            out[_client_link(d)].append(str(d["surveyNo"]))
    return out


async def _already_in(url_col, record: Dict[str, Any], survey_nos: List[str]) -> bool:
    """Has this person (our cookie / _fbp / vendor rid) entered any of these surveys before?"""
    from services.respondent_quality import _strong_key_clauses
    clauses = _strong_key_clauses(record)
    if not clauses:
        return False
    return bool(await url_col.find_one(
        {"assignedSurveyId": {"$in": survey_nos}, "_id": {"$ne": record.get("_id")}, "$or": clauses}, {"_id": 1}))


def is_panel_member_record(record: Dict[str, Any]) -> bool:
    """An entry from a SurveyFieldwork Panel member: the Panel's vendor id and a real
    panel id (not an unreplaced [%PANEL%] macro)."""
    panel_id = str(record.get("panelId") or "").strip()
    return (str(record.get("vendorId") or "").strip() == panel_vendor_id()
            and bool(panel_id) and not panel_id.startswith(("[", "{", "%")))


def ip_duplicate_check() -> bool:
    return str(os.getenv("IP_DUPLICATE_CHECK", "true")).strip().lower() not in {"0", "false", "no", "off"}


async def taken_from_ip(url_col, record: Dict[str, Any]) -> set:
    """Surveys anyone already entered from this respondent's IP address, whatever the
    outcome: one entry per IP per study (owner, 2026-12-21). Filtered on the IP alone, so
    Mongo uses the clientIp index.
    SurveyFieldwork Panel members are exempt (2026-12-24): Indian mobile networks (Jio,
    Airtel) put many phones behind one IP, so a Dynata respondent's entry blocked a
    member who had never entered the study. Members stay one entry per study through
    their panel id, browser id and vendor rid (_already_in)."""
    ip = str(record.get("clientIp") or "").strip()
    if not ip or not ip_duplicate_check() or is_panel_member_record(record):
        return set()
    docs = await url_col.find({"clientIp": ip}, {"assignedSurveyId": 1}).to_list(length=5000)
    return {str(d["assignedSurveyId"]) for d in docs if d.get("assignedSurveyId") and d.get("_id") != record.get("_id")}


def repeat_complete_check() -> bool:
    return str(os.getenv("REPEAT_COMPLETE_CHECK", "true")).strip().lower() not in {"0", "false", "no", "off"}


def _birth_date(record: Dict[str, Any]) -> Optional[Tuple[int, int, int]]:
    profile = record.get("profilingData") or {}
    try:
        return tuple(int(profile[k]) for k in ("birthday_year", "birthday_month", "birthday_day"))
    except (KeyError, TypeError, ValueError):
        return None


async def completed_on_device(url_col, record: Dict[str, Any]) -> set:
    """Surveys already completed from this device with this exact date of birth (owner,
    2027-01-02): the same people came back with a new IP address and a new respondent id
    each time. Both must match, because phones of one model can share a fingerprint."""
    device, born = str(record.get("deviceFingerprint") or "").strip(), _birth_date(record)
    if not device or not born or not repeat_complete_check():
        return set()
    docs = await url_col.find({"deviceFingerprint": device, "status": "COMPLETE"},
                              {"assignedSurveyId": 1, "profilingData": 1}).to_list(length=5000)
    return {str(d["assignedSurveyId"]) for d in docs
            if d.get("assignedSurveyId") and d.get("_id") != record.get("_id") and _birth_date(d) == born}


async def repeat_entry(url_col, projects_col, record: Dict[str, Any], project: Dict[str, Any]) -> str:
    """Why this person may not enter the project their link opens: "already_taken" (same
    browser / respondent id), "completed_before" (same device and date of birth),
    "ip_repeat", or "" -- counting every supplier's link to the study."""
    links = await links_by_study(projects_col, [project])
    nos = {str(project.get("surveyNo") or "")} | {n for v in links.values() for n in v}
    if await _already_in(url_col, record, sorted(nos)):
        return "already_taken"
    if nos & await completed_on_device(url_col, record):
        return "completed_before"
    return "ip_repeat" if nos & await taken_from_ip(url_col, record) else ""


def own_supplier_vendor(record: Dict[str, Any], projects: List[Dict[str, Any]]) -> str:
    """The supplier whose links a routed respondent may enter (owner, 2026-12-25): their own
    supplier's, so entries and completes count under the supplier that sent them. Traffic
    from a source with no live link of its own here (ad traffic) uses SurveyFieldwork
    Panel's links, which every study has; "" (any link) only when neither has a live link."""
    suppliers = {str(p.get("vendorId") or "").strip() for p in projects}
    vendor = str(record.get("vendorId") or "").strip()
    if vendor and vendor in suppliers:
        return vendor
    return panel_vendor_id() if panel_vendor_id() in suppliers else ""


async def eligible_projects(
    url_col, projects_col, record: Dict[str, Any], country: str, exclude: List[str],
    objective: str = "balanced", same_country_any_live: bool = False, entered: Optional[List[str]] = None,
    vendor_only: Optional[str] = None,
) -> List[Tuple[Dict[str, Any], List[str]]]:
    """Eligible routable projects for this respondent, best first (services/survey_allocation.py).
    objective="conversion" ranks by chance of completing alone (Panel members).
    entered: surveys already taken in this session; their studies are out under any supplier link.
    vendor_only: only that supplier's links (Panel members: SFW Panel's, 2026-12-24). Entries
    under the study's other links still count as taken. When not given, the respondent's own
    supplier's links (own_supplier_vendor)."""
    from services import survey_allocation
    answers = record.get("qualificationAnswers") or {}
    profile = record.get("profilingData") or {}
    bank = await load_bank(projects_col.database)
    out = []
    projects = await routable_projects(projects_col, country, same_country_any_live)
    if not vendor_only:
        vendor_only = own_supplier_vendor(record, projects)
    studies = await links_by_study(projects_col, projects)
    taken = await taken_from_ip(url_col, record) | await completed_on_device(url_col, record)
    for project in projects:
        survey_no = str(project.get("surveyNo") or "")
        links = studies.get(_client_link(project)) or [survey_no]
        if not survey_no or survey_no in exclude or set(links) & (set(entered or []) | taken):
            continue
        if vendor_only and str(project.get("vendorId") or "").strip() != vendor_only:
            continue
        ok, _ = evaluate(project, answers, profile, bank)
        if not ok or await is_full(url_col, project) or await _already_in(url_col, record, links):
            continue
        project["_links"] = links
        out.append(project)
    return await survey_allocation.rank(url_col, out, profile, objective)


# ---------------------------------------------------------------------------
# Sessions and attempts
# ---------------------------------------------------------------------------

_COPY_FIELDS = (
    "vendorId", "respondentId", "countryCode", "geoIpCountry", "cfIpCountry", "cfIpTor", "clientIp",
    "ipSource", "userAgent", "deviceFingerprint", "panelId", "profilingData", "qualificationAnswers",
    "traffic_source", "adTracking", "sfwVisitorId", "sfwSignals", "sfwScore", "sfwBand", "sfwFlags",
    "sfwQ", "sfwH", "firstName", "lastName", "phone", "contactEmail", "verifyConsent", "panelConsent",
    "paidAds", "routingSessionId", "panelFirst",
)


async def start_session(db, record: Dict[str, Any], country: str) -> ObjectId:
    session_id = ObjectId()
    await db["routing_sessions"].insert_one({
        "_id": session_id, "createdAt": datetime.utcnow(), "country": country,
        "vendorId": record.get("vendorId"), "respondentId": record.get("respondentId"),
        "entryPid": (record.get("params") or {}).get("pid"),
        "attempts": [], "tried": [], "final": None,
    })
    return session_id


async def record_attempt(db, session_id, rid: str, survey_no: str, reason: str) -> None:
    await db["routing_sessions"].update_one({"_id": session_id}, {
        "$push": {"attempts": {"rid": rid, "surveyNo": survey_no, "reason": reason,
                               "at": datetime.utcnow(), "outcome": None}},
        "$addToSet": {"tried": survey_no},
    })


async def close_attempt(db, session_id, rid: str, outcome: str, final: bool) -> None:
    update: Dict[str, Any] = {"$set": {"attempts.$[a].outcome": outcome, "attempts.$[a].closedAt": datetime.utcnow()}}
    if final:
        update["$set"]["final"] = {"outcome": outcome, "rid": rid, "at": datetime.utcnow()}
    await db["routing_sessions"].update_one({"_id": session_id}, update, array_filters=[{"a.rid": rid}])


BuildLink = Callable[[Dict[str, Any], str], Awaitable[str]]


async def create_attempt(url_col, base: Dict[str, Any], project: Dict[str, Any], build_link: BuildLink,
                         attempt_no: int, routed_from: str, entry_type: str = "rerouted") -> Tuple[str, str]:
    """New traffic record (new RID) for the next survey, copying the respondent's identity."""
    survey_no = str(project["surveyNo"])
    doc = {k: base[k] for k in _COPY_FIELDS if k in base}
    params = dict(base.get("params") or {})
    params.update({"pid": survey_no, "api": "false"})
    now = datetime.utcnow()
    doc.update({
        "_id": ObjectId(), "params": params, "status": "INCOMPLETE", "createdAt": now, "updatedAt": now,
        "timestamp": now.isoformat(), "surveySource": "PROJECT", "assignedSurveyId": survey_no,
        "projectId": str(project.get("_id")), "routingAttempt": attempt_no, "routedFrom": routed_from,
        "entryType": entry_type, "url": base.get("url"),
    })
    if project.get("_alloc"):
        doc["allocation"] = project["_alloc"]
    if base.get("panelFirst"):
        try:  # the Panel pays members by survey length
            loi = float(project.get("loi"))
            doc["surveyLoi"] = loi if 0 < loi < 300 else None
        except (TypeError, ValueError):
            doc["surveyLoi"] = None
    rid = str(doc["_id"])
    doc["redirectUrl"] = await build_link(project, rid)
    await url_col.insert_one(doc)
    return rid, doc["redirectUrl"]


async def next_attempt(url_col, projects_col, record: Dict[str, Any], outcome: str,
                       build_link: BuildLink) -> Optional[str]:
    """
    After a client terminate / quota-full: the next eligible survey's entry link,
    or None when routing is off, attempts are used up, or nothing else fits.
    """
    session_id = record.get("routingSessionId")
    db = url_col.database
    if not session_id:
        return None
    rid = str(record["_id"])
    is_adhoc = str((record.get("params") or {}).get("api", "")).lower() == "false"
    reroutable = outcome in ("TERMINATED", "OVERQUOTA") and (routing_enabled() or is_adhoc) and record.get("sfwBand") != "block"
    session = await db["routing_sessions"].find_one({"_id": session_id}) if reroutable else None
    attempts = len((session or {}).get("attempts") or [])
    limit = adhoc_max_attempts() if is_adhoc else max_attempts()
    if not session or attempts >= limit:
        await close_attempt(db, session_id, rid, outcome, final=True)
        return None
    await close_attempt(db, session_id, rid, outcome, final=False)
    country = session.get("country") or ""
    # Ad traffic: rank by chance of completing -- we pay the ad platform per complete (stage 3).
    tried = list(session.get("tried") or [])
    candidates = await eligible_projects(url_col, projects_col, record, country, tried, entered=tried,
                                         objective="conversion" if record.get("paidAds") else "balanced",
                                         vendor_only=panel_vendor_id() if record.get("panelFirst") else None)
    if not candidates:
        await close_attempt(db, session_id, rid, outcome, final=True)
        return None
    project = candidates[0]
    new_rid, link = await create_attempt(url_col, record, project, build_link, attempts + 1,
                                         str(record.get("assignedSurveyId")), f"rerouted_after_{outcome.lower()}")
    await record_attempt(db, session_id, new_rid, str(project["surveyNo"]), f"after_{outcome.lower()}")
    return link
