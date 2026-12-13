"""Campaign: the ICP column decides the bucket, duplicates, and file upload (owner 2026-12-13)."""
import io
from datetime import datetime

import pytest
from bson import ObjectId

from leads import campaign_buckets as cb, campaign_duplicates as dup, campaign_upload as up, canonical_ingestion as ci
from tests._fakemongo import FakeDB

NOW = datetime(2026, 12, 13)
DEAD = {"dead@acme.com"}


@pytest.fixture(autouse=True)
def _rules(monkeypatch):
    monkeypatch.setattr(cb, "do_not_mail", lambda c: set(DEAD))
    monkeypatch.setattr(ci, "company_role", lambda d: {"bigclient.com": "Client"}.get(d))


def lead(**kw):
    return {"_id": ObjectId(), "email": "a@acme.com", "email_status": "Valid", "business": "Survey Fieldwork",
            "name": "Asha Rao", "first_name": "Asha", "last_name": "Rao", "company_name": "Acme", **kw}


def client(leads=(), queue=(), sends=()):
    c = {"email_automation": FakeDB(), "torpedo": FakeDB()}
    for d in leads:
        c["email_automation"]["leads_enriched"].insert_one(d)
    for b in cb.LABEL:
        c["torpedo"]["outreach_campaigns_v2"].insert_one({"campaign_id": f"c-{b}", "business": b, "is_active": True})
    for r in queue:
        c["torpedo"]["outreach_leads_v2"].insert_one({"current_step": 0, **r})
    for s in sends:
        c["torpedo"]["outreach_sends_v2"].insert_one({"status": "sent", **s})
    return c


def rows(c):
    return {(r["email"], r["campaign_id"]): r["workflow_status"] for r in c["torpedo"]["outreach_leads_v2"].docs}


# --- the bucket rule --------------------------------------------------------
@pytest.mark.parametrize("value,want", [
    ("Survey Fieldwork", "sfw"), ("SFW", "sfw"), ("survey_fieldwork", "sfw"), ("Survey Fieldwork (SFW)", "sfw"),
    ("Cogentix Research", "cogentix"), ("cogentix", "cogentix"), ("BIMwave", "bimwave"), ("bim", "bimwave"),
    ("C", "bimwave"), ("", None), (None, None), ("Unassigned", None), ("Both", None)])
def test_icp_names(value, want):
    assert cb.parse_icp(value) == want


@pytest.mark.parametrize("change,mailed,proven,want", [
    ({}, (), False, "sfw"),
    ({"business": "BIMwave", "classification_basket": "A", "icp_segment": "survey_fieldwork"}, (), False, "bimwave"),
    ({"business": None, "classification_basket": "A"}, (), False, "needs_icp"),
    ({"email": None}, (), False, "no_email"),
    ({"email_status": "Predicted"}, (), False, "check_email"),
    ({"email_status": "Predicted"}, ("sfw",), True, "sfw"),
    ({"email_status": "Unknown", "verification_status_inhouse": "inhouse:valid"}, (), False, "sfw"),
    ({}, ("bimwave",), True, "mailed_other"),
    ({}, ("bimwave", "sfw"), True, "sfw"),
    ({"email": "dead@acme.com"}, (), False, "blocked"),
    ({"email": "x@bigclient.com"}, (), False, "blocked"),
    ({"segment": "vendor"}, (), False, "blocked"),
    ({"cold_outreach_blocked": True}, (), False, "blocked"),
    ({"mail_two_way": True}, (), False, "blocked"),
    ({"lead_status": "Negative"}, (), False, "blocked"),
    ({"junk": {"reason": "bounced"}}, (), False, "sfw"),       # a new verified address replaced the bounced one
    ({"junk": {"reason": "personal_email"}}, (), False, "blocked"),
    ({"business": "No fit"}, (), False, "blocked"),
])
def test_route(change, mailed, proven, want):
    assert cb.route(lead(**change), DEAD, mailed, proven)[0] == want


