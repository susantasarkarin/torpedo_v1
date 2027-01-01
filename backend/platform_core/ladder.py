"""Escalation ladder for every AI task (owner, 2026-10-25).

    rules (in the caller)  ->  Claude Haiku  ->  Claude Sonnet  ->  a person

(The local Qwen model, its Redis gate and the RunPod/DigitalOcean fallbacks were
retired 2026-11-15; every AI task is cloud-only.) Callers that try their rules
first and then call the model use `run()`; modules with their own prompt and
their own check use `escalate_json()`. A tier's answer is accepted
only if it is valid against the task's JSON schema AND passes the task's code
checks (numbers found in the mail, countries named, allowed labels...). The
model's own confidence is never trusted. When a tier fails, the next one is
tried; when every tier fails, ONE Review Queue item holds the best attempt.

Cost control (output tokens are the expensive part):
  * the cloud tiers return only the task's schema fields (structured output,
    additionalProperties false), no prose, no reasoning (thinking off, low
    effort), small max_tokens per task
  * the input is the gateway's cleaned text (newest message, no quotes,
    signatures, disclaimers, tracking links), with email addresses and phone
    numbers masked before it leaves the VM
  * a monthly budget (config ladder.monthly_budget_usd); when it is used up,
    or the Anthropic account cannot be used (no credit, bad key), the cloud
    tiers are skipped and the item goes to a person
Every attempt is logged in ai_governance.ladder_jobs (task, tier, tokens,
cost, problems) so accuracy and spend per tier and task are visible.
"""
import copy
import json
import logging
import re
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import config_store, review_queue

logger = logging.getLogger(__name__)

DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "monthly_budget_usd": 30.0,
    "mask_pii": True,
    "max_input_chars": 6000,
    "task_cfg": {                         # per task: input cap, and whether a person reviews every answer
        # growth_edit sends a whole site file: quoting must survive byte for byte (raw_input skips mail cleaning)
        "growth_edit": {"max_input_chars": 64000, "raw_input": True},
        # demand_article sends ~10 knowledge-base passages; numbers and [n] citations must survive unchanged
        "demand_article": {"max_input_chars": 24000, "raw_input": True},
        # mail_read: one combined read per email; the quoted thread is kept so the receiver's style can be read
        "mail_read": {"max_input_chars": 4500, "raw_input": True},
        # resume_profile: one job application (hr/profile.py); emails and phones are masked by the caller
        "resume_profile": {"max_input_chars": 14000, "raw_input": True},
        "reply_classification": {"max_input_chars": 2500},
        "mail_summary": {"max_input_chars": 2500},
        "contact_classification": {"max_input_chars": 2000},
        "sender_type": {"max_input_chars": 2500},
        "lead_bucketing": {"max_input_chars": 2500},
        "rfq_extraction": {"max_input_chars": 2500, "always_review": True},     # until >= 95% per field
        "vendor_bid_parse": {"max_input_chars": 2500, "always_review": True},
        "marketing_decision_p1": {"max_input_chars": 2500},
        "marketing_decision_p2": {"max_input_chars": 2500},
        "marketing_decision_p3": {"max_input_chars": 2500},
    },
    "models": {
        "haiku": {"model": "claude-haiku-5-5", "usd_in_per_m": 0.10, "usd_out_per_m": 0.50,
                  "thinking": {"type": "disabled"}},
        "sonnet": {"model": "claude-sonnet-5-5", "usd_in_per_m": 2.00, "usd_out_per_m": 10.00,
                   "thinking": {"type": "between_tools"}},
    },
    "default_tiers": ["haiku", "sonnet"],
    "task_tiers": {                       # which rungs each task may climb (rules run in the caller first)
        "rfq_extraction": ["haiku", "sonnet"],
        "vendor_bid_parse": ["haiku", "sonnet"],
        "reply_classification": ["haiku", "sonnet"],
        "sender_type": ["haiku", "sonnet"],
        "mail_summary": ["haiku"],
        "reply_draft": ["haiku", "sonnet"],
        "reengagement_draft": ["haiku", "sonnet"],
        "contact_classification": ["haiku", "sonnet"],
        "lead_bucketing": ["haiku", "sonnet"],
        "company_review": ["haiku", "sonnet"],
        "mail_reanalysis": ["haiku", "sonnet"],
        "query_refinement": ["haiku", "sonnet"],
    },
    "cloud_max_tokens": {"default": 400, "rfq_extraction": 3000, "vendor_bid_parse": 800, "reply_draft": 600,
                         "mail_summary": 250, "company_review": 300, "mail_reanalysis": 900, "query_refinement": 600,
                         "marketing_decision_p3": 900, "demand_article": 3500,
                         "lead_extraction": 1500, "sender_type": 1500, "web_search": 1500,
                         "mail_read": 900, "resume_profile": 1500},   # a ceiling only: billed on tokens used; multi-country RFQs list a line per market
}

