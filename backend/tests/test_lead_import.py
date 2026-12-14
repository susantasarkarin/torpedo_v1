"""Lead Import: a file or the Skrapp lists into leads_enriched, never duplicating or overwriting (owner 2026-12-13)."""
import io
import re
import sys
import types
from datetime import datetime, timedelta

import pytest
from bson import ObjectId

from leads import lead_import as li
from leads import skrapp_pull as sp
from tests._fakemongo import FakeCollection, FakeDB

NOW = datetime(2026, 12, 13, 10, 0)


def make_client(leads=()):
    c = {"email_automation": FakeDB()}
    for d in leads:
        c["email_automation"]["leads_enriched"].insert_one(d)
    return c


def col(c):
    return c["email_automation"]["leads_enriched"]


def rec(**kw):
    return {"_id": ObjectId(), "email": "a@acme.com", "name": "Asha Rao", "first_name": "Asha", "last_name": "Rao",
            "company_name": "Acme", **kw}


@pytest.fixture
def ingest(monkeypatch):
    """A stand-in for canonical_ingestion.ingest_leads_bulk with its skip rules: a shared
    mailbox without a LinkedIn profile, an unknown company, a repeat inside the batch."""
    state = types.SimpleNamespace(client=None, calls=[], fail=None)

    def ingest_leads_bulk(payloads, source, detail, icp_segment=None):
        from leads.system_addresses import rejection_reason
        state.calls.append((len(payloads), source, detail))
        if state.fail and state.fail(payloads):
            raise RuntimeError("database is down")
        leads, seen = col(state.client), set()
        for p in payloads:
            company = (p.get("company") or p.get("company_name") or "").strip()
            email = (p.get("email") or "").strip().lower() or None
            if company.lower() == "unknown":
                continue
            if email and rejection_reason(email) in ("role_address", "system_address"):
                if not p.get("linkedin_url"):
                    continue
                email = None
            key = email or p.get("linkedin_url")
            if not key or key in seen or (email and leads.find_one({"email": email})):
                continue
            seen.add(key)
            doc = {"email": email, "linkedin_url": p.get("linkedin_url"), "name": p.get("name"),
                   "first_name": p.get("first_name"), "last_name": p.get("last_name"), "company_name": company,
                   "title": p.get("title"), "email_status": "Unknown", "source": "csv", "created_at": NOW}
            leads.insert_one({k: v for k, v in doc.items() if v})

    mod = types.ModuleType("leads.canonical_ingestion")
    mod.ingest_leads_bulk = ingest_leads_bulk
    monkeypatch.setitem(sys.modules, "leads.canonical_ingestion", mod)
    return state


# --- reading files ------------------------------------------------------------
SKRAPP_HEAD = ["First Name", "Last Name", "Full Name", "Title", "Email", "Email Status", "Company", "Company Website",
               "Company Industry", "Company Size", "Company Founded", "Company HQ", "Location", "LinkedIn URL"]
SKRAPP_ROW = ["Asha", "Rao", "Asha Rao", "Head of Research", "asha@acme.com", "valid", "Acme", "https://www.acme.com/",
              "Market Research", "51-200", "2009", "Pune, India", "Pune", "https://www.linkedin.com/in/asha-rao"]


def test_csv_xlsx_and_xls_read_the_same(monkeypatch):
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Email", "Business unit", "Phone"])
    wb.active.append(["a@x.com", "BIMwave", 9198])
    buf = io.BytesIO()
    wb.save(buf)
    want = (["Email", "Business unit", "Phone"], [["a@x.com", "BIMwave", "9198"]])
    assert li.read_table(buf.getvalue(), "Leads.XLSX") == want
    assert li.read_table("﻿Email;Business unit;Phone\r\na@x.com;BIMwave;9198\r\n\r\n".encode(), "l.csv") == want

    class Cell:
        def __init__(self, ctype, value):
            self.ctype, self.value = ctype, value

    class Sheet:
        nrows = 3
        _rows = [[Cell(1, "Email"), Cell(1, "Business unit"), Cell(1, "Phone")],
                 [Cell(1, "a@x.com"), Cell(1, "BIMwave"), Cell(2, 9198.0)], [Cell(0, ""), Cell(0, ""), Cell(0, "")]]

        def row(self, i):
            return self._rows[i]

    xlrd = types.ModuleType("xlrd")
    xlrd.open_workbook = lambda file_contents: types.SimpleNamespace(sheets=lambda: [Sheet()], datemode=0)
    monkeypatch.setitem(sys.modules, "xlrd", xlrd)
    assert li.read_table(b"\xd0\xcf\x11\xe0 old excel", "Leads.xls") == want


def test_a_text_export_saved_as_xls_is_still_read(monkeypatch):
    xlrd = types.ModuleType("xlrd")

    def bad(file_contents):
        raise ValueError("not an excel file")
    xlrd.open_workbook = bad
    monkeypatch.setitem(sys.modules, "xlrd", xlrd)
    assert li.read_table(b"Email,Name\na@x.com,Asha Rao\n", "export.xls")[1] == [["a@x.com", "Asha Rao"]]


@pytest.mark.parametrize("data,name", [(b"", "a.csv"), (b"Email\n", "a.csv"), (b"x", "a.pdf"), (b"junk", "a.xlsx")])
def test_unusable_files_say_why(data, name):
    with pytest.raises(li.UploadError):
        li.read_table(data, name)


