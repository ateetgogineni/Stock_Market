"""Debate layer: number verification and the rule that agents cannot override the desk."""

from app.options import debate

PAYLOAD = {
    "decision": {"status": "NO TRADE", "status_reason": "synthetic", "best": {"strategy": "bull_call_spread", "max_loss": 4500},
                 "data_gates": [{"check": "Live option prices", "passed": False, "detail": "synthetic"}]},
    "direction": {"label": "Bullish", "composite": 0.4, "adx": 22.5, "vix": 14.1, "atr": 210.0, "components": []},
    "header": {"symbol": "NIFTY", "price": 25030.35, "trend": "Bullish", "expiry": "2026-11-17", "lot_size": 65, "data_type": "synthetic"},
    "budget": 25000,
}


class FakeLLM:
    def __init__(self, verdict="PAPER_TRADE", arg="Max loss is 4500 rupees."):
        self.verdict, self.arg = verdict, arg

    def generate(self, *, system, user, schema, max_tokens):
        if "verdict" in schema["properties"]:
            return {"output": {"verdict": self.verdict, "summary": "Looks fine.", "conditions": [], "risks": []}}
        return {"output": {"stance": "for", "arguments": [self.arg, "VIX is 99.9 which is calm."], "weakest_point": "x"}}


def test_agent_cannot_upgrade_a_no_trade():
    out = debate.run(PAYLOAD, FakeLLM("PAPER_TRADE"))
    rm = out["risk_manager"]
    assert rm["verdict"] == "WAIT" and rm["agent_verdict"] == "PAPER_TRADE" and "cannot override" in rm["overridden"]


def test_tradeable_status_lets_verdict_stand():
    p = {**PAYLOAD, "decision": {**PAYLOAD["decision"], "status": "HIGH-QUALITY SETUP"}}
    assert debate.run(p, FakeLLM("PAPER_TRADE"))["risk_manager"]["verdict"] == "PAPER_TRADE"


def test_invented_numbers_are_removed():
    out = debate.run(PAYLOAD, FakeLLM())
    assert out["bull"]["arguments"] == ["Max loss is 4500 rupees."]
    assert "99.9" in out["bull"]["removed"][0]