_UNAVAILABLE: Dict[str, float] = {}       # tier -> retry-after epoch (no credit / bad key / outage)


# ---------------------------------------------------------------------------
# Claude Code queue (owner, 2026-12-03): the owner runs Torpedo's AI work on a
# Claude Code subscription instead of the Anthropic API. When no API tier
# answers (or AI_QUEUE_ONLY=1 skips them), the request -- the caller's own
# system prompt, input and schema -- is saved in ai_governance.ai_queue. A
# Claude Code cloud scheduled task answers it through routers/ai_queue.py.
# When the caller retries (every job here already retries), the stored answer
# is returned and judged by the caller's own checks, exactly like a model
# answer. Nothing on this server uses the subscription's credentials.
# ---------------------------------------------------------------------------
def _queue_only() -> bool:
    import os
    return (os.getenv("AI_QUEUE_ONLY") or "").strip().lower() in ("1", "true", "yes")


def _queue_key(task: str, system: str, user: str, schema: Optional[Dict[str, Any]]) -> str:
    import hashlib
    blob = json.dumps([task, system, user, schema], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _queued_answer(db, task, system, user, schema, check) -> Any:
    """The Claude Code answer to this exact request, if one passed the caller's
    checks; a failing answer sends the request back to pending."""
    try:
        q = db["ai_queue"]
        key = _queue_key(task, system, user, schema)
        doc = q.find_one({"_id": key, "status": {"$in": ["answered", "used"]}}, {"answer": 1})
        if not doc:
            return None
        data = doc.get("answer")
        problems = []
        p = _validate(data, schema)
        if p:
            problems.append(p)
        if not problems and check:
            problems += list(check(data) or [])
        if problems:
            q.update_one({"_id": key}, {"$set": {"status": "pending", "answer": None,
                                                 "rejected_problems": [str(x)[:200] for x in problems[:5]],
                                                 "rejected_at": datetime.utcnow()}})
            return None
        q.update_one({"_id": key}, {"$set": {"status": "used", "used_at": datetime.utcnow()}, "$inc": {"uses": 1}})
        return data
    except Exception as e:
        logger.warning("ai_queue lookup failed: %s", e)
        return None


def _enqueue(db, task, system, user, schema, max_tokens=None) -> Optional[str]:
    """Queue the request for Claude Code. Returns the reason Claude Code gave for skipping
    this exact request before, if it did (callers can stop asking)."""
    try:
        now = datetime.utcnow()
        key = _queue_key(task, system, user, schema)
        db["ai_queue"].update_one(
            {"_id": key},
            {"$setOnInsert": {"task": task, "system": system, "user": user, "schema": schema,
                              "max_tokens": max_tokens, "status": "pending", "created_at": now},
             "$set": {"last_requested_at": now}, "$inc": {"requests": 1}},
            upsert=True)
        doc = db["ai_queue"].find_one({"_id": key}, {"skip_reason": 1}) or {}
        return doc.get("skip_reason")
    except Exception as e:
        logger.warning("ai_queue enqueue failed: %s", e)
        return None
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w/])\+\d[\d\s\-()]{7,16}\d|\b\d{3,5}[\s-]\d{3,4}[\s-]\d{3,4}\b")


def cfg() -> Dict[str, Any]:
    try:
        return config_store.get("ladder")
    except Exception:
        return DEFAULTS


