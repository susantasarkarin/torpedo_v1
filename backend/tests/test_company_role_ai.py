from datetime import datetime

from sales import company_role_ai as cra


class _Cur(list):
    def sort(self, *a, **k): return self
    def limit(self, n): return _Cur(self[:n])


class _Col:
    def __init__(self, rows=None): self.rows = list(rows or [])
    def _match(self, d, q):
        for k, v in q.items():
            if isinstance(v, dict) and "$regex" in v:
                import re
                if not re.search(v["$regex"], d.get(k) or ""): return False
            elif d.get(k) != v: return False
        return True
    def find(self, q=None, proj=None): return _Cur([d for d in self.rows if self._match(d, q or {})])
    def update_one(self, q, u, upsert=False):
        for d in self.rows:
            if self._match(d, q):
                d.update(u.get("$set", {})); return
        if upsert:
            self.rows.append({**q, **u.get("$setOnInsert", {}), **u.get("$set", {})})
    def update_many(self, q, u):
        for d in self.rows:
            if self._match(d, q): d.update(u["$set"])
    def aggregate(self, *a, **k): return iter([])


def _client(mail):
    return {"email_automation": {"company_roles_ai": _Col(), "company_roles": _Col(), "party_relationships": _Col()},
            "torpedo_gmail": {"email_metadata": _Col(mail)}}


def test_supplier_verdict_is_stored_and_its_mail_relabelled():
    mail = [{"mail_counterparty": "anna@alphabet.it", "direction": "inbound", "from_email": "anna@alphabet.it",
             "subject": "Re: RFQ - Online focus group Italy", "snippet": "Our quote is attached", "mail_party_v": 1}]
    c = _client(mail)
    c["email_automation"]["company_roles_ai"].rows.append({"domain": "alphabet.it", "status": "asked"})
    seen = {}

    def fake(**kw):
        seen.update(kw)
        return {"role": "vendor", "confident": True, "why": "quotes on our RFQ"}, "claude_code", []
    st = cra.run(c, now=datetime(2026, 12, 3), escalate=fake)
    row = c["email_automation"]["company_roles_ai"].rows[0]
    assert st["decided"] == 1 and row["role"] == "vendor" and row["status"] == "decided"
    assert mail[0]["mail_party_v"] == 0
    assert "anna@" not in seen["user"] and "<person>@alphabet.it" in seen["user"]


def test_queued_request_stays_asked():
    c = _client([{"mail_counterparty": "x@acme.com", "direction": "inbound", "subject": "Hi", "snippet": ""}])
    c["email_automation"]["company_roles_ai"].rows.append({"domain": "acme.com", "status": "asked"})
    st = cra.run(c, escalate=lambda **kw: (None, None, [{"tier": "claude_code", "status": "queued"}]))
    assert st["waiting"] == 1 and c["email_automation"]["company_roles_ai"].rows[0]["status"] == "asked"


def test_check_rejects_unknown_roles():
    assert cra._check({"role": "partner", "confident": True, "why": ""})
    assert not cra._check({"role": "both", "confident": False, "why": ""})
