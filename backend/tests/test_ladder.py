"""Escalation ladder: rules -> Haiku -> Sonnet -> person, accepted only by schema + code checks."""
import json

import pytest

from platform_core import config_store, ladder, review_queue
from tests._fakemongo import FakeDB

SCHEMA = {"type": "object", "required": ["n"], "properties": {"n": {"type": ["integer", "null"]}, "note": {"type": "string"}}}


@pytest.fixture
def env(monkeypatch):
    gov, ea = FakeDB(), FakeDB()
    monkeypatch.setattr(review_queue, "_col", lambda db=None: ea["review_queue_items"])
    monkeypatch.setattr(config_store, "get", lambda s, db=None: config_store.defaults(s))
    ladder._UNAVAILABLE.clear()
    return {"gov": gov, "ea": ea}


def _cloud(answers):
    seen = []

    def t(**kw):
        seen.append(kw)
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return json.dumps(a), 1000, 40
    t.seen = seen
    return t


def check_n(data, clean):
    return [] if data.get("n") and str(data["n"]) in clean else [f"N {data.get('n')} not in the mail"]


def test_rules_answer_that_passes_checks_stops_the_ladder(env):
    cl = _cloud([])
    r = ladder.run(task="reply_classification", system="s", body="Need N=500", schema=SCHEMA, code_check=check_n,
                   db=env["gov"], cloud_transport=cl, rules_result={"n": 500})
    assert r["status"] == "ok" and r["tier"] == "rules" and not cl.seen


def test_failed_check_escalates_to_haiku_then_sonnet(env):
    cl = _cloud([{"n": 600, "note": "x"}, {"n": 500, "note": "x"}])
    r = ladder.run(task="reply_classification", system="s", body="Sample N=500 India", schema=SCHEMA, code_check=check_n,
                   db=env["gov"], cloud_transport=cl)
    assert [a["tier"] for a in r["attempts"]] == ["haiku", "sonnet"]
    assert cl.seen[0]["model"] == "claude-haiku-5-5" and cl.seen[1]["model"] == "claude-sonnet-5-5"
    assert cl.seen[0]["thinking"] == {"type": "disabled"} and cl.seen[1]["thinking"] == {"type": "between_tools"}
    assert r["data"]["n"] == 500 and r["tier"] == "sonnet"
    assert env["gov"]["ladder_spend"].find_one({})["usd"] > 0


def test_everything_fails_goes_to_one_review_item_with_best_attempt(env):
    cl = _cloud([{"n": 2, "note": ""}, {"n": 3, "note": ""}])
    r = ladder.run(task="sender_type", system="s", body="nothing", schema=SCHEMA, code_check=check_n,
                   db=env["gov"], cloud_transport=cl, ref={"collection": "x", "id": "1"})
    assert r["status"] == "review" and r["review_item"]
    assert r["data"] == {"n": 3, "note": ""} and r["tier"] == "sonnet"
    assert env["ea"]["review_queue_items"].count_documents({}) == 1


def test_pii_masked_before_cloud_and_restored_after(env):
    cl = _cloud([{"n": 5, "note": "write to <EMAIL_1> or <PHONE_1>"}])
    body = "N=5. Contact raj.kumar@client.com or +91 98300 12345 for details"
    r = ladder.run(task="mail_summary", system="s", body=body, schema=SCHEMA, code_check=check_n,
                   db=env["gov"], cloud_transport=cl, tiers=["haiku"])
    sent = cl.seen[0]["user"]
    assert "raj.kumar@client.com" not in sent and "98300" not in sent and "<EMAIL_1>" in sent
    assert r["data"]["note"] == "write to raj.kumar@client.com or +91 98300 12345"


def test_no_credit_switches_cloud_off_and_budget_cap_skips_it(env):
    class BadRequestError(Exception):
        pass
    cl = _cloud([BadRequestError("Your credit balance is too low to access the Anthropic API."),
                 {"n": 500, "note": "x"}])
    r = ladder.run(task="reply_classification", system="s", body="N=500", schema=SCHEMA, code_check=check_n,
                   db=env["gov"], cloud_transport=cl)
    assert r["attempts"][0]["status"] == "failed" and ladder._UNAVAILABLE.get("haiku")
    assert r["tier"] == "sonnet" and r["status"] == "ok"
    cl2 = _cloud([{"n": 500, "note": "x"}])
    r2 = ladder.run(task="reply_classification", system="s", body="N=500", schema=SCHEMA, code_check=check_n,
                    db=env["gov"], cloud_transport=cl2)
    assert r2["attempts"][0]["status"] == "skipped" and [s["model"] for s in cl2.seen] == ["claude-sonnet-5-5"]
    ladder._UNAVAILABLE.clear()
    env["gov"]["ladder_spend"].update_one({"_id": ladder._month()}, {"$set": {"usd": 99.0}}, upsert=True)
    cl3 = _cloud([])
    r3 = ladder.run(task="reply_classification", system="s", body="N=500", schema=SCHEMA, code_check=check_n,
                    db=env["gov"], cloud_transport=cl3)
    assert not cl3.seen and "budget" in r3["attempts"][0]["problems"][0]
    # no model answered: the job waits for the Claude Code queue instead of a review item
    assert r3["attempts"][1]["status"] == "skipped" and r3["status"] == "failed"
    assert r3["attempts"][-1]["tier"] == "claude_code" and r3["attempts"][-1]["status"] == "queued"