# ---------------------------------------------------------------- input cleaning / parsing
_QUOTE_SPLIT = re.compile(
    r"\n(?:-{2,}\s*Original Message\s*-{2,}|_{5,}|From:\s.+\nSent:|On .{5,120}wrote:|"
    r"Le .{5,120}a écrit|Am .{5,120}schrieb)", re.I)
_SIG_SPLIT = re.compile(r"\n(?:--\s*\n|Regards,|Best regards,|Kind regards,|Thanks(?: and| &) regards,|Warm regards,|Sent from my )", re.I)
_DISCLAIMER = re.compile(r"\n(?:DISCLAIMER|CONFIDENTIALITY NOTICE|This (?:e-?mail|communication|message) (?:and any|is) (?:confidential|intended)).*", re.I | re.S)
_TRACKING = re.compile(r"<https?://[^>]+>|\[(?:image|cid)[^\]]*\]|https?://\S*(?:utm_|track|click|open)\S*", re.I)


def strip_html(html_text: str) -> str:
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html_text or "", "html.parser")
        for t in soup(["script", "style", "img"]):
            t.decompose()
        return soup.get_text("\n")
    except Exception:
        return re.sub(r"<[^>]+>", " ", html_text or "")


def clean_input(subject: str = "", body: str = "", body_is_html: bool = False,
                attachments_text: Optional[List[Dict[str, str]]] = None, max_chars: int = 6000) -> str:
    """Newest message only + subject + labelled attachment blocks, capped."""
    text = strip_html(body) if body_is_html else (body or "")
    text = _QUOTE_SPLIT.split(text)[0]
    text = _DISCLAIMER.sub("", text)
    text = _SIG_SPLIT.split(text)[0]
    text = _TRACKING.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    parts = [f"SUBJECT: {subject.strip()}" if subject else "", f"MESSAGE:\n{text}"]
    budget = max_chars - sum(len(p) for p in parts)
    for att in attachments_text or []:
        if budget <= 200:
            break
        block = (att.get("text") or "")[: max(0, budget - 80)]
        parts.append(f"ATTACHMENT ({att.get('name', 'file')}):\n{block}")
        budget -= len(block) + 80
    out = "\n\n".join(p for p in parts if p)
    return out[:max_chars]


def _parse_json(raw: str) -> Any:
    s = re.sub(r"^```(?:json)?|```$", "", (raw or "").strip()).strip()
    return json.loads(s)


def _validate(data: Any, schema: Optional[Dict[str, Any]]) -> Optional[str]:
    if not schema:
        return None
    try:
        import jsonschema
        jsonschema.validate(data, schema)
        return None
    except Exception as e:
        return str(e).split("\n")[0][:200]


def _gov_db():
    try:
        from database import get_database
    except ImportError:
        from ..database import get_database
    return get_database("ai_governance")


# ---------------------------------------------------------------- masking


def mask(text: str) -> Tuple[str, Dict[str, str]]:
    """Email addresses and phone numbers -> <EMAIL_1>, <PHONE_1> before the cloud."""
    mapping: Dict[str, str] = {}

    def sub(kind):
        def f(m):
            val = m.group(0)
            for k, v in mapping.items():
                if v == val:
                    return k
            key = f"<{kind}_{sum(1 for k in mapping if k.startswith('<' + kind)) + 1}>"
            mapping[key] = val
            return key
        return f
    out = _EMAIL.sub(sub("EMAIL"), text or "")
    out = _PHONE.sub(sub("PHONE"), out)
    return out, mapping


def unmask(data: Any, mapping: Dict[str, str]) -> Any:
    if not mapping:
        return data
    if isinstance(data, str):
        for k, v in mapping.items():
            data = data.replace(k, v)
        return data
    if isinstance(data, list):
        return [unmask(x, mapping) for x in data]
    if isinstance(data, dict):
        return {k: unmask(v, mapping) for k, v in data.items()}
    return data


# ---------------------------------------------------------------- schema