def test_a_skrapp_export_matches_every_column():
    m = li.match_columns(SKRAPP_HEAD, [SKRAPP_ROW] * 3)
    assert m == {"first_name": "First Name", "last_name": "Last Name", "name": "Full Name", "title": "Title",
                 "email": "Email", "email_status": "Email Status", "company_name": "Company",
                 "company_website": "Company Website", "company_industry": "Company Industry",
                 "company_size": "Company Size", "company_founded": "Company Founded",
                 "company_headquarters": "Company HQ", "location": "Location", "linkedin_url": "LinkedIn URL"}


def test_a_sales_leads_download_with_business_unit_matches_the_unit_not_the_basket():
    head = ["Lead", "Email", "Company", "Business Unit", "ICP", "Fit", "Reply", "Status"]
    m = li.match_columns(head, [["Asha Rao", "a@x.com", "Acme", "Cogentix Research", "B", "1", "", "Neutral"]] * 3)
    assert m["business"] == "Business Unit" and m["name"] == "Lead" and m["email"] == "Email"
    assert m["company_name"] == "Company" and "ICP" not in m.values()


def test_columns_are_matched_by_content_and_close_spelling():
    heads = ["Contact Person's Address", "SURNAME", "Job Titel", "Profile"]
    body = [["a@x.com", "B", "VP", "https://linkedin.com/in/a-b"]] * 3
    m = li.match_columns(heads, body)
    assert m["email"] == heads[0] and m["last_name"] == "SURNAME" and m["title"] == "Job Titel"
    assert m["linkedin_url"] == "Profile"


# --- business unit is never guessed ------------------------------------------
def test_business_unit_comes_from_the_file_or_a_person_only():
    at = {"email": 0, "business": 1}

    def one(raw, bmap=None, default=None):
        return li.clean_row(["a@x.com", raw], at, bmap or {}, default).get("business")

    assert one("Survey Fieldwork (SFW)") == "Survey Fieldwork"
    assert one("cogentix") == "Cogentix Research" and one("bim") == "BIMwave"
    assert one("Weird") is None and one("Weird", default="sfw") is None  # a value we don't know is not a blank
    assert one("", default="bimwave") == "BIMwave"                      # the chosen default is for blanks only
    assert one("") is None
    assert one("Weird", {"Weird": "cogentix"}) == "Cogentix Research"
    assert one("No fit") is None                                          # not one of the three units


# --- the plan -----------------------------------------------------------------
HEAD = ["Email", "Name", "Company", "Business unit", "Title", "Email Status", "LinkedIn"]
MAP = {"email": "Email", "name": "Name", "company_name": "Company", "business": "Business unit", "title": "Title",
       "email_status": "Email Status", "linkedin_url": "LinkedIn"}


def test_plan_counts_every_kind_of_row():
    stored = rec(title="")
    junk = rec(email="old@gone.com", name="Old Hand", first_name="Old", last_name="Hand", company_name="Gone",
               junk={"reason": "bounced"})
    kept = rec(email="kept@big.com", name="Kay Pee", first_name="Kay", last_name="Pee", company_name="Big",
               merged_emails=["kay@oldbig.com"], merged_linkedin=["https://www.linkedin.com/in/kay-pee"])
    c = make_client([stored, junk, kept])
    p = li.plan(c, HEAD, [
        ["A@ACME.com", "Asha Rao", "Acme", "Survey Fieldwork", "Head", "", ""],       # stored: gets title + unit
        ["n@new.com", "Nia Roy", "New", "bimwave", "VP", "valid", ""],
        ["n@new.com", "Nia Roy", "New", "bimwave", "VP", "valid", ""],                # repeated in the file
        ["", "Nia Roy", "New", "", "", "", ""],                                       # nothing to recognise
        ["info@new.com", "", "New", "SFW", "", "", ""],                               # shared mailbox, no person
        ["not-an-email", "Bo Lee", "New", "", "", "", ""],                            # bad address
        ["old@gone.com", "Old Hand", "Gone", "", "Dir", "", ""],                      # a hidden record: still the same person
        ["kay@oldbig.com", "Kay Pee", "Big", "", "", "", ""],                         # an address merged into another record
        ["", "Kay Pee", "Big", "", "", "", "linkedin.com/in/kay-pee"],                # a profile merged into another record
    ], MAP)
    s = p["summary"]
    assert (s["rows"], s["new"], s["already_stored"], s["repeated_in_file"]) == (9, 1, 3, 2)
    assert s["skipped"] == 3 and s["shared_mailbox"] == 1 and s["bad_email"] == 1
    assert s["skipped_why"]["No usable email and no LinkedIn profile"] == 2
    assert s["updated"] == 3  # Asha (title, unit), the hidden one (title), Kay (her profile, which was only merged)
    changes = {_id: ch for _id, ch, _ in p["dec"].updates}
    assert changes[stored["_id"]] == {"title": "Head", "business": "Survey Fieldwork"}
    assert changes[kept["_id"]] == {"linkedin_url": "https://www.linkedin.com/in/kay-pee"}
    assert changes[junk["_id"]] == {"title": "Dir"}
    assert {v["value"]: v["business"] for v in p["business_values"]} == {
        "Survey Fieldwork": "sfw", "bimwave": "bimwave", "SFW": "sfw"}
    assert p["business_blank"] == 5 and len(p["sample"]) == 4


def test_a_file_needs_an_email_or_linkedin_column():
    with pytest.raises(li.UploadError):
        li.plan(make_client(), ["Name"], [["Asha"]], {"name": "Name"})


