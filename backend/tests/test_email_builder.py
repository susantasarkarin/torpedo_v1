"""Emails for generated leads: bounce-free structures, Hunter fallback, AI check."""
from collections import Counter
from datetime import datetime
from unittest.mock import patch

from app.services import email_structure as es
from leads import email_builder as eb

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


def test_mail_pool_structure_needs_agreement():
    client = {"email_automation": {"email_address_structures": _Col([
        _addr("keya.kundu@hansa.com", "{first}.{last}", wrote=3, name="Keya Kundu"),
        _addr("ramiz.j@hansa.com", "{first}.{last}")])}}
    s = eb.mail_pool_structure(client, "hansa.com")
    assert s["form"] == "{first}.{last}" and s["source"] == "mail_pool"
    assert s["examples"][0]["email"] == "keya.kundu@hansa.com"
    one = {"email_automation": {"email_address_structures": _Col([_addr("x.y@solo.com", "{first}.{last}")])}}
    assert eb.mail_pool_structure(one, "solo.com") is None  # one address we only wrote to is not enough


def test_names_drop_titles_initials_and_nicknames():
    assert eb.lead_names({"name": "Dr. Keya Kundu, PhD"}) == ("keya", "kundu")
    assert eb.lead_names({"name": "A L Jagannath (Jaggi)"}) == ("jagannath", "")
    assert eb.lead_names({"name": "José Álvarez"}) == ("jose", "alvarez")


def _ai(answer):
    return patch("platform_core.ladder.escalate_json", return_value=(answer, "haiku", []))


def test_ai_ok_and_guarded_correction():
    st = {"form": "{first}.{last}", "examples": []}
    lead = {"name": "Keya Kundu", "company_name": "Hansa"}
    with _ai({"domain_is_company": True, "has_special_characters": False, "email_correct": True, "corrected_email": "", "reason": "fits"}):
        assert eb.ai_check(lead, "hansa.com", st, "keya.kundu@hansa.com", "keya", "kundu", set())["verdict"] == "ok"
    with _ai({"domain_is_company": True, "has_special_characters": False, "email_correct": False, "corrected_email": "kkundu@hansa.com", "reason": "x"}):
        out = eb.ai_check(lead, "hansa.com", st, "keya.kundu@hansa.com", "keya", "kundu", set())
    assert out == {"verdict": "corrected", "email": "kkundu@hansa.com", "reason": "x"}
    # a correction off the domain, not a structure of the name, or bounced -> doubt
    for fix, bounced in (("keya@gmail.com", set()), ("sales@hansa.com", set()), ("kkundu@hansa.com", {"kkundu@hansa.com"})):
        with _ai({"domain_is_company": True, "has_special_characters": False, "email_correct": False, "corrected_email": fix, "reason": ""}):
            assert eb.ai_check(lead, "hansa.com", st, "keya.kundu@hansa.com", "keya", "kundu", bounced)["verdict"] == "doubt"
    with _ai({"domain_is_company": False, "has_special_characters": False, "email_correct": True, "corrected_email": "", "reason": "parent co"}):
        assert eb.ai_check(lead, "hansa.com", st, "keya.kundu@hansa.com", "keya", "kundu", set())["verdict"] == "domain_doubt"


def test_model_outage_is_not_a_verdict():
    with patch("platform_core.ladder.escalate_json",
               return_value=(None, None, [{"status": "failed", "problems": ["down"]}])):
        out = eb.ai_check({"name": "K K"}, "h.com", {"form": "{first}", "examples": []}, "k@h.com", "k", "k", set())
    assert out["verdict"] == "unavailable"


def test_a_job_title_is_not_a_person():
    assert not eb.is_person_name({"name": "Creative Design Manager"})
    assert not eb.is_person_name({"name": "Rahul", "title": "rahul"})
    assert eb.is_person_name({"name": "Cindy Lai (Su Kwan)", "title": "Research Director"})


