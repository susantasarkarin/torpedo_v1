"""Owner rulings decide which module a company lives in (2026-12-05).

Runs against a throwaway database on a local MongoDB; skipped when none is
reachable."""
import os
import uuid
from types import SimpleNamespace

import pytest
from bson import ObjectId

pymongo = pytest.importorskip("pymongo")


@pytest.fixture
def client():
    c = pymongo.MongoClient(os.getenv("TEST_MONGO_URI", "mongodb://localhost:27017"),
                            serverSelectionTimeoutMS=1500)
    try:
        c.admin.command("ping")
    except Exception:
        pytest.skip("no MongoDB")
    names = []
    yield c, names
    for n in names:
        c.drop_database(n)


@pytest.fixture
def db(client):
    c, names = client
    name = f"test_crmfix_{uuid.uuid4().hex[:8]}"
    names.append(name)
    return c[name]


def test_vendor_sync_skips_owner_clients_and_people_placed_by_hand(db):
    from leads.vendor_module import sync_vendor_marked
    db.company_roles.insert_many([
        {"domain": "metrixlab.com", "segment": "Client"},
        {"domain": "prodege.com", "segment": "Vendor"},
    ])
    db.leads_enriched.insert_many([
        {"email": "a@metrixlab.com", "party_type": "vendor", "company_name": "MetrixLab"},
        {"email": "b@prodege.com", "party_type": "vendor", "company_name": "Prodege"},
        {"email": "c@google.com", "party_type": "vendor", "company_name": "Google",
         "party_type_how": "owner 2026-12-05: Google split by division"},
    ])
    stats = sync_vendor_marked(db)
    assert stats["moved"] == 1
    assert stats["skipped_owner_client"] == 1
    assert stats["skipped_placed_by_person"] == 1
    assert db.leads_enriched.find_one({"email": "b@prodege.com"})["transferred_to_vendor_leads"] is True
    assert "transferred_to_vendor_leads" not in db.leads_enriched.find_one({"email": "a@metrixlab.com"})


def test_owner_clients_leave_vendor_leads_but_both_stay(db):
    from leads.vendor_module import sync_owner_clients_back
    db.company_roles.insert_many([
        {"domain": "metrixlab.com", "segment": "Client"},
        {"domain": "cint.com", "segment": "Both (Client & Vendor)"},
    ])
    lead_id = db.leads_enriched.insert_one({"email": "a@metrixlab.com", "transferred_to_vendor_leads": True,
                                            "party_type": "vendor"}).inserted_id
    db.vendor_leads.insert_many([
        {"email": "a@metrixlab.com", "company": "MetrixLab", "source_lead_id": str(lead_id)},
        {"email": "new@metrixlab.com", "company": "MetrixLab"},
        {"email": "s@cint.com", "company": "Cint"},
    ])
    stats = sync_owner_clients_back(db)
    assert stats["returned"] == 1 and stats["created"] == 1
    assert db.vendor_leads.count_documents({}) == 1  # only the Cint person stays
    back = db.leads_enriched.find_one({"_id": lead_id})
    assert "transferred_to_vendor_leads" not in back and back["party_type"] == "potential_client"
    assert db.leads_enriched.find_one({"email": "new@metrixlab.com"})["party_type_how"].startswith("owner")
    assert db.vendor_leads_moved_back.count_documents({}) == 2


def test_nightly_adopt_takes_only_live_accounts_with_business(db):
    from tasks.crm_spine_tasks import _adopt_spine_accounts_into_sales
    won, invoiced, prospect, removed, archived = (ObjectId() for _ in range(5))
    db.accounts.insert_many([
        {"_id": won, "name": "Won Co", "deleted_at": None},
        {"_id": invoiced, "name": "Invoiced Co", "deleted_at": None},
        {"_id": prospect, "name": "Prospect Co", "deleted_at": None},
        {"_id": removed, "name": "Removed Co", "deleted_at": "2026-10-03"},
        {"_id": archived, "name": "Archived Co", "deleted_at": None},
    ])
    db.opportunities.insert_many([
        {"account_id": str(won), "stage": "won", "status": "won"},
        {"account_id": str(prospect), "stage": "rfq", "status": "closed"},
        {"account_id": str(removed), "stage": "won", "status": "won"},
        {"account_id": str(archived), "stage": "won", "status": "won"},
    ])
    db.customers.insert_one({"crm_account_id": str(invoiced), "total_paid": 1200})
    db.sales_accounts_archive.insert_one({"account_name": "Archived Co", "crm_account_id": str(archived)})
    crm = SimpleNamespace(_col=lambda name: db[name])
    stats = {}
    _adopt_spine_accounts_into_sales(db.sales_accounts, crm, stats, finance_customers=db.customers,
                                     archive=db.sales_accounts_archive)
    names = sorted(d["account_name"] for d in db.sales_accounts.find())
    assert names == ["Invoiced Co", "Won Co"]
    assert {d["status"] for d in db.sales_accounts.find()} == {"customer"}
    assert stats["sales_accounts_skipped_no_business"] == 1