def test_fill_blanks_or_replace():
    old = {"email": "a@x.com", "title": "Head", "business": "BIMwave", "email_status": "Valid"}
    new = {"email": "b@x.com", "title": "VP", "phone": "1", "business": "Survey Fieldwork", "email_status": "Valid",
           "email_source": "skrapp_list"}
    assert li.combine(old, new, False) == {"phone": "1"}  # the unit and every other filled field stay
    assert li.combine(old, new, True) == {"email": "b@x.com", "title": "VP", "phone": "1",
                                          "business": "Survey Fieldwork", "email_source": "skrapp_list"}
    assert li.combine({"business": ""}, {"business": "BIMwave"}, False) == {"business": "BIMwave"}
    # a status about another address is not copied; an unknown status is improved
    assert li.combine({"email": "a@x.com", "email_status": "Valid"},
                      {"email": "b@x.com", "email_status": "Invalid"}, False) == {}
    assert li.combine({"email": "a@x.com", "email_status": "Unknown"},
                      {"email": "a@x.com", "email_status": "Valid"}, False) == {"email_status": "Valid"}


def test_a_unit_marked_for_an_upload_wins_over_the_stored_one(ingest):
    a, b, d = (rec(email=f"{x}@acme.com", name=f"{x} Rao", first_name=x, last_name="Rao", title="Head", **kw)
               for x, kw in (("Asha", {"business": "BIMwave"}), ("Bela", {}), ("Dev", {"business": "Survey Fieldwork"})))
    for r in (a, b, d):
        r["email"] = r["email"].lower()
    c = make_client([a, b, d])
    ingest.client = c
    rows = [["asha@acme.com", "VP"], ["bela@acme.com", "VP"], ["dev@acme.com", "VP"]]
    p = li.plan(c, ["Email", "Title"], rows, {"email": "Email", "title": "Title"}, default_business="sfw")
    assert p["summary"]["unit_changed"] == 1 and p["summary"]["updated"] == 2
    li.run(c, p, "f.csv", by="sam")
    assert [(x["business"], x["title"]) for x in col(c).docs] == [("Survey Fieldwork", "Head")] * 3  # the title is kept
    assert col(c).docs[0]["business_how"] == "upload"
    assert li.match_columns(["Email", "BU"], [["a@x.com", "SFW"]])["business"] == "BU"


def test_an_email_that_belongs_to_someone_else_is_not_moved_even_when_replacing():
    asha = {"_id": ObjectId(), "name": "Asha Rao", "linkedin_url": "https://www.linkedin.com/in/asha", "company_name": "Acme"}
    bo = rec(email="b@acme.com", name="Bo Li", first_name="Bo", last_name="Li")
    c = make_client([asha, bo])
    p = li.plan(c, ["Email", "LinkedIn"], [["b@acme.com", ""], ["x@elsewhere.com", "linkedin.com/in/asha"]],
                {"email": "Email", "linkedin_url": "LinkedIn"}, replace=True)
    changes = {_id: ch for _id, ch, _ in p["dec"].updates}
    assert changes[asha["_id"]] == {"email": "x@elsewhere.com"}  # a free address: fine
    c = make_client([asha, bo])
    p = li.plan(c, ["Email", "LinkedIn"], [["b@acme.com", "linkedin.com/in/asha"]],
                {"email": "Email", "linkedin_url": "LinkedIn"}, replace=True)
    # the email finds Bo; Asha's profile is not Bo's to take: neither record is changed into the other
    changes = {_id: ch for _id, ch, _ in p["dec"].updates}
    assert list(changes) == [bo["_id"]] and "linkedin_url" not in changes[bo["_id"]]
    assert p["summary"]["new"] == 0


def test_run_saves_new_people_and_fills_the_stored(ingest):
    stored = rec(business="")
    c = make_client([stored])
    ingest.client = c
    rows = [["a@acme.com", "Asha Rao", "Acme", "SFW", "Head", "", ""],
            ["n@new.com", "Nia Roy", "New", "bimwave", "VP", "valid", "linkedin.com/in/nia"],
            ["u@x.com", "Una Xu", "Unknown", "cogentix", "", "", ""],           # the ingestion skips an unknown company
            ["r@x.com", "Ravi Ray", "RR", "", "", "", ""]]                       # no business unit in the file
    p = li.plan(c, HEAD, rows, MAP)
    out = li.run(c, p, "list.csv", by="susanta")
    assert (out["added"], out["updated"], out["not_saved"]) == (2, 1, 1)
    docs = {d.get("email"): d for d in col(c).docs}
    assert docs["a@acme.com"]["business"] == "Survey Fieldwork" and docs["a@acme.com"]["title"] == "Head"
    assert docs["a@acme.com"]["business_how"] == "upload" and docs["a@acme.com"]["business_by"] == "susanta"
    assert docs["a@acme.com"]["upload_lists"] == [f"list.csv ({datetime.utcnow():%Y-%m-%d})"]
    assert docs["n@new.com"]["business"] == "BIMwave" and docs["n@new.com"]["email_status"] == "Valid"
    assert docs["n@new.com"]["upload_lists"] and "u@x.com" not in docs
    assert "business" not in docs["r@x.com"] and "business_how" not in docs["r@x.com"]  # never guessed
    assert len(col(c).docs) == 3


