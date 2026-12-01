"""Template bodies are user data: rendered in Jinja's sandbox (security audit
2026-11-25 planted {{ lipsum.__globals__["os"].popen(...) }} as a template)."""
import pytest
from jinja2.exceptions import SecurityError

from routers import email_campaigns as ec


def test_placeholders_render():
    out = ec.render_template("Hi {{ contact.first_name }}, {{ sender.company }}",
                             {"first_name": "Asha"}, {"company": "Cogentix"})
    assert out == "Hi Asha, Cogentix"


@pytest.mark.parametrize("body", [
    '{{ lipsum.__globals__["os"].popen("echo PWNED").read() }}',
    '{{ "".__class__.__mro__[1].__subclasses__() }}',
    '{{ cycler.__init__.__globals__.os.popen("id").read() }}',
])
def test_code_execution_payloads_are_refused(body):
    with pytest.raises(SecurityError):
        ec.render_template(body, {}, {})


def test_unconfigured_smtp_is_not_reported_as_sent(monkeypatch):
    for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    from messaging import facade
    monkeypatch.setattr(facade, "gate", lambda *a, **k: None)
    assert ec.send_email("x@example.com", "s", "b") is False