def test_sync_moves_people_to_the_bucket_the_icp_says():
    c = client([lead(email="new@acme.com"), lead(email="wrong@acme.com"), lead(email="noicp@acme.com", business="")],
               [{"email": "wrong@acme.com", "campaign_id": "c-bimwave", "workflow_status": "not_started"},
                {"email": "noicp@acme.com", "campaign_id": "c-sfw", "workflow_status": "in_sequence", "current_step": 1},
                {"email": "stranger@x.com", "campaign_id": "c-sfw", "workflow_status": "not_started"}])
    out = cb.sync(c, now=NOW)
    assert rows(c) == {("new@acme.com", "c-sfw"): "not_started",
                       ("wrong@acme.com", "c-bimwave"): "moved_to_correct_bucket",
                       ("wrong@acme.com", "c-sfw"): "not_started",
                       ("noicp@acme.com", "c-sfw"): cb.HELD, ("stranger@x.com", "c-sfw"): cb.HELD}
    assert out["buckets"] == {"sfw": 2, "needs_icp": 1}
    again = cb.sync(c, now=NOW)
    assert again["moves"] == {} and again["records_updated"] == 0


def test_dry_run_writes_nothing():
    c = client([lead()])
    out = cb.sync(c, apply=False, now=NOW)
    assert [x["action"] for x in out["changes"]] == ["added"]
    assert rows(c) == {} and "campaign_bucket" not in c["email_automation"]["leads_enriched"].docs[0]


def test_one_person_one_brand():
    c = client([lead()], sends=[{"email": "a@acme.com", "campaign_id": "c-bimwave"}])
    assert cb.sync(c, now=NOW)["buckets"] == {"mailed_other": 1}
    assert rows(c) == {}


def test_a_bounce_is_not_mail_received():
    c = client([lead(previous_emails=["old@acme.com"])],
               sends=[{"email": "old@acme.com", "campaign_id": "c-bimwave", "status": "bounced"}])
    assert cb.sync(c, now=NOW)["buckets"] == {"sfw": 1}


def test_giving_an_icp_puts_a_held_person_back_in_line():
    d = lead(business="")
    c = client([d], [{"email": "a@acme.com", "campaign_id": "c-sfw", "workflow_status": "not_started"}])
    cb.sync(c, now=NOW)
    assert rows(c) == {("a@acme.com", "c-sfw"): cb.HELD}
    cb.set_icp(c, [d["_id"]], "sfw", by="tester")
    assert rows(c) == {("a@acme.com", "c-sfw"): "not_started"}
    assert c["email_automation"]["leads_enriched"].docs[0]["campaign_status"] == "Queued"


def test_finished_and_stopped_people_are_left_alone():
    c = client([lead(email="done@acme.com"), lead(email="stop@acme.com")],
               [{"email": "done@acme.com", "campaign_id": "c-sfw", "workflow_status": "completed", "current_step": 4},
                {"email": "stop@acme.com", "campaign_id": "c-sfw", "workflow_status": "needs_human_intervention"}])
    assert cb.sync(c, now=NOW)["moves"] == {}


# --- duplicates -------------------------------------------------------------
def test_duplicates_by_linkedin_and_by_name_and_company():
    a = lead(linkedin_url="https://www.linkedin.com/in/Asha-Rao/")
    b = lead(email="asha@other.com", name="Asha R", first_name="Asha", last_name="R", company_name="Other",
             linkedin_url="http://in.linkedin.com/in/asha-rao?x=1")
    d = lead(email=None, email_status=None, first_name="ASHA", last_name="RAO", company_name="Acme Pvt. Ltd.")
    e = lead(email="z@zed.com", name="Zed Khan", first_name="Zed", last_name="Khan", company_name="Zed")
    groups = dup.find_groups([a, b, d, e])
    assert len(groups) == 1 and len(groups[0]["records"]) == 3 and not groups[0]["review"]


def test_same_name_with_two_profiles_is_left_for_a_person():
    g = dup.find_groups([lead(linkedin_url="linkedin.com/in/asha-1"),
                         lead(email="rao@acme.com", linkedin_url="linkedin.com/in/asha-2")])
    assert g[0]["review"] == "Different LinkedIn profiles"