def test_uploading_the_same_file_twice_adds_nobody_and_overwrites_nothing(ingest):
    c = make_client()
    ingest.client = c
    rows = [["n@new.com", "Nia Roy", "New", "bimwave", "VP", "valid", ""]]
    li.run(c, li.plan(c, HEAD, rows, MAP), "f.csv")
    col(c).docs[0]["title"] = "CEO"  # a person edited it meanwhile
    out = li.run(c, li.plan(c, HEAD, rows, MAP), "f.csv")
    assert (out["added"], len(col(c).docs), col(c).docs[0]["title"]) == (0, 1, "CEO")


def test_replace_overwrites_only_when_asked(ingest):
    c = make_client([rec(title="Head", business="BIMwave")])
    ingest.client = c
    rows = [["a@acme.com", "Asha Rao", "Acme", "sfw", "VP", "", ""]]
    li.run(c, li.plan(c, HEAD, rows, MAP), "f.csv")
    assert (col(c).docs[0]["title"], col(c).docs[0]["business"]) == ("Head", "Survey Fieldwork")  # the unit marked in the file wins
    li.run(c, li.plan(c, HEAD, rows, MAP, replace=True), "f.csv")
    assert (col(c).docs[0]["title"], col(c).docs[0]["business"]) == ("VP", "Survey Fieldwork")


# --- Skrapp -------------------------------------------------------------------
def person(i, **kw):
    return {"id": str(i), "name": f"Pat{i} Roe{i}", "first_n": f"Pat{i}", "last_n": f"Roe{i}", "email": f"p{i}@co{i}.com",
            "email_status": "valid", "title": "Head", "company": f"Co{i}", "domain": f"co{i}.com",
            "linkedin_url": f"in/pat{i}", "location": "Pune", "company_industry": "Research", "company_founded": 2001,
            "company_size": "11-50", "company_hq": {"city": "Pune", "state": "MH", "country": "India"}, **kw}


class FakeSkrapp:
    """Lists and their people newest first, paged like the real API."""

    def __init__(self, lists):
        self.lists = lists  # {id: {"name": ..., "people": [..newest first..]}}
        self.calls = []

    def get(self, url, params, key):
        self.calls.append((url.rsplit("/api/v2", 1)[1], dict(params)))
        if url.endswith("/account-lists"):
            return [{"id": i, "name": v["name"], "type": "leads"} for i, v in self.lists.items()] if params["page"] == 1 else []
        lid = re.search(r"/list/([^/]+)/leads", url).group(1)
        people, start, size = self.lists[lid]["people"], int(params.get("start") or 0), int(params["size"])
        nxt = start + size
        return {"data": people[start:nxt], "next_start": str(nxt) if nxt < len(people) else None}

    def leads_calls(self):
        return [p for u, p in self.calls if "/leads" in u]


@pytest.fixture
def skrapp(monkeypatch, ingest):
    c = make_client()
    ingest.client = c
    api = FakeSkrapp({"L1": {"name": "Research heads", "people": [person(i) for i in range(60, 0, -1)]}})
    monkeypatch.setattr(sp, "_get", api.get)
    from leads import skrapp_client
    monkeypatch.setattr(skrapp_client, "keys", lambda client: ["secret"])
    return types.SimpleNamespace(c=c, api=api, ingest=ingest)


def mark(c, lid="L1"):
    return (c["email_automation"][sp.STATE].find_one({"_id": lid}) or {}).get("last_id")


def test_first_pull_pages_down_and_keeps_a_high_water_mark(skrapp):
    r = sp.pull(skrapp.c)
    assert r["started"] and r["new"] == 60 and r["error"] is None
    assert [p["size"] for p in skrapp.api.leads_calls()] == [25, 500]
    assert mark(skrapp.c) == 60 and len(col(skrapp.c).docs) == 60
    d = next(x for x in col(skrapp.c).docs if x["email"] == "p7@co7.com")
    assert d["email_source"] == "skrapp_list" and d["email_status"] == "Valid" and d["skrapp_email_status"] == "valid"
    assert d["skrapp_lists"] == ["Research heads"] and d["skrapp_imported_at"]
    assert d["linkedin_url"] == "https://www.linkedin.com/in/pat7" and d["company_headquarters"] == "Pune, MH, India"
    assert d["company_domain"] == "co7.com" and d["company_founded"] == "2001"
    run = skrapp.c["email_automation"][sp.STATE].find_one({"_id": sp.RUN})
    assert run["running"] is False and run["last_new"] == 60 and run["last_error"] is None


def test_a_quiet_run_is_one_small_get_per_list_and_reads_no_records(skrapp, monkeypatch):
    sp.pull(skrapp.c)
    skrapp.api.calls.clear()
    reads = []
    real = FakeCollection.find
    monkeypatch.setattr(FakeCollection, "find", lambda self, q=None, projection=None: (
        reads.append(1) if self is col(skrapp.c) else None) or real(self, q, projection))
    r = sp.pull(skrapp.c)
    assert r["new"] == 0 and not reads
    assert [u for u, _ in skrapp.api.calls] == ["/account-lists", "/list/L1/leads"]
    assert skrapp.api.leads_calls() == [{"size": 25}]


def test_only_people_newer_than_the_mark_are_read_and_saved(skrapp):
    sp.pull(skrapp.c)
    skrapp.api.lists["L1"]["people"][:0] = [person(63), person(62), person(61)]
    skrapp.api.calls.clear()
    r = sp.pull(skrapp.c)
    assert r["new"] == 3 and mark(skrapp.c) == 63 and len(col(skrapp.c).docs) == 63
    assert skrapp.api.leads_calls() == [{"size": 25}]  # the one look had the three and then an old person