def strict_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Structured outputs need every object closed and every property
    required; optional values become nullable ("type": [..., "null"]) so the
    model can still say "not stated"."""
    s = copy.deepcopy(schema or {"type": "object", "properties": {}})

    def walk(node):
        if not isinstance(node, dict):
            return
        t = node.get("type")
        if t == "object" or (isinstance(t, list) and "object" in t) or "properties" in node:
            props = node.setdefault("properties", {})
            req = set(node.get("required") or [])
            for k, v in props.items():
                walk(v)
                if k not in req and isinstance(v, dict):
                    tt = v.get("type")
                    if isinstance(tt, str) and tt != "null":
                        v["type"] = [tt, "null"]
                    elif isinstance(tt, list) and "null" not in tt:
                        v["type"] = tt + ["null"]
            node["required"] = list(props)
            node["additionalProperties"] = False
        if "items" in node:
            walk(node["items"])
        for key in ("minLength", "maxLength", "minItems", "maxItems", "minimum", "maximum", "format", "pattern"):
            node.pop(key, None)            # constraints are enforced by our own validation afterwards
    walk(s)
    return s


# ---------------------------------------------------------------- spend


def _month() -> str:
    return datetime.utcnow().strftime("%Y-%m")


def spent_this_month(db) -> float:
    d = db["ladder_spend"].find_one({"_id": _month()}) or {}
    return float(d.get("usd") or 0)


def _add_spend(db, usd: float, tier: str, task: str) -> None:
    db["ladder_spend"].update_one({"_id": _month()}, {"$inc": {"usd": usd, f"by_tier.{tier}": usd,
                                                               f"by_task.{task}": usd, "calls": 1}}, upsert=True)


# ---------------------------------------------------------------- output cap
# Owner, 2026-12-25: cap billed output tokens on every paid call. A task listed
# in cloud_max_tokens may use up to its own value; any other call is held to
# AI_MAX_OUTPUT_TOKENS (default 1000), whatever the caller asks for.
OUTPUT_CAP_DEFAULT = 1000


def _task_caps() -> Dict[str, int]:
    return {**DEFAULTS["cloud_max_tokens"], **(cfg().get("cloud_max_tokens") or {})}


def _global_cap() -> int:
    import os
    try:
        return int(os.getenv("AI_MAX_OUTPUT_TOKENS") or OUTPUT_CAP_DEFAULT)
    except ValueError:
        return OUTPUT_CAP_DEFAULT


def output_cap(requested: Optional[int] = None, task: Optional[str] = None,
               caps: Optional[Dict[str, int]] = None) -> int:
    """The output-token limit to send: the caller's request, never above the task's ceiling."""
    per_task = caps if caps is not None else _task_caps()
    ceiling = int(per_task[task]) if task and task != "default" and task in per_task else _global_cap()
    return max(1, min(int(requested or ceiling), ceiling))


def hard_output_cap(caps: Optional[Dict[str, int]] = None) -> int:
    """Absolute ceiling for any single paid call (the largest per-task ceiling)."""
    per_task = caps if caps is not None else _task_caps()
    return max([_global_cap()] + [int(v) for k, v in per_task.items() if k != "default"])


# ---------------------------------------------------------------- cloud transport


def anthropic_transport(*, model: str, system: str, user: str, schema: Dict[str, Any], max_tokens: int,
                        thinking: Dict[str, Any]) -> Tuple[str, int, int]:
    """One Messages API call returning only JSON for `schema`. -> (text, input_tokens, output_tokens)."""
    import anthropic
    client = anthropic.Anthropic(max_retries=2, timeout=60.0)
    max_tokens = min(int(max_tokens or OUTPUT_CAP_DEFAULT), hard_output_cap())
    resp = client.messages.create(
        model=model, max_tokens=max_tokens, system=system,
        messages=[{"role": "user", "content": user}],
        extra_body={"output_config": {"effort": "low", **({"format": {"type": "json_schema", "schema": schema}}
                                                           if schema else {})},
                    "thinking": thinking})
    if resp.stop_reason == "refusal":
        raise RuntimeError("refusal")
    text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
    return text, int(resp.usage.input_tokens or 0), int(resp.usage.output_tokens or 0)


def _classify_error(e: Exception) -> Optional[float]:
    """Seconds to keep a tier switched off, or None for a one-off failure."""
    msg = str(e).lower()
    name = type(e).__name__
    if "credit balance" in msg or "billing" in msg:
        return 1800
    if name in ("AuthenticationError", "PermissionDeniedError"):
        return 6 * 3600
    if name in ("APIConnectionError", "InternalServerError", "OverloadedError") or "overloaded" in msg:
        return 300
    return None


def _cloud_attempt(tier: str, *, task: str, system: str, clean: str, schema: Optional[Dict[str, Any]],
                   code_check, c: Dict[str, Any], db, transport, max_tokens: Optional[int] = None) -> Dict[str, Any]:
    m = c["models"][tier]
    user, mapping = mask(clean) if c.get("mask_pii", True) else (clean, {})
    st = strict_schema(schema) if schema else None          # no schema: free JSON (legacy callers check it themselves)
    max_tokens = int(max_tokens or (c.get("cloud_max_tokens") or {}).get(task)
                     or (c.get("cloud_max_tokens") or {}).get("default") or 400)
    max_tokens = output_cap(max_tokens, task)
    t0 = time.time()
    try:
        raw, tin, tout = transport(model=m["model"], system=system + "\nReturn only the JSON object. No explanation.",
                                   user=user, schema=st, max_tokens=max_tokens, thinking=m.get("thinking") or {"type": "disabled"})
    except Exception as e:
        off = _classify_error(e)
        if off:
            _UNAVAILABLE[tier] = time.time() + off
        return {"tier": tier, "status": "failed", "error": str(e)[:300], "unavailable_for_s": off}
    usd = tin / 1e6 * float(m["usd_in_per_m"]) + tout / 1e6 * float(m["usd_out_per_m"])
    _add_spend(db, usd, tier, task)
    try:
        data = unmask(_parse_json(raw), mapping)
        problem = _validate(data, schema)
    except Exception as e:
        data, problem = None, f"invalid JSON: {str(e)[:120]}"
    problems = [problem] if problem else []
    if not problem and code_check:
        problems += code_check(data, clean) or []
    return {"tier": tier, "status": "ok" if not problems else "rejected", "data": data, "problems": problems,
            "tokens_in": tin, "tokens_out": tout, "usd": round(usd, 6), "latency_s": round(time.time() - t0, 2)}


# ---------------------------------------------------------------- run


def run(*, task: str, system: str, subject: str = "", body: str = "", body_is_html: bool = False,
        attachments_text=None, schema: Optional[Dict[str, Any]] = None, code_check=None,
        ref: Optional[Dict[str, Any]] = None, bu: Optional[str] = None, now: Optional[datetime] = None,
        db=None, cloud_transport=None,
        tiers: Optional[List[str]] = None, rules_result: Any = None, rules_complete: Optional[bool] = None,
        enqueue_on_fail: bool = True, **_ignored) -> Dict[str, Any]:
    """Result: {status ok|review|failed|skipped, data, problems, tier (who answered), attempts, review_item, job_id}.
    status "skipped" = the ladder is switched off (config enabled=False): the caller
    falls back to its rules / its own review item.

    rules_result: the caller's rules answer (the first rung). Accepted without
    any model when it is valid, complete (rules_complete, default True) and
    passes code_check -- same bar as a model answer."""
    c = cfg()
    db = db if db is not None else _gov_db()
    cloud_transport = cloud_transport or anthropic_transport
    tcfg = (c.get("task_cfg") or {}).get(task) or {}
    ladder = list(tiers or (c.get("task_tiers") or {}).get(task) or c.get("default_tiers") or ["haiku", "sonnet"])
    cap = int(tcfg.get("max_input_chars") or c.get("max_input_chars") or 6000)
    clean = (body or "")[:cap] if tcfg.get("raw_input") else clean_input(subject, body, body_is_html, attachments_text, cap)
    attempts: List[Dict[str, Any]] = []
    best = None
    reached = False
    if rules_result is not None:
        problem = _validate(rules_result, schema)
        problems = [problem] if problem else []
        if not problem and code_check:
            problems += code_check(rules_result, clean) or []
        if rules_complete is False:
            problems.append("rules answer incomplete")
        attempts.append({"tier": "rules", "status": "ok" if not problems else "rejected", "problems": problems})
        if not problems:
            return _finish(task, rules_result, "rules", attempts, tcfg, ref, bu, clean, db, now)
    if not c.get("enabled", True):
        return {"status": "skipped", "data": None, "problems": ["ladder disabled"], "tier": None,
                "attempts": attempts, "review_item": None, "job_id": None}
    queued = _queued_answer(db, task, system, clean, schema,
                            (lambda d: code_check(d, clean)) if code_check else None)
    if queued is not None:
        _log(db, task, ref, {"tier": "claude_code", "status": "ok"}, now)
        attempts.append({"tier": "claude_code", "status": "ok"})
        return _finish(task, queued, "claude_code", attempts, tcfg, ref, bu, clean, db, now)
    if _queue_only():
        ladder = []
    for tier in ladder:
        if tier not in (c.get("models") or {}):
            continue
        if _UNAVAILABLE.get(tier, 0) > time.time():
            attempts.append({"tier": tier, "status": "skipped", "problems": ["tier unavailable (credit / key / outage)"]})
            continue
        budget = float(c.get("monthly_budget_usd") or 0)
        if budget and spent_this_month(db) >= budget:
            attempts.append({"tier": tier, "status": "skipped", "problems": [f"monthly AI budget ${budget:g} used"]})
            continue
        a = _cloud_attempt(tier, task=task, system=system, clean=clean, schema=schema, code_check=code_check,
                           c=c, db=db, transport=cloud_transport)
        _log(db, task, ref, a, now)
        attempts.append({k: a.get(k) for k in ("tier", "status", "problems", "error", "usd")})
        if a["status"] == "ok":
            return _finish(task, a["data"], tier, attempts, tcfg, ref, bu, clean, db, now)
        if a.get("data") is not None:
            best = {"tier": tier, "data": a["data"], "problems": a.get("problems") or []}
        if a["status"] == "rejected" or (a["status"] == "failed" and not a.get("unavailable_for_s")):
            reached = True       # a model was reached; its output (or the request) was the problem
    if best is None and not reached:
        # No model reachable (no API credit, bad key, outage, or queue-only): wait for the
        # Claude Code queue instead of opening a review item on every retry. A model that
        # answered with unusable output goes to review below instead.
        skip = _enqueue(db, task, system, clean, schema)
        why = f"Claude Code skipped it: {skip}" if skip else "waiting for the Claude Code queue"
        attempts.append({"tier": "claude_code", "status": "skipped" if skip else "queued", "problems": [why]})
        return {"status": "failed", "data": None, "problems": [why], "tier": None, "skipped_by_claude": skip,
                "attempts": attempts, "review_item": None, "job_id": None}
    # nobody passed the checks: one review item with the best attempt
    problems = (best or {}).get("problems") or [p for at in attempts for p in (at.get("problems") or [])][:6]
    if not enqueue_on_fail:      # the caller already has its own review item (e.g. a reply draft for one)
        return {"status": "failed", "data": None, "problems": problems, "tier": None, "attempts": attempts,
                "review_item": None, "job_id": None}
    item = review_queue.enqueue(
        type="ai_invalid_output", module=task, ref=ref or {"collection": "ladder", "id": f"{task}:{hash(clean)}"},
        reason="; ".join(str(p) for p in problems)[:400] or "no tier produced a valid answer",
        payload={"task": task, "clean_input": clean[:4000], "attempts": attempts},
        suggested=(best or {}).get("data") if isinstance((best or {}).get("data"), dict) else None, bu=bu)
    return {"status": "review", "data": (best or {}).get("data"), "problems": problems, "tier": (best or {}).get("tier"),
            "attempts": attempts, "review_item": item, "job_id": None}


def _finish(task, data, tier, attempts, tcfg, ref, bu, clean, db, now):
    """Accepted. always_review tasks (RFQ extraction until 95% per field) still go to a person."""
    item = None
    if tcfg.get("always_review"):
        item = review_queue.enqueue(
            type="rfq_extraction" if task == "rfq_extraction" else "vendor_bid" if task == "vendor_bid_parse" else "ai_low_confidence",
            module=task, ref=ref or {"collection": "ladder", "id": f"{task}:{hash(clean)}"},
            reason=f"answered by {tier}; reviewed until this task reaches 95% per field",
            payload={"task": task, "clean_input": clean[:4000], "attempts": attempts}, suggested=data if isinstance(data, dict) else None, bu=bu)
    return {"status": "review" if item else "ok", "data": data, "problems": [], "tier": tier,
            "attempts": attempts, "review_item": item, "job_id": None}


def _log(db, task, ref, a, now):
    try:
        db["ladder_jobs"].insert_one({"task": task, "ref": ref, "at": now or datetime.utcnow(),
                                      **{k: a.get(k) for k in ("tier", "status", "problems", "error", "tokens_in", "tokens_out",
                                                               "usd", "latency_s")}})
    except Exception:
        pass


def escalate_json(*, task: str, system: str, user: str, schema: Optional[Dict[str, Any]],
                  check: Callable[[Any], List[str]],
                  tiers: Optional[List[str]] = None, db=None, cloud_transport=None,
                  max_tokens: Optional[int] = None,
                  enqueue: bool = True) -> Tuple[Any, Optional[str], List[Dict[str, Any]]]:
    """For modules with their own prompt and their own check. Tries the cloud
    rungs in order, each judged by `check(data) -> [problems]`. Returns
    (data or None, tier or None, attempts); never opens a review item -- the caller
    keeps its own fallback (template, task, no proposal). Ladder disabled
    (config enabled=False) -> (None, None, [skipped])."""
    c = cfg()
    db = db if db is not None else _gov_db()
    cloud_transport = cloud_transport or anthropic_transport
    attempts: List[Dict[str, Any]] = []
    if not c.get("enabled", True):
        return None, None, [{"tier": None, "status": "skipped", "problems": ["ladder disabled"]}]
    queued = _queued_answer(db, task, system, user, schema, check)
    if queued is not None:
        _log(db, task, None, {"tier": "claude_code", "status": "ok"}, None)
        return queued, "claude_code", [{"tier": "claude_code", "status": "ok"}]
    ladder = list(tiers or (c.get("task_tiers") or {}).get(task) or c.get("default_tiers") or ["haiku", "sonnet"])
    if _queue_only():
        ladder = []
    for tier in ladder:
        if tier not in (c.get("models") or {}):
            continue
        if _UNAVAILABLE.get(tier, 0) > time.time():
            attempts.append({"tier": tier, "status": "skipped", "problems": ["tier unavailable"]})
            continue
        budget = float(c.get("monthly_budget_usd") or 0)
        if budget and spent_this_month(db) >= budget:
            attempts.append({"tier": tier, "status": "skipped", "problems": ["monthly AI budget used"]})
            continue
        a = _cloud_attempt(tier, task=task, system=system, clean=user, schema=schema,
                           code_check=lambda d, _clean: check(d), c=c, db=db, transport=cloud_transport,
                           max_tokens=max_tokens)
        _log(db, task, None, a, None)
        attempts.append({k: a.get(k) for k in ("tier", "status", "problems", "error", "usd")})
        if a["status"] == "ok":
            return a["data"], tier, attempts
    if not enqueue:              # e.g. old mail: not worth a Claude Code request
        attempts.append({"tier": "claude_code", "status": "skipped", "problems": ["not queued"]})
        return None, None, attempts
    _enqueue(db, task, system, user, schema, max_tokens)
    attempts.append({"tier": "claude_code", "status": "queued", "problems": ["waiting for the Claude Code queue"]})
    return None, None, attempts


def stats(db=None, days: int = 30) -> Dict[str, Any]:
    """Per task and tier: calls, accepted %, spend -- for the System Health dashboard."""
    from datetime import timedelta
    db = db if db is not None else _gov_db()
    since = datetime.utcnow() - timedelta(days=days)
    out: Dict[str, Any] = {}
    for r in db["ladder_jobs"].aggregate([
            {"$match": {"at": {"$gte": since}}},
            {"$group": {"_id": {"task": "$task", "tier": "$tier", "status": "$status"}, "n": {"$sum": 1}, "usd": {"$sum": "$usd"}}}]):
        k = f"{r['_id']['task']}/{r['_id']['tier']}"
        row = out.setdefault(k, {"calls": 0, "accepted": 0, "usd": 0.0})
        row["calls"] += r["n"]
        row["usd"] = round(row["usd"] + float(r.get("usd") or 0), 4)
        if r["_id"]["status"] == "ok":
            row["accepted"] += r["n"]
    return {"by_task_tier": out, "spent_this_month_usd": round(spent_this_month(db), 4)}
