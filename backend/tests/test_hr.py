"""HR: applications from info@ -> candidates (owner 2027-01-01)."""
import types
from datetime import datetime, timedelta

import pytest

from hr import intake, profile, resume as R, store as S
from tests._fakemongo import FakeDB

RESUME = """Asha Rao
Bengaluru | asha.rao@gmail.com | +91 98765 43210 | linkedin.com/in/asharao
SUMMARY
Analyst with two years in consumer research.
EDUCATION
B.Sc Statistics, Christ University, 2022
WORK EXPERIENCE
Analyst, Acme, 2022 - 2024
SKILLS
SQL, Python, SPSS
"""
NOW = datetime.utcnow()


class Files:
    def __init__(self):
        self.kept = {}

    def put(self, data, **kw):
        k = len(self.kept) + 1
        self.kept[k] = data
        return k

    def delete(self, k):
        self.kept.pop(k, None)


@pytest.fixture
def d():
    db = FakeDB()
    S.setup(db)
    return db


def mail(i="m1", frm="asha.rao@gmail.com", name="Asha Rao", subject="Application: Data Analyst", body="Please find my resume attached.",
         text=RESUME, fn="Asha_Resume.pdf", at=NOW, labels=(), data=b"pdf"):
    return {"id": i, "thread": "t", "labels": list(labels), "from_name": name, "from": frm, "subject": subject, "message_id": "<x>", "received_at": at,
            "body": body, "files": [{"filename": fn, "mime": "application/pdf", "data": data, "text": text, "scanned": False}] if fn else []}


@pytest.mark.parametrize("frm,subject,body,docs,want", [
    ("a@gmail.com", "Application: Data Analyst", "", [("x.pdf", RESUME)], "applicant"),
    ("a@gmail.com", "hello", "", [("dataanalysis.pdf", RESUME)], "applicant"),
    ("a@gmail.com", "cv", "", [("my cv.pdf", "")], "applicant"),
    ("a@gmail.com", "Application: Research Intern", "I am writing to apply for the internship", [], "applicant"),
    ("a@gmail.com", "Re: PHP & SQL Developer", "My resume is with you", [], "review"),
    ("hr@agency.in", "Internship partnership", "We are a staffing firm, our candidates are ready.", [], "review"),
    ("x@axisbank.com", "Application for statement", "", [("resume.pdf", RESUME)], "no"),
    ("x@mailerdaemon.mta.salesforce.com", "Undeliverable: Application: Data Analyst", "", [], "no"),
    ("x@ipsos.com", "RE: RFQ Germany", "Please see the work order", [("WorkOrder.pdf", "Education level quota\nCompletes 500\nContact a@ipsos.com")], "no"),
    ("a@gmail.com", "General application – Market Research Intern", "I am interested in your work.", [], "applicant"),
    ("x@college.edu.in", "Request for internship opportunity", "Our students", [], "review"),
    ("x@sis.com", "SIS Quotation RE: RFQ #10528", "", [("Resume of Experience.doc", "")], "review"),
    ("a@gmail.com", "Business Development Executive | Bengaluru", "", [("Soham.pdf", "B2B business development")], "review"),
    ("x@tecxar.io", "PHP expertise", "We are an IT firm", [("Profile.pdf", "Our services\nExperience\nClients\nmail@tecxar.io")], "no"),
])
def test_classify(frm, subject, body, docs, want):
    assert R.classify(frm, subject, body, [{"filename": f, "text": t} for f, t in docs])[0] == want


def test_phone_and_names():
    assert R.phones("Call 098765 43210 or +44 20 7946 0958, 2019 - 2023, 9876543210") == ["+919876543210", "+442079460958"]
    assert R.clean_name('"ASHA RAO" <a@b.c>') == "Asha Rao"


def test_forwarded_resume_belongs_to_the_person_in_it():
    who = R.identity("Susanta", "susanta@surveyfieldwork.com", RESUME)
    assert who["emails"] == ["asha.rao@gmail.com"] and who["name"] == "Asha Rao" and not who["sender_is_candidate"]


def test_name_comes_from_the_resume_when_the_sender_has_none():
    assert R.identity("", "asha.rao@gmail.com", RESUME)["name"] == "Asha Rao"
    who = R.identity("Ayushi V", "ayushi@agency.in", "AJAY D\nCareer Objective\nFull stack developer")
    assert who["name"] == "Ajay D" and who["emails"] == [] and not who["sender_is_candidate"]


