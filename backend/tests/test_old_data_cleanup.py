"""2026-12-01 old-data clean-up: stale Sales Leads hidden by default (computed,
not flagged), and the Skrapp re-find still reads bounced rows after they were
moved to outreach_leads_v2_archive."""
from datetime import datetime, timedelta

from leads import service
from leads.models import LeadFilterParams


def test_active_clause_keeps_positive_and_recent():
    now = datetime(2026, 12, 1)
    clause = service.lead_active_clause(now)
    fields = [next(iter(c)) for c in clause["$or"]]
    assert {"lead_status": "Positive"} in clause["$or"]
    for f in ("mail_pool.last_contact_at", "outreach_replied_at", "email_threads.date", "created_at"):
        assert f in fields
    cut = next(c for c in clause["$or"] if "created_at" in c)["created_at"]["$gte"]
    assert cut == now - timedelta(days=service.STALE_DAYS)


def _captured_query(monkeypatch, **kw):
    seen = {}

    class Cur:
        def sort(self, *a, **k): return self
        def skip(self, *a): return self
        def limit(self, *a): return self
        def __iter__(self): return iter([])

    class Col:
        def find(self, q, *a, **k):
            seen["q"] = q
            return Cur()
        def count_documents(self, q, *a, **k):
            seen["q"] = q
            return 0
        def aggregate(self, *a, **k):
            return iter([])

    monkeypatch.setattr(service, "leads_enriched_collection", Col(), raising=False)
    try:
        service.get_leads(LeadFilterParams(view="leads", page=1, limit=10, **kw))
    except Exception:
        pass  # only the query shape matters here
    return seen.get("q", {})


def test_leads_view_hides_stale_unless_asked(monkeypatch):
    q = _captured_query(monkeypatch)
    assert any("$or" in c and {"lead_status": "Positive"} in c["$or"] for c in q.get("$and", []))
    q2 = _captured_query(monkeypatch, include_stale=True)
    assert not any("$or" in c and {"lead_status": "Positive"} in c["$or"] for c in q2.get("$and", []))
    q3 = _captured_query(monkeypatch, search="icici")
    assert not any("$or" in c and {"lead_status": "Positive"} in c["$or"] for c in q3.get("$and", []))


def test_clients_never_stale():
    clause = service.lead_active_clause(datetime(2026, 12, 4))
    assert {"party_type": "client"} in clause["$or"]


def test_refind_reads_archived_bounces():
    import inspect
    from leads import skrapp_jobs
    src = inspect.getsource(skrapp_jobs.refind_bounced)
    assert skrapp_jobs.ARCHIVE == "outreach_leads_v2_archive"
    assert 't[ARCHIVE].find' in src and '"archived_reason": "bounced"' in src
