"""Company email structures learned from mail that never bounced, and the address renderer."""
from collections import Counter
from datetime import datetime
from unittest.mock import patch

from app.services import email_structure as es
from leads import skrapp_jobs

NOW = datetime(2026, 9, 30)


class _Col:
    def __init__(self, docs=None):
        self.docs = list(docs or [])
        self.updates = []

    def find(self, q=None, proj=None):
        q = q or {}
        out = []
        for d in self.docs:
            ok = True
            for k, v in q.items():
                if isinstance(v, dict) and "$in" in v:
                    ok &= d.get(k) in v["$in"]
                elif isinstance(v, dict) and "$ne" in v:
                    ok &= d.get(k) != v["$ne"]
                elif isinstance(v, dict) and "$nin" in v:
                    ok &= d.get(k) not in v["$nin"]
                else:
                    ok &= d.get(k) == v
            if ok:
                out.append(d)
        return _Cur(out)

    def find_one(self, q=None, proj=None):
        r = self.find(q).docs
        return r[0] if r else None

    def update_one(self, q, u, upsert=False):
        self.updates.append((q, u))


class _Cur:
    def __init__(self, docs):
        self.docs = docs

    def sort(self, *a, **k):
        return self

    def limit(self, n):
        return self.docs[:n]

    def __iter__(self):
        return iter(self.docs)


def _addr(email, form, wrote=0, bounced=False, name=""):
    return {"_id": email, "domain": email.split("@")[1], "pattern_form": form, "wrote_to_us": wrote,
            "bounced": bounced, "name": name}


def test_bounced_addresses_teach_nothing():
    col = _Col([_addr("a.b@x.com", "{first}.{last}"), _addr("c.d@x.com", "{first}.{last}", bounced=True),
                _addr("ef@x.com", "{f}{last}", wrote=2)])
    assert es.domain_evidence(col, ["x.com"])["x.com"] == Counter({"{first}.{last}": 1, "{f}{last}": 2})


def test_names_drop_titles_initials_and_nicknames():
    assert skrapp_jobs.lead_names({"name": "Dr. Keya Kundu, PhD"}) == ("keya", "kundu")
    assert skrapp_jobs.lead_names({"name": "A L Jagannath (Jaggi)"}) == ("jagannath", "")
    assert skrapp_jobs.lead_names({"name": "José Álvarez"}) == ("jose", "alvarez")


def test_shared_renderer_strips_apostrophes_and_accents():
    from leads.email_pattern_system import render_pattern_email
    assert render_pattern_email("{first}.{last}@{domain}", "Kevin", "O'Neill", "gehealthcare.com") == \
        "kevin.oneill@gehealthcare.com"
    assert render_pattern_email("{first}.{last}@{domain}", "Björn", "Kaiser", "sharkninja.com") == \
        "bjorn.kaiser@sharkninja.com"
    assert render_pattern_email("{first}.{last}@{domain}", "Kritika", "|", "x.com") is None


def test_structure_of_a_delivered_outreach_address():
    """learn_from_outreach keys on structure_of: a sent, never-bounced
    'priya.sharma@acme.com' for 'Priya Sharma' teaches acme's form."""
    first, last = es.split_name("Priya Sharma")
    label, form = es.structure_of("priya.sharma@acme.com", first, last)
    assert form and "{first}" in form and "{last}" in form


