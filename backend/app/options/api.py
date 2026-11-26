"""HTTP endpoints for the Options Trading Intelligence module."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

import uuid

from ..db import OptionChain, OptionsSignal, PaperPosition
from . import contracts, debate, desk, paper, service
from .openalgo import OptionsFeedError
from . import strategies as st

router = APIRouter(prefix="/api/options", tags=["options"])
FEATURED = ["NIFTY", "BANKNIFTY", "RELIANCE", "HDFCBANK", "INFY", "TCS", "SBIN", "ICICIBANK"]


class ChainRequest(BaseModel):
    symbol: str = Field(..., examples=["NIFTY"])


class StrategyRequest(BaseModel):
    template: str
    expiry: str | None = None
    width: int = Field(1, ge=1, le=20)
    lots: int = Field(1, ge=1, le=100)
    strikes: dict[str, float] | None = None


def _orch(request: Request):
    return request.app.state.orchestrator


@router.get("/underlyings")
def underlyings(q: str | None = Query(None, max_length=40)):
    master = contracts.load_master()
    found = contracts.search(q) if q else [contracts.underlying_view(s) for s in FEATURED if s in master["underlyings"]]
    return {"contract_master_date": master["file_date"], "count": len(master["underlyings"]), "results": found}


@router.get("/strategies")
def templates():
    return {"templates": [{"id": k, "label": v["label"], "outlook": v["outlook"], "explain": v["explain"],
                           "legs": [{"side": s, "type": t, "offset": o} for s, t, o in v["legs"]],
                           "stock_only": bool(v.get("stock_only"))} for k, v in st.TEMPLATES.items()]}


@router.post("/chains", status_code=201)
def create_chain(body: ChainRequest, request: Request):
    orch = _orch(request)
    symbol = body.symbol.strip().upper()
    try:
        snap = service.build_snapshot(symbol, orch.provider_factory(), service.make_options_provider(orch.settings))
    except contracts.ContractError as exc:
        raise HTTPException(404, str(exc))
    except service.OptionsDataError as exc:
        raise HTTPException(422, str(exc))
    except OptionsFeedError as exc:
        raise HTTPException(502, str(exc))
    service.save(snap, orch.settings.data_dir)
    with orch.db.Session.begin() as s:
        if s.get(OptionChain, snap["chain_id"]) is None:
            s.add(OptionChain(id=snap["chain_id"], symbol=symbol, created_at=snap["created_at"], spot=snap["spot"]["price"],
                              spot_session=snap["spot"]["session"], data_type=snap["provider"]["entitlement"]["type"],
                              expiries=len(snap["expiries"])))
    return {"chain_id": snap["chain_id"]}


def _load(request: Request, chain_id: str) -> dict:
    try:
        return service.load(chain_id, _orch(request).settings.data_dir)
    except FileNotFoundError:
        raise HTTPException(404, "chain snapshot not found")
    except service.OptionsDataError as exc:
        raise HTTPException(409, str(exc))


@router.get("/chains/{chain_id}")
def get_chain(chain_id: str, request: Request, expiry: str | None = None):
    snap = _load(request, chain_id)
    try:
        return service.chain_view(snap, expiry)
    except service.OptionsDataError as exc:
        raise HTTPException(404, str(exc))


@router.post("/chains/{chain_id}/strategies")
def evaluate(chain_id: str, body: StrategyRequest, request: Request):
    snap = _load(request, chain_id)
    try:
        return service.evaluate(snap, body.template, body.expiry, body.width, body.lots, body.strikes)
    except (st.StrategyError, service.OptionsDataError) as exc:
        raise HTTPException(422, str(exc))


class DeskRequest(BaseModel):
    symbol: str = Field("NIFTY")
    expiry: str | None = None
    budget: float = Field(25000, gt=0, le=1e8)


@router.get("/desk/indices")
def desk_indices():
    return {"indices": desk.indices()}


@router.post("/desk")
def run_desk(body: DeskRequest, request: Request):
    orch = _orch(request)
    try:
        out = desk.run(body.symbol.strip().upper(), body.expiry, body.budget, orch.provider_factory(), orch.settings.data_dir,
                       options_provider=service.make_options_provider(orch.settings))
    except contracts.ContractError as exc:
        raise HTTPException(404, str(exc))
    except service.OptionsDataError as exc:
        raise HTTPException(422, str(exc))
    except OptionsFeedError as exc:
        raise HTTPException(502, str(exc))
    dec = out["decision"]
    signal_id = "sig_" + uuid.uuid4().hex[:16]
    best = dec.get("best") or {}
    with orch.db.Session.begin() as s:
        s.add(OptionsSignal(
            id=signal_id, created_at=out["generated_at"], symbol=out["header"]["symbol"], expiry=out["header"]["expiry"],
            status=dec["status"], strategy=best.get("strategy"), data_type=out["header"]["data_type"],
            mode="dry_run" if dec["dry_run"] else "paper", chain_id=dec["chain_id"],
            payload={"decision": {k: v for k, v in dec.items() if k != "strikes"},
                     "direction": {k: out["direction"].get(k) for k in ("label", "composite", "adx", "components", "vix", "atr", "last", "as_of")},
                     "header": out["header"], "budget": out["budget"]}))
    return {**out, "signal_id": signal_id}


@router.get("/signals")
def signals(request: Request, limit: int = Query(50, ge=1, le=500)):
    with _orch(request).db.Session() as s:
        rows = s.scalars(select(OptionsSignal).order_by(OptionsSignal.created_at.desc()).limit(limit)).all()
        items = [{"signal_id": r.id, "created_at": r.created_at, "symbol": r.symbol, "expiry": r.expiry, "status": r.status,
                  "strategy": r.strategy, "data_type": r.data_type, "mode": r.mode} for r in rows]
    counts: dict[str, int] = {}
    for i in items:
        counts[i["status"]] = counts.get(i["status"], 0) + 1
    return {"signals": items, "counts": counts,
            "performance": "Outcome tracking starts with live option prices; dry runs on synthetic data are not scored."}


@router.post("/signals/{signal_id}/debate")
def signal_debate(signal_id: str, request: Request):
    """Bull / bear / risk-manager debate over a stored desk run. Agents explain; they never override a gate."""
    from ..agents.llm import agent_runtime

    orch = _orch(request)
    with orch.db.Session() as s:
        row = s.get(OptionsSignal, signal_id)
        payload = row.payload if row else None
    if payload is None:
        raise HTTPException(404, "signal not found")
    if not orch.settings.agents_enabled:
        return {"status": "skipped", "reason": "Agents are disabled (SRP_AGENTS_ENABLED=false)."}
    rt = agent_runtime(orch.settings) if hasattr(orch.settings, "agent_provider") else {"credentials": orch.llm_factory() is not None}
    if not rt["credentials"]:
        return {"status": "skipped", "reason": "No LLM key configured. Set GEMINI_API_KEY (free tier) or ANTHROPIC_API_KEY."}
    try:
        llm = orch.llm_factory()
        alt = orch.alt_llm_factory() if orch.alt_llm_factory else llm
        return {"status": "ok", "signal_id": signal_id, **debate.run(payload, llm, alt)}
    except Exception as exc:  # provider outages must not break the desk
        return {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"[:300]}


@router.get("/chains")
def recent_chains(request: Request, limit: int = Query(20, ge=1, le=100)):
    with _orch(request).db.Session() as s:
        rows = s.scalars(select(OptionChain).order_by(OptionChain.created_at.desc()).limit(limit)).all()
        chains = [{"chain_id": r.id, "symbol": r.symbol, "created_at": r.created_at, "spot": r.spot,
                   "spot_session": r.spot_session, "data_type": r.data_type, "expiries": r.expiries} for r in rows]
    return {"chains": chains, "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds")}


# ------------------------------------------------------------------ paper trading (simulated, no broker)

class PaperOpen(BaseModel):
    chain_id: str
    template: str
    expiry: str | None = None
    width: int = Field(1, ge=1, le=20)
    lots: int = Field(1, ge=1, le=100)
    strikes: dict[str, float] | None = None
    note: str | None = Field(None, max_length=200)


def _pos_dict(p: PaperPosition) -> dict:
    return {"id": p.id, "opened_at": p.opened_at, "symbol": p.symbol, "expiry": p.expiry, "template": p.template,
            "lots": p.lots, "lot_size": p.lot_size, "status": p.status, "data_type": p.data_type, "chain_id": p.chain_id,
            "legs": p.legs, "entry_net": p.entry_net, "max_loss": p.max_loss, "note": p.note,
            "closed_at": p.closed_at, "exit_net": p.exit_net, "pnl": p.pnl}


@router.post("/paper/positions", status_code=201)
def paper_open(body: PaperOpen, request: Request):
    orch = _orch(request)
    snap = _load(request, body.chain_id)
    try:
        ev = service.evaluate(snap, body.template, body.expiry, body.width, body.lots, body.strikes)
        ent = paper.entry_from_evaluation(ev)
    except (st.StrategyError, service.OptionsDataError) as exc:
        raise HTTPException(422, str(exc))
    pos = PaperPosition(id="pap_" + uuid.uuid4().hex[:16], opened_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        symbol=snap["underlying"]["symbol"], template=body.template, status="open", chain_id=body.chain_id,
                        note=body.note, **ent)
    with orch.db.Session.begin() as s:
        s.add(pos)
    return {**_pos_dict(pos), "disclosure": paper.DISCLOSURE}


@router.get("/paper/positions")
def paper_list(request: Request, mark: bool = False):
    orch = _orch(request)
    with orch.db.Session() as s:
        rows = [_pos_dict(p) for p in s.scalars(select(PaperPosition).order_by(PaperPosition.opened_at.desc()).limit(200))]
    marks: dict[str, dict | str] = {}
    if mark:
        for sym in {r["symbol"] for r in rows if r["status"] == "open"}:
            try:
                marks[sym] = service.build_snapshot(sym, orch.provider_factory(), service.make_options_provider(orch.settings))
            except (service.OptionsDataError, OptionsFeedError, contracts.ContractError) as exc:
                marks[sym] = str(exc)
        for r in rows:
            if r["status"] != "open":
                continue
            m = marks.get(r["symbol"])
            r["mark"] = paper.mark(r, m) if isinstance(m, dict) else {"markable": False, "reason": m or "No mark requested."}
    closed = [r["pnl"] for r in rows if r["status"] == "closed" and r["pnl"] is not None]
    open_pnl = [r["mark"]["pnl"] for r in rows if r["status"] == "open" and r.get("mark", {}).get("markable")]
    return {"positions": rows, "disclosure": paper.DISCLOSURE,
            "summary": {"closed_count": len(closed), "realised_pnl": round(sum(closed), 2),
                        "wins": sum(1 for x in closed if x > 0), "open_count": sum(1 for r in rows if r["status"] == "open"),
                        "unrealised_pnl": round(sum(open_pnl), 2) if mark else None}}


@router.post("/paper/positions/{position_id}/close")
def paper_close(position_id: str, request: Request):
    orch = _orch(request)
    with orch.db.Session() as s:
        p = s.get(PaperPosition, position_id)
        if p is None:
            raise HTTPException(404, "position not found")
        if p.status != "open":
            raise HTTPException(409, "position is already closed")
        pos = _pos_dict(p)
    try:
        snap = service.build_snapshot(pos["symbol"], orch.provider_factory(), service.make_options_provider(orch.settings))
        m = paper.mark(pos, snap)
    except (service.OptionsDataError, contracts.ContractError) as exc:
        raise HTTPException(422, str(exc))
    except OptionsFeedError as exc:
        raise HTTPException(502, str(exc))
    if not m["markable"]:
        raise HTTPException(422, m["reason"])
    with orch.db.Session.begin() as s:
        p = s.get(PaperPosition, position_id)
        p.status, p.closed_at, p.exit_net, p.pnl = "closed", datetime.now(timezone.utc).isoformat(timespec="seconds"), m["exit_net"], m["pnl"]
        return _pos_dict(p)
