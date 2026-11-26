"""Live option-chain provider backed by a self-hosted OpenAlgo instance.

OpenAlgo (https://github.com/marketcalls/openalgo, AGPL) is an open-source bridge to Indian brokers
(Zerodha, Upstox, Fyers, Dhan and others). This adapter only READS market data: the quote and option
chain endpoints. It never calls an order endpoint, so this platform cannot place trades.

The adapter satisfies the same `chain()` contract as `SyntheticOptionsProvider`, and adds
`live_spot()` so the service can use the current underlying price instead of an end-of-day close.
Responses follow OpenAlgo's published API docs (docs/api/options-services/optionchain.md and
docs/api/market-data/quotes.md); verify against your instance's version.
"""

from __future__ import annotations

from datetime import date

import httpx

from . import contracts


class OptionsFeedError(ValueError):
    """The live feed is unconfigured, unreachable or returned unusable data."""


def _f(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None  # OpenAlgo uses 0 as a placeholder for "no value"


def _leg(raw: dict | None) -> dict:
    raw = raw or {}
    bid, ask, ltp = _f(raw.get("bid")) or 0.0, _f(raw.get("ask")) or 0.0, _f(raw.get("ltp"))
    return {
        "bid": bid, "ask": ask, "ltp": ltp,
        "prev_close": _f(raw.get("prev_close")) or 0.0,
        "oi": int(raw.get("oi") or 0),
        "oi_change": 0,  # OpenAlgo's chain has no OI change; shown as 0 and disclosed in the entitlement notes
        "volume": int(raw.get("volume") or 0),
    }


def expiry_code(iso: str) -> str:
    """2026-11-17 -> 17NOV26, the format OpenAlgo expects."""
    return date.fromisoformat(iso).strftime("%d%b%y").upper()


class OpenAlgoOptionsProvider:
    name = "openalgo"
    version = "0.1.0"
    entitlement = {
        "type": "broker_live",
        "licensed": True,
        "production_use": False,
        "realtime": True,
        "notes": "Live quotes pulled through your own OpenAlgo instance and broker login. Data rights follow your "
                 "broker's terms. Open-interest change is not provided by OpenAlgo and is shown as 0.",
    }

    def __init__(self, base_url: str, api_key: str | None, timeout: float = 15.0, client: httpx.Client | None = None) -> None:
        if not api_key:
            raise OptionsFeedError("OpenAlgo is selected but OPENALGO_API_KEY is not set.")
        self.base = base_url.rstrip("/") + "/api/v1"
        self.key = api_key
        self.http = client or httpx.Client(timeout=timeout)

    def _post(self, path: str, body: dict) -> dict:
        try:
            r = self.http.post(f"{self.base}/{path}", json={"apikey": self.key, **body})
            data = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OptionsFeedError(f"OpenAlgo request to /{path} failed: {type(exc).__name__}. Is it running at {self.base}?") from exc
        if r.status_code >= 400 or data.get("status") != "success":
            raise OptionsFeedError(f"OpenAlgo /{path}: {data.get('message') or r.status_code}")
        return data

    @staticmethod
    def _exchange(kind: str) -> str:
        return "NSE_INDEX" if kind == "index" else "NSE"

    def live_spot(self, symbol: str, kind: str) -> float:
        data = self._post("quotes", {"symbol": symbol, "exchange": self._exchange(kind)})
        ltp = _f((data.get("data") or {}).get("ltp"))
        if ltp is None:
            raise OptionsFeedError(f"OpenAlgo returned no live price for {symbol}.")
        return ltp

    def chain(self, symbol: str, spot: float, spot_date: str, expiries: list[dict], base_vol: float,
              r: float, q: float) -> list[dict]:
        kind = contracts.underlying_view(symbol)["type"]
        out = []
        for e in expiries:
            data = self._post("optionchain", {"underlying": symbol, "exchange": self._exchange(kind),
                                              "expiry_date": expiry_code(e["expiry"]), "with_greeks": False})
            wanted = set(e["strikes"])
            rows = []
            for item in data.get("chain") or []:
                k = item.get("strike")
                if k is None or float(k) not in wanted:
                    continue
                rows.append({"strike": float(k), "CE": _leg(item.get("ce")), "PE": _leg(item.get("pe"))})
            rows.sort(key=lambda x: x["strike"])
            if len(rows) < 5:
                raise OptionsFeedError(f"OpenAlgo returned only {len(rows)} usable strikes for {symbol} {e['expiry']}.")
            out.append({"expiry": e["expiry"], "T": e["T"], "lot_size": e["lot_size"], "rows": rows})
        return out