def test_a_crash_leaves_the_mark_and_the_repeat_adds_nobody_twice(skrapp, monkeypatch):
    monkeypatch.setattr(sp, "CHUNK", 20)
    skrapp.ingest.fail = lambda payloads: len(skrapp.ingest.calls) == 3  # the third batch of 20 fails
    r = sp.pull(skrapp.c)
    assert "database is down" in r["error"]
    assert mark(skrapp.c) == 40 and len(col(skrapp.c).docs) == 40  # oldest first: ids 1..40 are saved, the mark follows
    state = skrapp.c["email_automation"][sp.STATE].find_one({"_id": sp.RUN})
    assert state["running"] is False and "database is down" in state["last_error"]
    skrapp.ingest.fail = None
    r = sp.pull(skrapp.c)
    assert r["new"] == 20 and mark(skrapp.c) == 60 and len(col(skrapp.c).docs) == 60
    assert len({d["email"] for d in col(skrapp.c).docs}) == 60


def test_the_mark_does_not_move_when_the_first_batch_fails(skrapp):
    skrapp.ingest.fail = lambda payloads: True
    sp.pull(skrapp.c)
    assert mark(skrapp.c) is None and not col(skrapp.c).docs
    skrapp.ingest.fail = None
    assert sp.pull(skrapp.c)["new"] == 60


def test_one_failed_list_does_not_stop_the_others(skrapp, monkeypatch):
    skrapp.api.lists["L2"] = {"name": "Second", "people": [person(1000, name="Zed Zim", email="z@zim.com")]}
    real = skrapp.api.get

    def get(url, params, key):
        if "/list/L1/" in url:
            raise sp.ListError("Skrapp answered HTTP 500")
        return real(url, params, key)
    monkeypatch.setattr(sp, "_get", get)
    r = sp.pull(skrapp.c)
    assert r["new"] == 1 and "Research heads" in r["error"] and mark(skrapp.c, "L2") == 1000


@pytest.mark.parametrize("code,text", [(429, "429"), (401, "401"), (403, "403")])
def test_a_refusal_ends_the_run_with_a_clear_message(skrapp, monkeypatch, code, text):
    seen = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        seen["timeout"] = timeout
        return types.SimpleNamespace(status_code=code, json=lambda: {})
    monkeypatch.setattr(sp.requests, "get", fake_get)
    monkeypatch.setattr(sp, "_get", _real_get)
    r = sp.pull(skrapp.c)
    assert text in r["error"] and seen["timeout"]
    assert sp.is_running(skrapp.c) is False


_real_get = sp._get  # the module's own, captured before any test replaces it


def test_nobody_is_added_for_an_address_skrapp_calls_invalid(skrapp):
    skrapp.api.lists["L1"]["people"] = [
        person(5, email="bad@x.com", email_status="invalid"),                           # no address, keeps the profile
        person(4, email="gone@x.com", email_status="nok", linkedin_url=""),              # no address and no profile
        person(3, email="not-an-address", linkedin_url=""),                             # not an address at all
        person(2, email_status="oka"), person(1, email_status="catch-all")]
    r = sp.pull(skrapp.c)
    docs = {d["name"]: d for d in col(skrapp.c).docs}
    assert "email" not in docs["Pat5 Roe5"] and docs["Pat5 Roe5"]["linkedin_url"].endswith("/in/pat5")
    assert "Pat4 Roe4" not in docs and "Pat3 Roe3" not in docs
    assert docs["Pat2 Roe2"]["email_status"] == "Unknown" and docs["Pat1 Roe1"]["email_status"] == "Catch-All"
    assert r["new"] == 3 and r["not_saved"] == 2 and mark(skrapp.c) == 5  # the unusable ones are not asked for again
    assert sp.pull(skrapp.c)["new"] == 0


def test_a_person_the_ingestion_skips_is_not_retried_for_ever(skrapp):
    skrapp.api.lists["L1"]["people"] = [
        person(3, email="info@acme.com", linkedin_url=""),             # a shared mailbox and nobody else
        person(2, company="Unknown"),                                  # the ingestion drops an unknown company
        person(1)]
    r = sp.pull(skrapp.c)
    assert r["new"] == 1 and r["not_saved"] == 2 and r["error"] is None and mark(skrapp.c) == 3
    again = sp.pull(skrapp.c)
    assert again["new"] == 0 and again["not_saved"] == 0 and len(col(skrapp.c).docs) == 1


def test_a_stored_person_is_filled_never_duplicated_or_overwritten(skrapp):
    mine = rec(email="p7@co7.com", name="Pat7 Roe7", first_name="Pat7", last_name="Roe7", company_name="Co7", title="CEO",
               business="BIMwave", email_status="Valid")
    hidden = rec(email="p8@co8.com", name="Pat8 Roe8", first_name="Pat8", last_name="Roe8", company_name="Co8",
                 superseded_by=ObjectId())
    merged = rec(email="keep@co9.com", name="Pat9 Roe9", first_name="Pat9", last_name="Roe9", company_name="Co9",
                 merged_emails=["p9@co9.com"])
    for d in (mine, hidden, merged):
        col(skrapp.c).insert_one(d)
    skrapp.c["email_automation"][sp.STATE].insert_one({"_id": "L1", "name": "Research heads", "business": "cogentix"})
    skrapp.api.lists["L1"]["people"] = [person(i) for i in (9, 8, 7)]
    r = sp.pull(skrapp.c)
    assert r["new"] == 0 and len(col(skrapp.c).docs) == 3
    by = {x["_id"]: x for x in col(skrapp.c).docs}
    d = by[mine["_id"]]
    assert d["title"] == "CEO" and d["business"] == "BIMwave"  # kept
    assert d["location"] == "Pune" and d["company_industry"] == "Research"  # blanks filled
    assert d["skrapp_lists"] == ["Research heads"] and d["skrapp_imported_at"]
    assert by[merged["_id"]]["email"] == "keep@co9.com" and by[merged["_id"]]["skrapp_lists"] == ["Research heads"]
    assert by[hidden["_id"]]["business"] == by[merged["_id"]]["business"] == "Cogentix Research"  # the list's unit fills blanks
    assert by[hidden["_id"]]["business_how"] == "skrapp list"