def test_always_review_task_still_goes_to_a_person_when_accepted(env):
    cl = _cloud([{"n": 500, "note": ""}])
    r = ladder.run(task="rfq_extraction", system="s", body="N=500", schema=SCHEMA, code_check=check_n,
                   db=env["gov"], cloud_transport=cl, ref={"collection": "o", "id": "1"})
    assert r["status"] == "review" and r["tier"] == "haiku" and r["data"] == {"n": 500, "note": ""}
    assert r["review_item"] and env["ea"]["review_queue_items"].count_documents({"type": "rfq_extraction"}) == 1


def test_strict_schema_closes_objects_and_makes_optional_nullable():
    s = ladder.strict_schema({"type": "object", "required": ["a"], "properties": {
        "a": {"type": "string", "maxLength": 5}, "b": {"type": "integer"},
        "items": {"type": "array", "items": {"type": "object", "properties": {"c": {"type": "number"}}}}}})
    assert s["additionalProperties"] is False and set(s["required"]) == {"a", "b", "items"}
    assert s["properties"]["b"]["type"] == ["integer", "null"] and "maxLength" not in s["properties"]["a"]
    inner = s["properties"]["items"]["items"]
    assert inner["additionalProperties"] is False and inner["required"] == ["c"]


def test_escalate_json_for_direct_callers_uses_their_own_check(env, monkeypatch):
    good = {"body": "Hi Raj, checking in on the study."}
    chk = lambda d: [] if isinstance(d, dict) and d.get("body", "").startswith("Hi Raj") else ["bad greeting"]
    data, tier, tries = ladder.escalate_json(task="reengagement_draft", system="s", user="u", schema=None, check=chk,
                                             db=env["gov"], cloud_transport=_cloud([good]))
    assert data == good and tier == "haiku" and [t["tier"] for t in tries] == ["haiku"]
    data2, tier2, tries2 = ladder.escalate_json(task="reengagement_draft", system="s", user="u", schema=None, check=chk,
                                                db=env["gov"], cloud_transport=_cloud([{"body": "Dear sir"}, good]))
    assert tier2 == "sonnet" and data2 == good and [t["tier"] for t in tries2] == ["haiku", "sonnet"]
    assert tries2[0]["problems"] == ["bad greeting"]
    data3, tier3, tries3 = ladder.escalate_json(task="reengagement_draft", system="s", user="u", schema=None, check=chk,
                                                db=env["gov"], cloud_transport=_cloud([{"body": "nope"}, {"body": "nope"}]))
    assert data3 is None and tier3 is None and tries3[0]["problems"] == ["bad greeting"]
    monkeypatch.setattr(ladder, "cfg", lambda: {**ladder.DEFAULTS, "enabled": False})
    data4, tier4, tries4 = ladder.escalate_json(task="reengagement_draft", system="s", user="u", schema=None, check=chk,
                                                db=env["gov"], cloud_transport=_cloud([]))
    assert data4 is None and tier4 is None and tries4[0]["status"] == "skipped"


def test_claude_code_skip_reason_reaches_the_caller(env, monkeypatch):
    monkeypatch.setattr(ladder, "_UNAVAILABLE", {})     # the credit error below must not leak into other tests
    class BadRequestError(Exception):
        pass
    cl = _cloud([BadRequestError("Your credit balance is too low to access the Anthropic API.")] * 2)
    r = ladder.run(task="mail_summary", system="s", body="N=5", schema=SCHEMA, code_check=check_n,
                   db=env["gov"], cloud_transport=cl)
    assert r["attempts"][-1]["status"] == "queued" and r.get("skipped_by_claude") is None
    env["gov"]["ai_queue"].update_many({}, {"$set": {"skip_reason": "nothing to summarise"}})
    r = ladder.run(task="mail_summary", system="s", body="N=5", schema=SCHEMA, code_check=check_n,
                   db=env["gov"], cloud_transport=cl)
    assert r["skipped_by_claude"] == "nothing to summarise" and r["attempts"][-1]["status"] == "skipped"
