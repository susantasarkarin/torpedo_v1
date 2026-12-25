"""
SFW Panel is every study's default supplier (2026-12-24): services/panel_supplier.py
and its wiring in Operations (routers/ops_surveys.py).
"""
import itertools

from routers import ops_surveys as ops
from services import panel_supplier as ps
from tests._fakemongo import FakeCollection
from tests.test_ops_surveys import _project, _seed_vendor, _survey, env  # noqa: F401  (pytest fixture)

STUDY = "https://survey.zohopublic.in/zs/RPDw8u?rid="
PANEL = {"vid": "2656", "vendorName": "SFW Panel", "vendorType": "Panel", "status": "Active",
         "completeRD": ["https://panel.example/complete?rid="], "terminateRD": ["https://panel.example/term?rid="],
         "quotaFullRD": ["https://panel.example/qf?rid="]}


def _numbers():
    counter = itertools.count(90001)
    return lambda: str(next(counter))


def _dynata(**over):
    return {"surveyNo": "24842", "projectName": "Sentientindia_RBB (Wave8) - Dynata DIY", "client": "Sentient",
            "projectStatus": "live", "countryCode": "IN", "liveLink": STUDY, "loi": "10", "cpi": "45",
            "totalCompletesRequired": "500", "qualification": {"enabled": True, "genders": ["m"]},
            "routingEnabled": True, "routingPriority": 1,
            "entryLink": "https://torpedo.example/takesurvey?api=false&vid=3374&cc=IN&pid=24842&rid=[%RID%]",
            "vendorName": "Dynata DIY", "vendorId": "3374", "vendorCompleteRD": ["https://dynata.example/end"], **over}


def _cols():
    projects, vendors = FakeCollection(), FakeCollection()
    vendors.insert_one(dict(PANEL))
    return projects, vendors


def test_another_suppliers_link_gets_an_sfw_panel_twin():
    projects, vendors = _cols()
    src = _dynata()
    src["_id"] = projects.insert_one(src).inserted_id
    twin, made = ps.ensure_twin(projects, vendors, src, _numbers())
    assert made
    assert twin["projectName"] == "Sentientindia_RBB (Wave8) - SFW Panel"
    assert (twin["vendorId"], twin["surveyNo"], twin["liveLink"], twin["projectStatus"]) == ("2656", "90001", STUDY, "live")
    assert twin["entryLink"] == "https://torpedo.example/takesurvey?api=false&vid=2656&cc=IN&pid=90001&rid=[%RID%]"
    assert twin["vendorCompleteRD"] == PANEL["completeRD"] and twin["vendorQuotaFullRD"] == PANEL["quotaFullRD"]
    assert twin["qualification"] == src["qualification"] and twin["loi"] == "10"
    assert twin["cpi"] == "" and twin["panelTwinOf"] == str(src["_id"])  # Dynata's buy price is not ours
    assert len(projects.docs) == 2


def test_one_sfw_panel_link_per_client_study():
    projects, vendors = _cols()
    first, _ = ps.ensure_twin(projects, vendors, _dynata(), _numbers())
    again, made = ps.ensure_twin(projects, vendors, _dynata(surveyNo="98063", vendorId="8236", vendorName="pathos panel"),
                                 _numbers())
    assert not made and again["surveyNo"] == first["surveyNo"] and len(projects.docs) == 1


def test_a_paused_sfw_panel_link_is_kept_not_replaced():
    projects, vendors = _cols()
    projects.insert_one({"surveyNo": "86782", "liveLink": STUDY, "vendorId": "2656", "projectStatus": "pause"})
    twin, made = ps.ensure_twin(projects, vendors, _dynata(), _numbers())
    assert not made and twin["surveyNo"] == "86782"       # the team paused it; not revived
    projects.docs[0]["projectStatus"] = "Deleted"
    _, made = ps.ensure_twin(projects, vendors, _dynata(), _numbers())
    assert made                                           # a deleted one does not count


