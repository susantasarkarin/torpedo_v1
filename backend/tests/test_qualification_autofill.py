"""Qualifications filled from the RFQ email: empty fields only, never after a manual save."""
import asyncio

from bson import ObjectId

from services import qualification_autofill as qa
from services import rfq_targeting

FOUND = {"qualification": {"ageMin": 18, "ageMax": 60, "genders": ["f"], "cities": "Delhi, Mumbai"},
         "loi": 10, "ir": 40}


def test_rfq_email_never_screens_by_default(monkeypatch):
    """Owner, 2026-12-29: a new study is open to everyone; only LOI and IR come from the email."""
    monkeypatch.delenv("RFQ_FILL_SCREENING", raising=False)
    assert qa.merge({"countryCode": "IN", "qualification": {}}, FOUND) == {"loi": "10", "clientIR": "40"}


def test_fills_empty_fields_only(monkeypatch):
    monkeypatch.setenv("RFQ_FILL_SCREENING", "true")
    project = {"countryCode": "IN", "loi": "15", "qualification": {"enabled": True, "genders": ["m"], "cities": ""}}
    sets = qa.merge(project, FOUND)
    q = sets["qualification"]
    assert q["genders"] == ["m"]                               # set by the team: kept
    assert q["cities"] == "Delhi, Mumbai"
    assert q["ageRanges"] == [{"min": 18, "max": 60}] and q["enabled"] is True
    assert "loi" not in sets and sets["clientIR"] == "40"      # LOI already there


def test_existing_age_is_kept_and_nothing_to_do():
    project = {"countryCode": "IN", "loi": "10", "clientIR": "40",
               "qualification": {"enabled": True, "ageMin": 25, "genders": ["f"], "cities": "Pune"}}
    assert qa.merge(project, FOUND) == {}


class _Col:
    def __init__(self):
        self.updates, self.inserts = [], []

    async def update_one(self, flt, upd):
        self.updates.append((flt, upd))

    async def insert_one(self, doc):
        self.inserts.append(doc)


class _Db(dict):
    def __missing__(self, key):
        self[key] = _Col()
        return self[key]


class _Client(dict):
    def __missing__(self, key):
        self[key] = _Db()
        return self[key]


def test_manual_projects_are_never_touched(monkeypatch):
    async def brief(_col, _p):
        return {"subject": "RFQ_X", "text": "Target Group:\n* Women only\n* Aged 18-60\nThanks"}
    monkeypatch.setattr(rfq_targeting, "find_brief", brief)
    client = _Client()
    assert asyncio.run(qa.fill({"_id": ObjectId(), "qualificationManual": True}, client)) is None
    assert client["email_automation"]["projects"].updates == []


def test_fill_writes_backup_and_source(monkeypatch):
    monkeypatch.setenv("RFQ_FILL_SCREENING", "true")
    async def brief(_col, _p):
        return {"subject": "RFQ_X", "text": "Target Group:\n* Women only\n* Aged 18-60 years\nThanks"}
    monkeypatch.setattr(rfq_targeting, "find_brief", brief)
    client = _Client()
    pid = ObjectId()
    sets = asyncio.run(qa.fill({"_id": pid, "countryCode": "IN", "qualification": {}}, client))
    assert sets["qualification"]["genders"] == ["f"] and sets["qualificationSource"]["subject"] == "RFQ_X"
    flt, upd = client["email_automation"]["projects"].updates[0]
    assert flt == {"_id": pid, "qualificationManual": {"$ne": True}}       # a manual save in between wins
    assert client["email_automation"]["projects_qualification_backup_auto"].inserts[0]["projectId"] == pid


def test_no_email_no_change(monkeypatch):
    async def brief(_col, _p):
        return None
    monkeypatch.setattr(rfq_targeting, "find_brief", brief)
    client = _Client()
    assert asyncio.run(qa.fill({"_id": ObjectId(), "qualification": {}}, client)) is None
    # remembered, so the 30-min job looks again only after 6 h
    assert "qualificationAutofillCheckedAt" in client["email_automation"]["projects"].updates[0][1]["$set"]