def test_things_that_are_not_a_person_do_not_join_people():
    def person(name, **kw):
        return lead(**{"email": None, "first_name": "", "last_name": "", "name": name, **kw})
    assert dup.find_groups([  # a LinkedIn list of namesakes is not a profile
        person("Dave Harding", company_name="A One", linkedin_url="https://www.linkedin.com/pub/dir/Dave/Harding"),
        person("Alex Gardner", company_name="B Two", linkedin_url="https://www.linkedin.com/pub/dir/Alex/Gardner")]) == []
    assert dup.find_groups([person("Lodha BIM India", company_name="Lodha"), person("Lodha BIM India", company_name="Lodha")]) == []
    assert dup.find_groups([person("Nishanth", company_name="Square Data"), person("Nishanth", company_name="Square Data")]) == []
    # bad first and last name columns do not override the name
    assert dup.find_groups([person(n, first_name="Square", last_name="Data", company_name="Square Data")
                            for n in ("Sajini K", "Charlie T")]) == []


def test_two_names_on_one_profile_are_left_for_a_person():
    url = "https://www.linkedin.com/in/melissa-jain-1"
    g = dup.find_groups([lead(email="m@t.com", name="Melissa Jain", linkedin_url=url),
                         lead(email="g@t.com", name="Madhav Gupta", linkedin_url=url)])
    assert [x["review"] for x in g] == ["Different names"]


def test_merge_keeps_the_fullest_and_the_best_address():
    keep = lead(email="dead@acme.com", email_status="bounced", junk={"reason": "bounced"}, title="Head", phone="1",
                location="Pune", rfq_ids=["r1"])
    other = lead(email="good@acme.com", title="", linkedin_url="linkedin.com/in/asha", mail_two_way=True)
    c = client([keep, other], [{"email": "good@acme.com", "lead_id": str(other["_id"]), "campaign_id": "c-sfw",
                                "workflow_status": "completed"}])
    done = dup.merge(c, [{"records": [keep, other], "how": "name"}], by="t", now=NOW)
    docs = c["email_automation"]["leads_enriched"].docs
    assert done == {"people": 1, "records_removed": 1} and len(docs) == 1
    d = docs[0]
    assert d["_id"] == keep["_id"] and d["email"] == "good@acme.com" and d["email_status"] == "Valid"
    assert d["title"] == "Head" and d["linkedin_url"] and "junk" not in d and d["mail_two_way"] is True
    assert d["merged_emails"] == ["dead@acme.com"] and d["merged_ids"] == [str(other["_id"])]
    assert c["email_automation"][dup.ARCHIVE].docs[0]["record"]["email"] == "good@acme.com"
    assert c["torpedo"]["outreach_leads_v2"].docs[0]["lead_id"] == str(keep["_id"])
    assert d["campaign_bucket"] == "blocked"  # the copy had written to us


def test_a_merged_copy_does_not_come_back_or_overwrite_the_kept_record(monkeypatch):
    """2026-12-13: opening the old AI Database page copied leads_raw over again and did both."""
    u1, u2 = "https://www.linkedin.com/in/asha-rao", "https://in.linkedin.com/in/asha-rao"
    keep = lead(linkedin_url=u1, title="Head", raw_lead_id="raw1")
    other = lead(email="old@else.com", email_status="Unknown", linkedin_url=u2, title="", company_name="Else", raw_lead_id="raw2")
    c = client([keep, other])
    dup.merge(c, dup.find_groups(dup.all_records(c)))
    col = c["email_automation"]["leads_enriched"]
    d = col.docs[0]
    assert d["merged_linkedin"] == [u2] and d["merged_raw_ids"] == ["raw2"]
    monkeypatch.setattr(ci, "leads_enriched", col)
    for raw, key in (({"email": "old@else.com", "linkedin_url": u1, "title": "Old title"}, "raw9"),
                     ({"email": None, "linkedin_url": u2, "title": "Old title"}, "raw8"),
                     ({"email": "x@y.com", "linkedin_url": None, "title": "Old title"}, "raw2")):
        assert ci.sync_to_enriched(raw, key) == str(keep["_id"])
    assert len(col.docs) == 1 and col.docs[0]["title"] == "Head" and col.docs[0]["email"] == "a@acme.com"


