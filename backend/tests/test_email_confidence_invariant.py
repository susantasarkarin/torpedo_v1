"""
Regression guard for the null-confidence hole: outreach_qualification.check_email
rejects a "Predicted" email with no email_pattern_confidence (see
test_outreach_qualification.py for that gate itself). This file locks in the
write side of the fix — every call site that can set email_status='Predicted'
must ALSO record a numeric email_pattern_confidence in the same write, so a
future edit can't quietly reopen the hole by writing status without confidence.

Covers, per site:
  - EmailPatternSystem.build_email_with_source(): never returns confidence=None
  - leads/bounce_recovery.py::_update_enriched_email
"""
import os
import sys
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from bson import ObjectId

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ============================================
# build_email_with_source: confidence is never None
# ============================================

class _StubPatternSystem:
    """Stub out network/DB tiers so build_email_with_source runs offline."""

    def __init__(self, pattern_data=None, web_search_result=None):
        self._pattern_data = pattern_data
        self._web_search_result = web_search_result

    def get_pattern(self, domain):
        return self._pattern_data

    def _web_search_lookup(self, first_name, last_name, domain, company_name=""):
        return self._web_search_result


@pytest.mark.parametrize("pattern_data,web_search_result", [
    (None, None),  # nothing found anywhere -> falls through to blind guess
    ({"pattern": "{first}.{last}@{domain}", "confidence": 0.9, "source": "hunter_io"}, None),
    (None, {"email": "jane.doe@acme.com", "confidence": 0.7}),
])
def test_build_email_with_source_confidence_never_none(pattern_data, web_search_result):
    from leads.email_pattern_system import EmailPatternSystem
    stub = _StubPatternSystem(pattern_data, web_search_result)
    email, confidence, source = EmailPatternSystem.build_email_with_source(
        stub, "Jane", "Doe", "acme.com"
    )
    assert confidence is not None
    assert isinstance(confidence, float)


# ============================================
# canonical_ingestion._discover_and_apply_email_pattern
# ============================================


# ============================================
# bounce_recovery._update_enriched_email
# ============================================

def test_bounce_recovery_update_enriched_email_writes_confidence_when_given():
    import leads.bounce_recovery as br

    fake_leads_db = {"leads_enriched": MagicMock()}

    br._update_enriched_email(fake_leads_db, ObjectId(), "jane.doe@acme.com",
                              "bounce_recovery_skrapp", confidence=0.9)

    args, kwargs = fake_leads_db["leads_enriched"].update_one.call_args
    set_doc = args[1]["$set"]
    assert set_doc["email_pattern_confidence"] == 0.9
    assert set_doc["email_status"] == "Predicted"


def test_bounce_recovery_alt_format_call_site_passes_low_confidence():
    """The disabled-by-default alt_format guesser must pass confidence=0.2
    explicitly, so the gate still blocks it if ever re-enabled without also
    fixing the underlying guess quality."""
    import inspect
    import leads.bounce_recovery as br
    src = inspect.getsource(br.attempt_recovery)
    assert 'confidence=0.2' in src


# ============================================
# service.classify_single_lead: predicted_email branch always sets confidence
# ============================================

