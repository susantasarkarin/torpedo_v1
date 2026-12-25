"""Owner 2026-12-25: every paid AI call has a capped output-token limit."""
from platform_core import ladder

_REAL_TRANSPORT = ladder.anthropic_transport   # taken before conftest swaps it out


def test_unlisted_task_is_held_to_global_ceiling(monkeypatch):
    monkeypatch.delenv("AI_MAX_OUTPUT_TOKENS", raising=False)
    assert ladder.output_cap(16000) == ladder.OUTPUT_CAP_DEFAULT
    assert ladder.output_cap(16000, "some_free_text_task") == ladder.OUTPUT_CAP_DEFAULT


def test_smaller_request_is_kept():
    assert ladder.output_cap(300, "email_classification") == 300


def test_listed_task_may_use_its_own_ceiling():
    assert ladder.output_cap(None, "demand_article") == 3500
    assert ladder.output_cap(9000, "rfq_extraction") == 3000
    assert ladder.output_cap(2000, "sender_type") == 1500


def test_env_changes_global_ceiling(monkeypatch):
    monkeypatch.setenv("AI_MAX_OUTPUT_TOKENS", "500")
    assert ladder.output_cap(16000) == 500
    assert ladder.output_cap(None, "demand_article") == 3500


def test_transport_never_sends_more_than_hard_cap(monkeypatch):
    sent = {}

    class _Resp:
        stop_reason = "end_turn"
        content = []
        usage = type("U", (), {"input_tokens": 1, "output_tokens": 1})()

    class _Msgs:
        def create(self, **kw):
            sent.update(kw)
            return _Resp()

    class _Client:
        def __init__(self, *a, **k):
            self.messages = _Msgs()

    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", _Client)
    _REAL_TRANSPORT(model="m", system="s", user="u", schema=None, max_tokens=64000,
                               thinking={"type": "disabled"})
    assert sent["max_tokens"] == ladder.hard_output_cap() <= 3500


def test_gateway_caps_generate(monkeypatch):
    from ai_governance import claude_gateway as gw
    seen = {}

    def fake_transport(**kw):
        seen["max_tokens"] = kw["max_tokens"]
        return "ok", 1, 1

    monkeypatch.setattr(ladder, "anthropic_transport", fake_transport)
    monkeypatch.setattr(gw, "_governance_gate", lambda: None)
    monkeypatch.setattr(gw, "_PAUSED_UNTIL", 0.0)
    monkeypatch.setattr(gw, "_log_usage", lambda *a, **k: None)
    gw.get_claude_gateway().generate("hi")          # default asks for 16000
    assert seen["max_tokens"] == ladder.OUTPUT_CAP_DEFAULT