def test_copies_with_two_icps_go_to_needs_icp():
    p = dup.plan_merge([lead(), lead(email="b@acme.com", business="BIMwave")], DEAD)
    assert p["icp_conflict"] and p["set"]["business"] == ""


# --- upload -----------------------------------------------------------------
def test_columns_are_matched_by_name_content_and_spelling():
    heads = ["Contact Person's Address", "First Name", "SURNAME", "Job Titel", "Organisation", "Profile", "Segment X"]
    body = [["a@x.com", "A", "B", "VP", "X", "https://linkedin.com/in/a-b", "Cogentix"]] * 3
    assert up.match_columns(heads, body) == {
        "email": heads[0], "first_name": heads[1], "last_name": heads[2], "title": heads[3],
        "company_name": heads[4], "linkedin_url": heads[5], "icp": heads[6]}


def test_our_own_download_matches_itself():
    from routers.campaign_records import EXPORT
    m = up.match_columns([c for c, _ in EXPORT], [["x"] * len(EXPORT)])
    assert m["email"] == "Email" and m["icp"] == "ICP" and m["email_status"] == "Email status"
    assert m["lead_id"] == "Record ID" and m["name"] == "Full name" and m["company_name"] == "Company"


def test_excel_and_csv_read_the_same():
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Email", "ICP", "Phone"])
    wb.active.append(["a@x.com", "BIMwave", 9198])
    buf = io.BytesIO()
    wb.save(buf)
    want = (["Email", "ICP", "Phone"], [["a@x.com", "BIMwave", "9198"]])
    assert up.read_table(buf.getvalue(), "Leads.XLSX") == want
    assert up.read_table("﻿Email;ICP;Phone\r\na@x.com;BIMwave;9198\r\n\r\n".encode(), "l.csv") == want


@pytest.mark.parametrize("data,name", [(b"", "a.csv"), (b"Email\n", "a.csv"), (b"x", "a.pdf"), (b"junk", "a.xlsx")])
def test_unusable_files_say_why(data, name):
    with pytest.raises(up.UploadError):
        up.read_table(data, name)


HEAD = ["Email", "Name", "Company", "ICP", "Title", "Email Status"]
MAP = {"email": "Email", "name": "Name", "company_name": "Company", "icp": "ICP", "title": "Title",
       "email_status": "Email Status"}


def test_plan_new_stored_repeated_and_unusable():
    stored = lead(business="", title="")
    c = client([stored, lead(email="client@bigclient.com", name="Cli Ent", first_name="Cli", last_name="Ent",
                             company_name="Big")])
    p = up.plan(c, HEAD, [
        ["A@ACME.com", "Asha Rao", "Acme", "Survey Fieldwork", "Head", ""],     # stored: gets the ICP and a title
        ["n@new.com", "Nia Roy", "New", "bimwave", "VP", "valid"],
        ["n@new.com", "Nia Roy", "New", "bimwave", "VP", "valid"],              # repeated
        ["", "Nia Roy", "New", "", "", ""],                                     # no email, no profile
        ["info@new.com", "", "New", "SFW", "", ""],
        ["client@bigclient.com", "Cli Ent", "Big", "SFW", "", ""],
        ["q@quo.com", "Quo Vadis", "Quo", "Weird", "", "valid"],
    ], MAP)
    s = p["summary"]
    assert (s["new"], s["already_stored"], s["repeated_in_file"], s["skipped"]) == (2, 2, 1, 2)
    assert p["updates"] == [(stored["_id"], {"title": "Head", "business": "Survey Fieldwork"})]
    assert s["buckets"] == {"bimwave": 1, "needs_icp": 1, "sfw": 1, "blocked": 1}
    assert {"value": "Weird", "n": 1, "icp": None} in p["icp_values"]
    p = up.plan(c, HEAD, [["q@quo.com", "Quo Vadis", "Quo", "Weird", "", "valid"]], MAP, {"Weird": "cogentix"})
    assert p["new"][0]["business"] == "Cogentix Research"