def test_linkedin_host_replaced_by_the_company_domain_our_mail_knows():
    client = {"email_automation": {"email_domain_structures": _Col([
        {"_id": "ipsos.com", "company_name": "Ipsos", "people": 40}])}}
    with patch.object(_Col, "find", lambda self, q=None, p=None: _Cur(self.docs)):
        assert eb.company_domain_for(client, {"company_domain": "in.linkedin.com", "company_name": "Ipsos"}) == "ipsos.com"
    assert eb.company_domain_for(client, {"company_domain": "kantar.com"}) == "kantar.com"


def test_model_domain_must_match_the_company_name():
    assert eb.domain_matches_name("nike.com", "Nike")
    assert eb.domain_matches_name("barclays.co.uk", "Barclays UK")
    assert eb.domain_matches_name("trainline.com", "Trainline")
    assert not eb.domain_matches_name("adidas.com", "Nike")
    assert not eb.domain_matches_name("gmail.com", "B2B SaaS")


def test_special_characters_never_pass():
    assert eb.address_problem("keya.kundu@hansaresearch.com") is None
    assert eb.address_problem("bjorn-kaiser_2@shark-ninja.co.uk") is None
    for bad in ("björn.kaiser@x.com", "o'brien@x.com", "jo hn@x.com", "john..doe@x.com", ".john@x.com",
                "john.@x.com", "jo(hn)@x.com", "john@x", "a@b@c.com", "john,doe@x.com"):
        assert eb.address_problem(bad), bad


def test_model_flagging_special_characters_sends_it_to_a_person():
    st = {"form": "{first}.{last}", "examples": []}
    with _ai({"domain_is_company": True, "has_special_characters": True, "email_correct": True,
              "corrected_email": "", "reason": "apostrophe"}):
        out = eb.ai_check({"name": "Keya Kundu"}, "hansa.com", st, "keya.kundu@hansa.com", "keya", "kundu", set())
    assert out["verdict"] == "doubt" and "special" in out["reason"]


def test_shared_renderer_strips_apostrophes_and_accents():
    from leads.email_pattern_system import render_pattern_email
    assert render_pattern_email("{first}.{last}@{domain}", "Kevin", "O'Neill", "gehealthcare.com") == \
        "kevin.oneill@gehealthcare.com"
    assert render_pattern_email("{first}.{last}@{domain}", "Björn", "Kaiser", "sharkninja.com") == \
        "bjorn.kaiser@sharkninja.com"
    assert render_pattern_email("{first}.{last}@{domain}", "Kritika", "|", "x.com") is None


def test_pattern_entry_without_a_pattern_is_skipped_not_a_crash():
    """3,123 email_patterns rows carry send counts but no pattern; the KeyError
    killed every builder run that reached one (2026-10-14)."""
    client = {"email_automation": {"email_patterns": _Col([
        {"domain": "talkwalker.com", "send_count": 6, "examples": ["a.calinisan@talkwalker.com"]}])}}
    assert eb.proven_pattern(client, "talkwalker.com") is None


def test_structure_of_a_delivered_outreach_address():
    """learn_from_outreach keys on structure_of: a sent, never-bounced
    'priya.sharma@acme.com' for 'Priya Sharma' teaches acme's form."""
    first, last = es.split_name("Priya Sharma")
    label, form = es.structure_of("priya.sharma@acme.com", first, last)
    assert form and "{first}" in form and "{last}" in form


def test_owner_reviewed_formats_are_trusted_from_medium_up():
    """The owner's 2026-12-02 company formats (from verified emails) predict
    addresses before Skrapp is asked; Low (0.5) formats are not trusted."""
    from leads.email_pattern_system import render_pattern_email
    client = {"email_automation": {"email_patterns": _Col([
        {"domain": "acme.com", "pattern": "{first}.{last}@{domain}", "confidence": 0.7,
         "source": "owner_review_2026-12-02"},
        {"domain": "lowco.com", "pattern": "{f}{last}@{domain}", "confidence": 0.5,
         "source": "owner_review_2026-12-02"}])}}
    p = eb.proven_pattern(client, "acme.com")
    assert p["source"] == "owner_format" and p["confidence"] == 0.7
    assert render_pattern_email(p["form"], "Jane", "Doe", "acme.com") == "jane.doe@acme.com"
    assert eb.proven_pattern(client, "lowco.com") is None