def test_a_skrapp_address_or_profile_that_is_another_records_does_not_crash_the_batch(skrapp):
    # the address is Bo's; the profile is stored on Asha, who has no address
    asha = {"_id": ObjectId(), "name": "Pat5 Roe5", "linkedin_url": "https://www.linkedin.com/in/pat5", "company_name": "Co5"}
    bo = rec(email="p5@co5.com", name="Bo Li", first_name="Bo", last_name="Li", company_name="Elsewhere")
    col(skrapp.c).insert_one(asha)
    col(skrapp.c).insert_one(bo)
    skrapp.api.lists["L1"]["people"] = [person(6), person(5)]
    r = sp.pull(skrapp.c)
    assert r["error"] is None and r["new"] == 1 and mark(skrapp.c) == 6
    by = {x["_id"]: x for x in col(skrapp.c).docs}
    assert "email" not in by[asha["_id"]] and "skrapp_lists" not in by[asha["_id"]]  # the address is Bo's: Asha untouched
    assert by[bo["_id"]]["skrapp_lists"] == ["Research heads"] and "linkedin_url" not in by[bo["_id"]]  # her profile stays Asha's
    assert len(col(skrapp.c).docs) == 3


def test_a_sales_navigator_link_identifies_a_person(skrapp):
    sales = lambda n: f"sales/people/ACwAA{n}xYz,NAME_SEARCH,q1"
    a = {"_id": ObjectId(), "name": "Old Name", "linkedin_url": "https://linkedin.com/sales/people/ACwAA3xYz,OTHER,z9", "company_name": "Was"}
    b = rec(email="pat2@co2.com", name="Pat2 Roe2", first_name="Pat2", last_name="Roe2", company_name="Co2",
            linkedin_url="https://www.linkedin.com/in/pat-two")
    for d in (a, b):
        col(skrapp.c).insert_one(d)
    skrapp.api.lists["L1"]["people"] = [person(i, email="", email_status="", linkedin_url=sales(i)) for i in (3, 2, 1)]
    r = sp.pull(skrapp.c)
    assert r["new"] == 1 and r["not_saved"] == 0 and len(col(skrapp.c).docs) == 3
    by = {d["name"]: d for d in col(skrapp.c).docs}
    assert by["Pat1 Roe1"]["linkedin_url"] == "https://www.linkedin.com/sales/people/ACwAA1xYz"  # new, the id's case kept
    assert by["Old Name"]["location"] == "Pune" and by["Old Name"]["linkedin_url"] == a["linkedin_url"]  # same id, other link
    assert by["Pat2 Roe2"]["linkedin_url"].endswith("/in/pat-two")  # same name and company: not a second person
    assert sp.pull(skrapp.c)["new"] == 0
    public, nav = {"linkedin_url": b["linkedin_url"]}, {"linkedin_url": "https://www.linkedin.com/sales/people/ACwAA2xYz"}
    assert li.combine(public, nav, True) == {} and li.combine(nav, public, True) == public


def test_one_person_in_two_lists_is_one_record_with_both_lists(skrapp):
    skrapp.api.lists["L1"]["people"] = [person(2), person(1)]
    skrapp.api.lists["L2"] = {"name": "Other list", "people": [person(1, id="900")]}
    r = sp.pull(skrapp.c)
    assert r["new"] == 2 and len(col(skrapp.c).docs) == 2
    d = next(x for x in col(skrapp.c).docs if x["email"] == "p1@co1.com")
    assert sorted(d["skrapp_lists"]) == ["Other list", "Research heads"]


def test_the_same_person_twice_in_one_list_is_saved_once(skrapp):
    twice = person(1, id="1", email="y@y.com")
    twice["name"], twice["linkedin_url"] = "Pat2 Roe2", "in/pat2"
    skrapp.api.lists["L1"]["people"] = [person(3, email="x@x.com"), person(2), twice]
    r = sp.pull(skrapp.c)
    assert len(col(skrapp.c).docs) == 2 and r["new"] == 2


