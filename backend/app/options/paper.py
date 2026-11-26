"""Paper trading: simulated option positions marked against the live (or synthetic) chain.

Nothing here talks to a broker. Entries and exits use conservative fills (buy at the ask, sell at
the bid). Brokerage, taxes and statutory charges are NOT modelled, so results flatter real trading.
"""

from __future__ import annotations

from . import service

DISCLOSURE = ("Simulated trades only. Fills use the ask for buys and the bid for sells. Brokerage, STT, exchange "
              "charges, GST, slippage and margin are not modelled, so real results would be worse.")


def entry_from_evaluation(ev: dict) -> dict:
    """Turn a priced strategy evaluation into the stored leg list and premium."""
    if ev.get("payoff") is None:
        raise service.OptionsDataError("; ".join(ev["risk"]["rejections"]) or "Strategy has an unpriced leg.")
    if any(l["type"] == "STOCK" for l in ev["legs"]):
        raise service.OptionsDataError("Paper trading covers option-only strategies; this one includes a stock leg.")
    units = ev["units"]
    legs = [{"side": l["side"], "type": l["type"], "strike": l["strike"], "entry_fill": l["fill"]} for l in ev["legs"]]
    net = units * sum((1 if l["side"] == "sell" else -1) * l["entry_fill"] for l in legs)
    ml = ev["payoff"]["max_loss"]
    return {"legs": legs, "entry_net": round(net, 2), "max_loss": None if ev["payoff"]["unlimited_loss"] else ml,
            "lots": ev["lots"], "lot_size": ev["lot_size"], "expiry": ev["expiry"], "data_type": ev["data_type"]}


def mark(position: dict, snap: dict) -> dict:
    """Value an open position against a chain snapshot by closing every leg at the conservative price."""
    view = service.chain_view(snap, position["expiry"])
    by_strike = {r["strike"]: r for r in view["rows"]}
    units = position["lots"] * position["lot_size"]
    exit_net, missing = 0.0, []
    for l in position["legs"]:
        q = (by_strike.get(l["strike"]) or {}).get(l["type"])
        px = None if not q else (q["bid"] if l["side"] == "buy" else q["ask"])  # close: sell longs at bid, buy back shorts at ask
        if not px or px <= 0:
            missing.append(f"{l['strike']:g} {l['type']}")
            continue
        exit_net += (1 if l["side"] == "buy" else -1) * px
    if missing:
        return {"markable": False, "reason": "No tradable quote for " + ", ".join(missing) + ".", "data_type": view["data_type"]}
    exit_net = round(exit_net * units, 2)
    return {"markable": True, "exit_net": exit_net, "pnl": round(position["entry_net"] + exit_net, 2),
            "data_type": view["data_type"], "spot": view["spot"]["price"], "as_of": view["created_at"]}
