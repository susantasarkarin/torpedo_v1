"""After a no-credit reply the gateway stops calling Anthropic for the ladder's off period."""
from ai_governance import claude_gateway as g


def test_no_credit_pauses_calls(monkeypatch):
    calls = []

    class BadRequestError(Exception):
        pass

    def transport(**kw):
        calls.append(kw)
        raise BadRequestError("Your credit balance is too low to access the Anthropic API.")

    monkeypatch.setattr(g, "_governance_gate", lambda: None)
    monkeypatch.setattr(g._ladder(), "anthropic_transport", transport)
    monkeypatch.setattr(g, "_PAUSED_UNTIL", 0.0)
    msgs = [{"role": "user", "content": "hi"}]
    r1 = g.chat_completion(msgs)
    r2 = g.chat_completion(msgs)
    assert not r1["success"] and not r2["success"]
    assert len(calls) == 1 and "paused" in r2["error"]


def test_one_off_error_does_not_pause(monkeypatch):
    calls = []

    def transport(**kw):
        calls.append(kw)
        raise ValueError("bad json")

    monkeypatch.setattr(g, "_governance_gate", lambda: None)
    monkeypatch.setattr(g._ladder(), "anthropic_transport", transport)
    monkeypatch.setattr(g, "_PAUSED_UNTIL", 0.0)
    g.chat_completion([{"role": "user", "content": "a"}])
    g.chat_completion([{"role": "user", "content": "b"}])
    assert len(calls) == 2