def test_no_twin_for_the_panels_own_link_no_client_link_or_no_panel_vendor():
    projects, vendors = _cols()
    assert ps.ensure_twin(projects, vendors, _dynata(vendorId="2656"), _numbers()) == (None, False)
    assert ps.ensure_twin(projects, vendors, _dynata(liveLink=""), _numbers()) == (None, False)
    assert ps.ensure_twin(projects, vendors, _dynata(is_deleted=True), _numbers()) == (None, False)
    vendors.docs[0]["status"] = "Inactive"
    assert ps.ensure_twin(projects, vendors, _dynata(), _numbers()) == (None, False)
    assert projects.docs == []


def test_entry_link_without_a_template_is_built():
    assert ps.entry_link("", "2656", "90001", "in").endswith("/takesurvey?api=false&vid=2656&cc=IN&pid=90001&rid=[%RID%]")


# --- Operations: SFW Panel joins the survey as a supplier ------------------------------

def _seed(env):
    db, c = env["db"], env["client"]
    _seed_vendor(db, "3374", "Dynata DIY")
    db["vendors"].insert_one(dict(PANEL))
    sid = _survey(c, _project(c))["id"]
    src = _dynata(surveyNo="L1")
    src["_id"] = db["projects"].insert_one(src).inserted_id
    return db, c, sid, src


def test_adding_a_supplier_link_also_adds_sfw_panel(env):
    db, c, sid, src = _seed(env)
    twin, _ = ps.ensure_twin(db["projects"], db["vendors"], src, _numbers())  # what POST /projects/ made
    r = c.post(f"/api/ops/surveys/{sid}/suppliers", json={"links": [{"vendorId": "3374", "surveyNo": "L1"}]})
    assert r.status_code == 200, r.text
    assert [i["vendorId"] for i in r.json()["items"]] == ["3374", "2656"]
    rows = [s for s in db["survey_suppliers"].docs if s["vendorId"] == "2656"]
    assert len(rows) == 1 and rows[0]["surveyNo"] == twin["surveyNo"] and rows[0]["legacyProjectId"] == str(twin["_id"])
    assert ops.attach_panel_twin(db["ops_surveys"].docs[0], [src], "tester") == []  # never twice


def test_link_set_live_and_backfill_add_the_twin_and_the_supplier(env):
    db, c, sid, src = _seed(env)
    c.post(f"/api/ops/surveys/{sid}/suppliers", json={"links": [{"vendorId": "3374", "surveyNo": "L1"}]})
    twin = ops.panel_twin_for_link(db["projects"].find_one({"surveyNo": "L1"}), "classic", _numbers())
    assert twin["vendorId"] == "2656"
    assert sorted(s["vendorId"] for s in db["survey_suppliers"].docs) == ["2656", "3374"]
    ops.panel_twin_for_link(db["projects"].find_one({"surveyNo": "L1"}), "classic", _numbers())  # re-run
    assert len(db["survey_suppliers"].docs) == 2 and len(db["projects"].find({"vendorId": "2656"})) == 1


ADS = {"vid": "6499", "vendorName": "Ad Traffic", "vendorType": "Paid Ads", "status": "Active",
       "completeRD": ["https://torpedo.example/adpixel?rid="], "terminateRD": [], "quotaFullRD": []}


def test_ad_traffic_also_gets_its_own_link_per_study():
    """Owner 2026-12-25: every supplier, SFW Panel and Ad Traffic use their own link."""
    projects, vendors = _cols()
    vendors.insert_one(dict(ADS))
    assert ps.default_supplier_ids() == ["2656", "6499"]
    src = _dynata()
    src["_id"] = projects.insert_one(src).inserted_id
    ad, made = ps.ensure_twin(projects, vendors, src, _numbers(), "6499")
    assert made and ad["projectName"] == "Sentientindia_RBB (Wave8) - Ad Traffic"
    assert ad["vendorId"] == "6499" and "vid=6499" in ad["entryLink"] and ad["vendorCompleteRD"] == ADS["completeRD"]
    assert ps.existing_twin(projects, STUDY) is None  # SFW Panel's twin is separate
    panel, made = ps.ensure_twin(projects, vendors, src, _numbers())
    assert made and panel["vendorId"] == "2656"
    again, made = ps.ensure_twin(projects, vendors, src, _numbers(), "6499")
    assert not made and again["surveyNo"] == ad["surveyNo"]
    assert ps.ensure_twin(projects, vendors, ad, _numbers(), "6499") == (None, False)  # its own link
