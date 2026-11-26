"""OpenAlgo live-feed adapter, exercised against a mocked OpenAlgo server (no network)."""

import json
from datetime import datetime, timezone

import httpx
import pytest

from app.options import contracts, service
from app.options.openalgo import OpenAlgoOptionsProvider, OptionsFeedError, expiry_code
from tests.test_options_engine import ScaledFixture

NOW = datetime(2026, 11, 9, 5, 0, tzinfo=timezone.utc)  # a Monday, 10:30 IST
SPOT = 25030.35


def fake_openalgo(calls: list):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append((req.url.path, body))
        assert body["apikey"] == "k"
        if req.url.path.endswith("/quotes"):
            return httpx.Response(200, json={"status": "success", "data": {"ltp": SPOT}})
        if req.url.path.endswith("/optionchain"):
            spec = contracts.expiry_spec("NIFTY", _iso(body["expiry_date"]))
            chain = []
            for k in spec["strikes"]:
                leg = lambda p: {"ltp": p, "bid": p - 0.5, "ask": p + 0.5, "oi": 1000, "volume": 50, "prev_close": p}
                chain.append({"strike": k, "ce": leg(max(SPOT - k, 1) + 20), "pe": leg(max(k - SPOT, 1) + 20)})
            return httpx.Response(200, json={"status": "success", "chain": chain})
        return httpx.Response(404, json={"status": "error", "message": "nope"})
    return httpx.MockTransport(handler)


def _iso(code: str) -> str:
    return datetime.strptime(code, "%d%b%y").date().isoformat()


def provider(calls):
    return OpenAlgoOptionsProvider("http://x:5000", "k", client=httpx.Client(transport=fake_openalgo(calls)))


def test_expiry_code_format():
    assert expiry_code("2026-11-17") == "17NOV26"


def test_snapshot_uses_live_spot_and_marks_feed_live():
    calls = []
    snap = service.build_snapshot("NIFTY", ScaledFixture(24000.0), provider(calls), now=NOW)
    assert snap["spot"]["price"] == SPOT
    assert snap["spot"]["sessions_missing"] == 0
    assert snap["provider"]["entitlement"]["type"] == "broker_live"
    assert {c[0].rsplit("/", 1)[1] for c in calls} == {"quotes", "optionchain"}
    assert not any("order" in path for path, _ in calls)  # read-only: never touches an order endpoint
    view = service.chain_view(snap)
    assert view["data_type"] == "broker_live"
    assert next(g for g in view["quality"] if g["id"] == "data_source")["passed"]


def test_missing_api_key_is_a_clear_error():
    with pytest.raises(OptionsFeedError, match="OPENALGO_API_KEY"):
        OpenAlgoOptionsProvider("http://x", None)


def test_broker_error_is_reported():
    def handler(req):
        return httpx.Response(200, json={"status": "error", "message": "Invalid openalgo apikey"})
    p = OpenAlgoOptionsProvider("http://x", "k", client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(OptionsFeedError, match="Invalid openalgo apikey"):
        p.live_spot("NIFTY", "index")


# ---------------------------------------------------------------- paper trading

from app.options import paper


def test_paper_round_trip_pnl_matches_hand_calc():
    snap = service.build_snapshot("NIFTY", ScaledFixture(24000.0), provider([]), now=NOW)
    ev = service.evaluate(snap, "long_call", None, 1, 1, None)
    ent = paper.entry_from_evaluation(ev)
    units = ent["lots"] * ent["lot_size"]
    leg = ent["legs"][0]
    assert ent["entry_net"] == round(-leg["entry_fill"] * units, 2)  # debit at the ask
    pos = {**ent, "symbol": "NIFTY"}
    m = paper.mark(pos, snap)
    assert m["markable"]
    # Closing straight away sells at the bid, so P&L is exactly minus the spread paid.
    q = next(r for r in service.chain_view(snap)["rows"] if r["strike"] == leg["strike"])[leg["type"]]
    assert m["pnl"] == round((q["bid"] - leg["entry_fill"]) * units, 2)
    assert m["pnl"] < 0


def test_paper_rejects_stock_leg_strategies():
    snap = service.build_snapshot("RELIANCE", ScaledFixture(1400.0), provider([]), now=NOW) if False else None
    ev = {"payoff": {"max_loss": -1, "unlimited_loss": False}, "legs": [{"type": "STOCK", "side": "buy", "strike": 0, "fill": 1}],
          "units": 1, "lots": 1, "lot_size": 1, "expiry": "x", "data_type": "t"}
    with pytest.raises(service.OptionsDataError, match="stock leg"):
        paper.entry_from_evaluation(ev)


def test_paper_http_flow(tmp_path):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from app import main
    from app.db import Database
    from app.services.orchestrator import Orchestrator

    db = Database(f"sqlite:///{tmp_path / 'p.db'}")
    db.create_all()
    settings = SimpleNamespace(data_dir=tmp_path, agents_enabled=False, agent_timeout_seconds=5, agent_max_tokens=10, agent_model="x")
    main.app.state.orchestrator = Orchestrator(db, settings, provider_factory=lambda: ScaledFixture(25030.35), llm_factory=lambda: None)
    with TestClient(main.app) as c:
        cid = c.post("/api/options/chains", json={"symbol": "NIFTY"}).json()["chain_id"]
        opened = c.post("/api/options/paper/positions", json={"chain_id": cid, "template": "bull_call_spread", "lots": 2})
        assert opened.status_code == 201, opened.text
        pos = opened.json()
        assert pos["status"] == "open" and pos["entry_net"] < 0 and len(pos["legs"]) == 2
        assert c.post("/api/options/paper/positions", json={"chain_id": cid, "template": "covered_call"}).status_code == 422
        listed = c.get("/api/options/paper/positions", params={"mark": True}).json()
        assert listed["summary"]["open_count"] == 1 and listed["positions"][0]["mark"]["markable"]
        closed = c.post(f"/api/options/paper/positions/{pos['id']}/close")
        assert closed.status_code == 200 and closed.json()["status"] == "closed" and closed.json()["pnl"] is not None
        assert c.post(f"/api/options/paper/positions/{pos['id']}/close").status_code == 409
        assert c.get("/api/options/paper/positions").json()["summary"]["closed_count"] == 1