def test_new_people_get_the_lists_business_unit_and_a_person_can_fill_the_rest(skrapp):
    mine = rec(email="p7@co7.com", name="Pat7 Roe7", company_name="Co7", skrapp_lists=["Research heads"], business="")
    other = rec(email="o@o.com", name="Oo Pee", company_name="O", skrapp_lists=["Research heads"], business="BIMwave")
    third = rec(email="t@t.com", name="Tee Tee", company_name="T", skrapp_lists=["Another"], business="")
    for d in (mine, other, third):
        col(skrapp.c).insert_one(d)
    out = sp.set_list_business(skrapp.c, "L1", "sfw", False, "susanta")
    assert out == {"business": "sfw", "updated": 0}  # nobody existing is touched without the choice
    skrapp.c["email_automation"][sp.STATE].update_one({"_id": "L1"}, {"$set": {"name": "Research heads"}})
    skrapp.api.lists["L1"]["people"] = [person(1)]
    sp.pull(skrapp.c)
    assert next(x for x in col(skrapp.c).docs if x["email"] == "p1@co1.com")["business"] == "Survey Fieldwork"
    out = sp.set_list_business(skrapp.c, "L1", "cogentix", True, "susanta")
    assert out == {"business": "cogentix", "updated": 1}  # only the blank one of this list (p1 already has a unit)
    by = {x["email"]: x for x in col(skrapp.c).docs}
    assert by["p7@co7.com"]["business"] == "Cogentix Research" and by["p7@co7.com"]["business_by"] == "susanta"
    assert by["o@o.com"]["business"] == "BIMwave" and by["t@t.com"]["business"] == ""
    assert by["p1@co1.com"]["business"] == "Survey Fieldwork"  # saved under the earlier choice, kept


def test_only_one_run_at_a_time_and_a_stale_claim_is_taken_over(skrapp):
    assert sp._claim(skrapp.c, NOW) is True
    assert sp._claim(skrapp.c, NOW + timedelta(minutes=5)) is False
    assert sp._claim(skrapp.c, NOW + timedelta(minutes=16)) is True
    skrapp.c["email_automation"][sp.STATE].update_one({"_id": sp.RUN}, {"$set": {"running": True, "beat_at": datetime.utcnow()}})
    assert sp.pull(skrapp.c)["started"] is False and not skrapp.api.calls


def test_lists_paging_stops_when_a_page_repeats(monkeypatch):
    page = [{"id": i, "name": f"L{i}"} for i in range(100)]
    calls = []
    monkeypatch.setattr(sp, "_get", lambda url, params, key: calls.append(params["page"]) or {"data": page, "total_count": 5000})
    assert len(sp.fetch_lists("k")) == 100 and calls == [1, 2]
    monkeypatch.setattr(sp, "_get", lambda url, params, key: {"data": [{"id": 1, "name": "A", "type": "companies"}]})
    assert sp.fetch_lists("k") == []  # a companies list has no people


def test_an_off_switch_and_no_key_do_nothing(monkeypatch):
    monkeypatch.setenv("SKRAPP_PULL_ENABLED", "false")
    assert sp.enabled() is False
    from leads import skrapp_client
    monkeypatch.setattr(skrapp_client, "keys", lambda client: [])
    assert sp.pull(make_client())["started"] is False


# --- the routes ---------------------------------------------------------------
@pytest.fixture
def routes(monkeypatch):
    from routers import lead_import as r
    c = make_client()
    monkeypatch.setattr(r, "get_client", lambda: c)
    monkeypatch.setattr(sp, "status", lambda client: {"configured": True, "credits_left": 5, "running": False,
                                                       "last_run_at": None, "last_new": 0, "last_error": None,
                                                       "every_minutes": 5, "lists": []})
    return types.SimpleNamespace(r=r, c=c)


def test_records_lists_only_this_pages_people_and_hides_the_hidden(routes):
    r, c = routes.r, routes.c
    kw = dict(page=1, limit=50, search="", business="", origin="", lead_status="", list="", sort_by=None, sort_order=None)
    docs = [rec(email="s@x.com", skrapp_imported_at=NOW, skrapp_lists=["A"], business="BIMwave", created_at=NOW),
            rec(email="f@x.com", name="Fay Ell", upload_lists=["f.csv (2026-12-13)"], created_at=NOW + timedelta(days=1)),
            rec(email="c@x.com", name="Cee Dee", source="csv_import", business="Cogentix Research", created_at=NOW - timedelta(days=1)),
            rec(email="g@x.com", name="Gmail Guy", source="gmail"),                       # not an import
            rec(email="j@x.com", name="Jun Ky", skrapp_imported_at=NOW, junk={"reason": "bounced"}),
            rec(email="v@x.com", name="Vee Dor", skrapp_imported_at=NOW, transferred_to_vendor_leads=True),
            rec(email="m@x.com", name="Mer Ged", skrapp_imported_at=NOW, superseded_by=ObjectId())]
    for d in docs:
        col(c).insert_one(d)
    out = r.records(**kw)
    assert out["total"] == 3 and out["pages"] == 1
    assert [d["email"] for d in out["leads"]] == ["f@x.com", "s@x.com", "c@x.com"]
    first, second = out["leads"][0], out["leads"][1]
    assert (first["origin"], first["business"], first["business_unit"], first["upload_lists"]) == (
        "file", "", "", ["f.csv (2026-12-13)"])
    assert (second["origin"], second["business_unit"], second["skrapp_lists"]) == ("skrapp", "bimwave", ["A"])
    assert isinstance(first["_id"], str)
    assert [d["email"] for d in r.records(**{**kw, "business": "none"})["leads"]] == ["f@x.com"]
    assert [d["email"] for d in r.records(**{**kw, "business": "cogentix"})["leads"]] == ["c@x.com"]
    assert [d["email"] for d in r.records(**{**kw, "origin": "skrapp"})["leads"]] == ["s@x.com"]
    assert sorted(d["email"] for d in r.records(**{**kw, "origin": "file"})["leads"]) == ["c@x.com", "f@x.com"]
    assert [d["email"] for d in r.records(**{**kw, "list": "A"})["leads"]] == ["s@x.com"]
    assert [d["email"] for d in r.records(**{**kw, "search": "fay"})["leads"]] == ["f@x.com"]
    with pytest.raises(Exception):
        r.records(**{**kw, "business": "other"})