def test_fill_blanks_or_replace():
    old = {"email": "a@x.com", "title": "Head", "business": "BIMwave", "email_status": "Valid"}
    new = {"email": "b@x.com", "title": "VP", "phone": "1", "business": "Survey Fieldwork", "email_status": "Valid"}
    assert up._combine(old, new, False) == {"phone": "1", "business": "Survey Fieldwork"}
    assert up._combine(old, new, True) == {"email": "b@x.com", "title": "VP", "phone": "1", "business": "Survey Fieldwork"}


def test_an_email_that_belongs_to_someone_else_is_not_moved():
    a, b = lead(), lead(email="b@acme.com", name="Bo Li", first_name="Bo", last_name="Li")
    p = up.plan(client([a, b]), ["Record", "Email"], [[str(a["_id"]), "b@acme.com"]],
                {"lead_id": "Record", "email": "Email"}, replace=True)
    assert p["updates"] == []


def test_run_saves_and_places(monkeypatch):
    stored = lead(business="")
    c = client([stored])

    def ingest(rows_, source, detail):
        for r in rows_:
            c["email_automation"]["leads_enriched"].insert_one({"email": r["email"], "name": r.get("name")})
    monkeypatch.setattr(ci, "ingest_leads_bulk", ingest)
    p = up.plan(c, HEAD, [["a@acme.com", "Asha Rao", "Acme", "SFW", "", ""],
                          ["n@new.com", "Nia Roy", "New", "bimwave", "VP", "valid"]], MAP)
    monkeypatch.setattr(type(c["email_automation"]["leads_enriched"]), "find", _find_or, raising=True)
    out = up.run(c, p, "list.csv", by="t")
    assert (out["added"], out["updated"], out["not_saved"]) == (1, 1, 0)
    assert out["buckets"] == {"sfw": 1, "bimwave": 1}
    assert rows(c) == {("a@acme.com", "c-sfw"): "not_started", ("n@new.com", "c-bimwave"): "not_started"}


def _find_or(self, q=None, projection=None):
    import copy
    from tests._fakemongo import _Cursor, _match
    return _Cursor(copy.deepcopy(d) for d in self.docs if _match(d, q))


# --- the last check before a send -------------------------------------------
def test_gate_only_lets_the_records_icp_through(monkeypatch):
    from leads import company_fit, icp_check
    monkeypatch.setattr(company_fit, "lookup", lambda *a, **k: {"type": "brand", "name": "Acme"})
    c = client([lead(), lead(email="no@acme.com", business="")])
    assert icp_check.gate("a@acme.com", "sfw", "Acme", "Head", client=c)[0] == "send"
    assert icp_check.gate("a@acme.com", "bimwave", "Acme", "Head", client=c)[0] == "stop"
    assert icp_check.gate("no@acme.com", "sfw", "Acme", "Head", client=c)[0] == "hold"
    monkeypatch.setattr(company_fit, "lookup", lambda *a, **k: {"relationship": "client", "name": "Acme"})
    assert icp_check.gate("a@acme.com", "sfw", "Acme", "Head", client=c)[0] == "stop"


def test_every_campaign_route_needs_a_login():
    from routers.campaign_records import router
    from session_state import verify_session
    assert router.routes and all(any(d.call is verify_session for d in r.dependant.dependencies) for r in router.routes)


def test_record_filters():
    from routers.campaign_records import _query
    assert _query("", "", lead_status="Neutral")["lead_status"] == {"$in": ["Neutral", "", None]}
    assert _query("sfw", "", "", "", "Positive", "VP", "U.K.") == {
        "campaign_bucket": "sfw", "lead_status": "Positive", "seniority_level": "VP",
        "location": {"$regex": r"U\.K\.", "$options": "i"}}
