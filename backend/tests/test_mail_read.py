"""One AI read per email, shared by every mail job (owner, 2026-12-25)."""
from datetime import datetime, timedelta

from tests._fakemongo import FakeDB
from mail_pipeline import mail_read, pipeline, compose

READ = {"kind": "client", "business_category": "new_inquiry", "sender_type": "client", "segment": "CLIENT",
        "confidence": 0.9, "reason": "asks about panel coverage", "summary": "Raj asks for India panel coverage.",
        "asks": ["send panel book"], "deadline": None, "sentiment": "positive", "urgency": "medium",
        "is_rfq": False, "contacts": [{"name": "Raj Mehta", "email": "raj@acme.com", "phone": None,
                                       "company": "Acme", "title": "Director"}],
        "reply": {"category": "positive", "wants": ["panel_book"]},
        "style": {"sender": {"formality": "neutral", "tone": "direct", "length": "short", "language": "English",
                             "greeting": "Hi", "sign_off": "Thanks", "habits": ["one question"]},
                  "receiver": {"formality": "formal", "tone": "polite", "length": "medium", "language": "English",
                               "greeting": "Dear Raj", "sign_off": "Regards", "habits": []}}}

BODY = ("Hi team, could you share your panel book and coverage for India? We have a study coming in January "
        "for urban SEC A/B consumers and want to understand feasibility before we brief the client. If you have "
        "recent incidence figures for this group, that would help too. Thanks, Raj")


class Counter:
    def __init__(self, data=READ):
        self.calls, self.data = 0, data

    def __call__(self, **kw):
        self.calls += 1
        assert kw["task"] == "mail_read"
        return {"status": "ok", "data": self.data, "tier": "haiku"}


def test_one_model_call_serves_every_job():
    db, model = FakeDB(), Counter()
    msg = {"_id": "m1", "subject": "Panel coverage", "body_plain": BODY, "from_email": "raj@acme.com",
           "to_emails": ["sales@surveyfieldwork.com"]}
    import platform_core.ladder as ladder
    orig = ladder._gov_db
    ladder._gov_db = lambda: db
    try:
        assert pipeline.sender_type(msg, {"type": None}, None, {k: db[k] for k in
                                    ("outreach_sends", "vendor_bids", "threads", "opportunities", "leads",
                                     "contacts", "accounts")}, model)["type"] == "client"
        s = compose.summarize(msg, BODY, model)
        assert s["summary"].startswith("Raj asks") and s["asks"] == ["send panel book"]
        # a different job, no model injected: served from the stored read
        again = mail_read.read(subject="Panel coverage", body=BODY, from_email="raj@acme.com")
        assert again["business_category"] == "new_inquiry"
    finally:
        ladder._gov_db = orig
    assert model.calls == 1


def test_styles_are_kept_per_person():
    db = FakeDB()
    mail_read.read(subject="s", body=BODY, from_email="Raj@Acme.com", to_emails=["sales@surveyfieldwork.com"],
                   db=db, model=Counter())
    assert mail_read.style_of("raj@acme.com", db)["tone"] == "direct"
    assert mail_read.style_of("sales@surveyfieldwork.com", db)["greeting"] == "Dear Raj"
    assert mail_read.style_of("raj@acme.com", db)["mails"] == 1


def test_key_ignores_quoted_text_and_spacing():
    a = mail_read.read_key("Re: x", "Thanks, will do.\n\nOn Mon, 1 Dec 2026, Ana wrote:\n> old text")
    b = mail_read.read_key("Re: x", "Thanks,   will do.")
    assert a == b


def test_no_answer_returns_none_and_nothing_is_stored():
    db = FakeDB()
    out = mail_read.read(subject="s", body=BODY, db=db, model=lambda **k: {"status": "failed"})
    assert out is None and db["mail_reads"].find_one({}) is None


def test_old_mail_is_not_queued(monkeypatch):
    import platform_core.ladder as ladder
    db = FakeDB()
    monkeypatch.setattr(ladder, "_queue_only", lambda: True)
    assert mail_read.read(subject="s", body=BODY, db=db, enqueue=False) is None
    assert db["ai_queue"].find_one({}) is None
    assert mail_read.read(subject="s", body=BODY, db=db, enqueue=True) is None
    assert db["ai_queue"].find_one({})["task"] == "mail_read"