def test_summary_counts_and_business_change_touches_only_the_chosen(routes):
    r, c = routes.r, routes.c
    a = rec(email="a@x.com", skrapp_imported_at=NOW, business="Survey Fieldwork")
    b = rec(email="b@x.com", name="Bee Cee", upload_lists=["f"], business="No fit")
    d = rec(email="d@x.com", name="Dee Dee", upload_lists=["f"])
    outside = rec(email="o@x.com", name="Oh Oh", source="gmail")
    for x in (a, b, d, outside):
        col(c).insert_one(x)
    s = r.summary()
    assert s["total"] == 3 and s["by_business"] == {"sfw": 1, "cogentix": 0, "bimwave": 0, "none": 2}
    assert s["by_origin"] == {"skrapp": 1, "file": 2} and s["skrapp"]["every_minutes"] == 5
    assert r.set_business({"ids": [str(b["_id"]), str(d["_id"])], "business": "bimwave"}, user="susanta") == {"updated": 2}
    by = {x["email"]: x for x in col(c).docs}
    assert by["b@x.com"]["business"] == "BIMwave" and by["d@x.com"]["business_how"] == "set by a person"
    assert by["d@x.com"]["business_by"] == "susanta" and by["a@x.com"]["business"] == "Survey Fieldwork"
    assert "business" not in by["o@x.com"]
    assert r.set_business({"ids": [str(d["_id"])], "business": ""}, user="susanta") == {"updated": 1}
    assert "business" not in {x["email"]: x for x in col(c).docs}["d@x.com"]
    for bad in ({"ids": [], "business": "sfw"}, {"ids": ["x"], "business": "sfw"},
                {"ids": [str(d["_id"])], "business": "zzz"}, {"ids": [str(ObjectId()) for _ in range(501)], "business": "sfw"}):
        with pytest.raises(Exception):
            r.set_business(bad, user="t")


def test_a_pull_that_is_already_running_is_not_started_twice(routes, monkeypatch):
    r = routes.r
    from fastapi import BackgroundTasks
    from leads import skrapp_client
    monkeypatch.setattr(skrapp_client, "keys", lambda client: ["secret"])
    tasks = BackgroundTasks()
    assert r.skrapp_pull(tasks) == {"started": True, "running": True} and len(tasks.tasks) == 1
    routes.c["email_automation"][sp.STATE].insert_one({"_id": sp.RUN, "running": True, "beat_at": datetime.utcnow()})
    tasks = BackgroundTasks()
    assert r.skrapp_pull(tasks) == {"started": False, "running": True} and not tasks.tasks


def test_a_file_preview_and_import_through_the_routes(routes, ingest):
    r, c = routes.r, routes.c
    ingest.client = c
    csv_bytes = "Email,Name,Company,Business Unit\na@x.com,Asha Rao,Acme,SFW\nb@x.com,Bo Li,Bee,\n".encode()
    upload = types.SimpleNamespace(file=io.BytesIO(csv_bytes), filename="people.csv")
    out = r.file_preview(file=upload, mapping="", icp_map="", default_business="cogentix", replace=False)
    assert out["summary"]["new"] == 2 and out["mapping"]["business"] == "Business Unit"
    assert out["business_blank"] == 1 and out["examples"]["Email"] == ["a@x.com", "b@x.com"]
    assert {s["email"]: s["business"] for s in out["sample"]} == {"a@x.com": "Survey Fieldwork", "b@x.com": "Cogentix Research"}
    none = r.file_preview(file=types.SimpleNamespace(file=io.BytesIO(b"Name,Company\nAsha,Acme\n"), filename="x.csv"),
                          mapping="", icp_map="", default_business="", replace=False)
    assert none["summary"] is None and "Email" in none["problem"]
    with pytest.raises(Exception):
        r.file_preview(file=types.SimpleNamespace(file=io.BytesIO(b"x"), filename="x.pdf"), mapping="", icp_map="",
                       default_business="", replace=False)
    c["email_automation"][li.JOBS].insert_one({"_id": "job1", "status": "running", "percent": 0, "created_at": NOW,
                                               "updated_at": datetime.utcnow()})
    r._run_upload("job1", (csv_bytes, "people.csv", '{"email": "Email", "name": "Name", "company_name": "Company", '
                  '"business": "Business Unit"}', "", "", False), "people.csv", "susanta")
    job = r.job("job1")
    assert job["status"] == "done" and job["result"]["added"] == 2 and job["result"]["not_saved"] == 0
    assert len(col(c).docs) == 2 and {d["business_by"] for d in col(c).docs if "business" in d} == {"susanta"}


def test_every_lead_import_route_needs_a_login():
    from routers.lead_import import router
    from session_state import verify_session
    assert router.routes and all(any(d.call is verify_session for d in r.dependant.dependencies) for r in router.routes)
    assert {r.path for r in router.routes} == {
        "/api/lead-import/records", "/api/lead-import/summary", "/api/lead-import/business",
        "/api/lead-import/cold-mail", "/api/lead-import/skrapp/pull", "/api/lead-import/skrapp/lists/{list_id}/business",
        "/api/lead-import/file/preview", "/api/lead-import/file/import", "/api/lead-import/jobs/{job_id}"}