def test_intern_beats_data_analyst(d):
    jobs = d["jobs"].find({})
    assert R.match_job(jobs, "Data Analytics Internship") == "research-intern"
    assert R.match_job(jobs, "Application: Data Analyst – Insights") == "data-analyst"
    assert R.match_job(jobs, "General application", "Asha.pdf", "interest in survey programming") == "survey-programmer"
    assert R.match_job(jobs, "International sales") is None


def test_one_person_two_applications_and_rerun_is_safe(d):
    f = Files()
    for _ in range(2):
        assert intake.store(mail(), d, f) == "applicant"
    intake.store(mail("m2", subject="Application: Survey Programmer", at=NOW + timedelta(hours=1)), d, f)
    cands = d["candidates"].find({})
    assert len(cands) == 1 and len(d["applications"].find({})) == 2
    c = cands[0]
    assert c["applications"] == 2 and c["job_id"] == "survey-programmer" and c["phones"] == ["+919876543210"]
    assert len(c["files"]) == 1                         # the same file is listed once


def test_old_mail_goes_to_past_and_comes_back_when_they_reapply(d):
    f = Files()
    intake.store(mail(at=NOW - timedelta(days=900)), d, f)
    assert d["candidates"].find_one({})["stage"] == "past"
    intake.store(mail("m2"), d, f)
    assert d["candidates"].find_one({})["stage"] == "new"


def test_reply_is_added_to_the_candidate(d):
    f = Files()
    intake.store(mail(), d, f)
    assert intake.store(mail("m2", subject="Re: Interview", body="Thursday works", fn=None), d, f) == "reply"
    c = d["candidates"].find_one({})
    assert c["applications"] == 1 and "Thursday works" in c["history"][-1]["text"]


def test_acknowledgement_only_when_on_and_only_new_mail(d, monkeypatch):
    sent = []
    monkeypatch.setattr(intake, "send", lambda to, *a: sent.append(to))
    f = Files()
    intake.store(mail("a", frm="a@gmail.com", text="", fn="a resume.pdf"), d, f)
    d["settings"].insert_one({"_id": "ack", "on": True, "since": NOW})
    intake.store(mail("b", frm="b@gmail.com", text="", fn="b resume.pdf", at=NOW - timedelta(days=1)), d, f)
    intake.store(mail("c", frm="c@gmail.com", text="", fn="c resume.pdf", at=NOW + timedelta(minutes=1), labels=["SPAM"]), d, f)
    assert sent == []
    for i in ("e", "f"):
        intake.store(mail(i, frm="e@gmail.com", text="", fn="e resume.pdf", at=NOW + timedelta(minutes=1)), d, f)
    assert sent == ["e@gmail.com"]


def test_profile_keeps_edits_and_checks_codes(d):
    intake.store(mail(), d, Files())
    d["candidates"].update_one({}, {"$set": {"edited": ["city"], "profile": {"city": "Pune"}}})
    c = d["candidates"].find_one({})
    data = {"kind": "applicant", "name": "ASHA RAO", "city": "Bengaluru", "experience_years": 2, "skills": ["SQL"], "education": [], "languages": [],
            "job": "data-analyst", "fit": 80, "fit_reason": "x", "summary": "s"}
    assert profile.problems(data, {"data-analyst"}) == [] and profile.problems({**data, "job": "ceo", "fit": 120}, {"data-analyst"})
    profile.apply(d, c, data)
    c = d["candidates"].find_one({})
    assert c["profile"]["city"] == "Pune" and c["name"] == "Asha Rao" and c["fit"] == 80 and c["profile_status"] == "done"


def test_model_input_hides_contact_details(d):
    intake.store(mail(), d, Files())
    c = d["candidates"].find_one({})
    text = profile.build_input(c, d["applications"].find_one({}), d["jobs"].find({}))
    assert "asha.rao@gmail.com" not in text and "98765 43210" not in text and "SPSS" in text


def test_erase_does_not_come_back(d):
    f = Files()
    intake.store(mail(), d, f)
    S.erase(d, d["candidates"].find_one({}), f)
    assert not f.kept and not d["candidates"].find({}) and d["messages"].find_one({"_id": "m1"})["status"] == "erased"


def test_scans_are_read_only_for_likely_applicants():
    assert R.worth_ocr("a@gmail.com", "hello", "scan.pdf") and R.worth_ocr("a@x.edu", "Application: Intern", "scan.pdf")
    assert not R.worth_ocr("a@ipsos.com", "Panel partnership", "Agreement.pdf") and not R.worth_ocr("a@gmail.com", "Quotation", "q.pdf")


def test_docx_with_wrong_name_and_broken_file():
    assert R.read_file("x.pdf", b"not a pdf")[0] == ""
    assert "Hello" in R.read_file("x.doc", rb"{\rtf1 Hello\par World}")[0]
