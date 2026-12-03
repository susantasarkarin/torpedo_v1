"""Owner-reviewed company roles (2026-12-03): people at Client / Vendor / Both /
Internal companies are labelled and kept out of cold outreach at intake."""
import leads.canonical_ingestion as ci


def _roles(monkeypatch, mapping):
    monkeypatch.setitem(ci._ROLE_CACHE, "map", mapping)
    monkeypatch.setitem(ci._ROLE_CACHE, "at", 10**12)


def test_client_domain_is_blocked_and_labelled(monkeypatch):
    _roles(monkeypatch, {"ipsos.com": "Client", "toluna.com": "Vendor", "cint.com": "Both (Client & Vendor)"})
    for email, seg in (("a.b@ipsos.com", "client"), ("x@toluna.com", "vendor"), ("y@cint.com", "both")):
        n = {"email": email}
        ci._apply_company_role(n)
        assert n["cold_outreach_blocked"] is True and n["segment"] == seg and n["segment_how"] == "company_roles"


def test_unknown_or_prospect_domain_untouched(monkeypatch):
    _roles(monkeypatch, {"ipsos.com": "Client", "acme.com": "Prospect"})
    for n in ({"email": "a@acme.com"}, {"email": "b@other.com"}, {"email": "", "company_domain": ""}):
        before = dict(n)
        ci._apply_company_role(n)
        assert n == before


def test_domain_used_when_no_email(monkeypatch):
    _roles(monkeypatch, {"kantar.com": "Client"})
    n = {"email": "", "company_domain": "Kantar.com"}
    ci._apply_company_role(n)
    assert n["segment"] == "client"