def test_queue_answer_is_used_on_the_next_ask(monkeypatch):
    import platform_core.ladder as ladder
    db = FakeDB()
    monkeypatch.setattr(ladder, "_queue_only", lambda: True)
    mail_read.read(subject="s", body=BODY, db=db)
    db["ai_queue"].update_one({"task": "mail_read"}, {"$set": {"status": "answered", "answer": READ}})
    assert mail_read.read(subject="s", body=BODY, db=db)["summary"].startswith("Raj asks")
    assert db["mail_reads"].find_one({})["data"]["kind"] == "client"


def test_categorizer_and_enrichment_use_the_read(monkeypatch):
    import platform_core.ladder as ladder
    db = FakeDB()
    monkeypatch.setattr(ladder, "_gov_db", lambda: db)
    mail_read.read(subject="Panel coverage", body=BODY, from_email="raj@acme.com", db=db, model=Counter())
    from app.services import mail_categorizer
    cat, why = mail_categorizer.model_categorize({"_id": "m1", "subject": "Panel coverage", "body": BODY,
                                                  "from_email": "raj@acme.com"})
    assert cat == "new_inquiry" and "panel" in why
    from leads import enrichment_ai
    assert enrichment_ai.segment_email("Panel coverage", BODY)["segment"] == "CLIENT"
    assert enrichment_ai.summarize_email(BODY, "Panel coverage")["sentiment"] == "POSITIVE"
    assert enrichment_ai.extract_contact_info(BODY)["contacts"] == []   # no subject: a different email key


def test_daily_queue_limit(monkeypatch):
    import platform_core.ladder as ladder
    db = FakeDB()
    monkeypatch.setattr(ladder, "_queue_only", lambda: True)
    monkeypatch.setenv("MAIL_READ_QUEUE_PER_DAY", "1")
    mail_read.read(subject="a", body=BODY, db=db)
    mail_read.read(subject="b", body=BODY, db=db)
    assert db["ai_queue"].count_documents({"task": "mail_read"}) == 1
    assert mail_read.queue_room(db) is False


def test_same_request_text_whichever_job_asks():
    a = mail_read._user_text("S", BODY, "Raj@Acme.com", ["x@y.com"])
    b = mail_read._user_text("S", BODY, "raj@acme.com", [])
    assert a == b and "TO:" not in a


def test_answer_given_for_the_old_request_text_is_reused(monkeypatch):
    import platform_core.ladder as ladder
    db = FakeDB()
    monkeypatch.setattr(ladder, "_queue_only", lambda: True)
    old = mail_read._legacy_user_texts("S", BODY, "", [])[-1]
    key = ladder._queue_key("mail_read", mail_read.READ_SYSTEM, old, mail_read.READ_SCHEMA)
    db["ai_queue"].insert_one({"_id": key, "task": "mail_read", "status": "answered", "answer": READ})
    out = mail_read.read(subject="S", body=BODY, from_email="raj@acme.com", db=db)
    assert out["kind"] == "client" and db["ai_queue"].count_documents({"status": "pending"}) == 0
    assert mail_read.style_of("raj@acme.com", db)["tone"] == "direct"


def test_own_system_mail_never_reaches_a_model():
    db = FakeDB()

    def model(**kw):
        raise AssertionError("no model for our own system mail")
    out = mail_read.read(subject="Confirm your email", body=BODY, from_email="Panel@SurveyFieldwork.com",
                         db=db, model=model)
    assert out["kind"] == "automated" and out["sender_type"] == "internal"
    assert mail_read.system_sender("susanta@cogentixresearch.com") is False


def test_bounce_with_from_email_field_is_detected_without_ai():
    from email_sync.system_email_detector import should_skip_llm_classification
    skip, why = should_skip_llm_classification({
        "from_email": "mailer-daemon@googlemail.com", "subject": "Delivery Status Notification (Failure)",
        "body_plain": "Address not found. Your message wasn't delivered to jane@acme.com"})
    assert skip, why


def test_machine_senders_anywhere_are_ruled():
    assert mail_read.system_sender("mailer-daemon@googlemail.com")
    assert mail_read.system_sender("messaging-digest-noreply@linkedin.com")
    assert mail_read.rule_read("x", "mailer-daemon@googlemail.com")["reply"]["category"] == "bounce"
    assert mail_read.rule_read("x", "newsletters@yourstory.com")["kind"] == "promotional"
    assert not mail_read.system_sender("raj@acme.com")
