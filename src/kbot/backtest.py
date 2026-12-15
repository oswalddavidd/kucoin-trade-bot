"""Event-replay backtester for the maker-only quoter.

Input: JSONL events sorted by time, one per line:
  {"t": 1733800000123, "type": "book",  "bid": 100.0, "ask": 100.1}
  {"t": 1733800000456, "type": "trade", "px": 100.0, "qty": 0.5, "side": "sell"}
`t` is epoch milliseconds; trade `side` is the TAKER side.

Fill model (conservative by default):
  our bid fills only when a taker SELL prints strictly below our bid ("through");
  with fill_mode="touch" a print AT our price also fills (optimistic: ignores queue).
Quotes reach the book `latency_ms` after the decision.

Usage:
  python -m kbot.backtest data/events.jsonl [--config config.toml] [--commission 0.7 --bonus 60]
"""
from __future__ import annotations

import argparse
import bisect
import json
import sys
from dataclasses import dataclass, field, asdict, fields
from pathlib import Path

from .fees import FeeModel
from .strategy import Quoter, StrategyParams


@dataclass
class Order:
    side: str      # "buy" | "sell"
    px: float
    qty: float
    live_at: float  # seconds


@dataclass
class Fill:
    t: float
    side: str
    px: float
    qty: float
    fee: float


@dataclass
class Result:
    volume: float = 0.0
    fills: int = 0
    gross_fees: float = 0.0
    net_fees: float = 0.0
    spread_pnl: float = 0.0     # realised + mark-to-market trading PnL, before fees
    net_pnl: float = 0.0        # spread_pnl - net_fees
    final_position: float = 0.0
    max_abs_position_notional: float = 0.0
    markout_5s: float = 0.0
    markout_30s: float = 0.0
    net_cost_per_million: float = 0.0
    halted_reasons: dict = field(default_factory=dict)


def load_events(path: str | Path):
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def run(events, params: StrategyParams, fees: FeeModel, latency_ms: float = 150.0,
        fill_mode: str = "through") -> Result:
    q = Quoter(params, fees)
    res = Result()
    pos = cash = 0.0
    orders: dict[str, Order | None] = {"buy": None, "sell": None}
    last_quote_t = -1e18
    last_quote_mid = None
    best_bid = best_ask = None
    bsz = asz = 0.0
    last_fill_t = {"buy": None, "sell": None}
    fills: list[Fill] = []
    mids_t: list[float] = []
    mids: list[float] = []
    day = None
    day_start_equity = 0.0
    inv_since = None
    need_requote = True
    lat = latency_ms / 1000.0

    for ev in events:
        t = ev["t"] / 1000.0
        if ev["type"] == "book":
            best_bid, best_ask = float(ev["bid"]), float(ev["ask"])
            bsz, asz = float(ev.get("bsz", 0.0)), float(ev.get("asz", 0.0))
            if best_bid <= 0 or best_ask <= best_bid:
                continue
            mid = (best_bid + best_ask) / 2
            mids_t.append(t); mids.append(mid)

            d = int(t // 86400)
            equity = cash + pos * mid - res.net_fees
            if d != day:
                day, day_start_equity = d, equity
            day_pnl = equity - day_start_equity
            res.max_abs_position_notional = max(res.max_abs_position_notional, abs(pos * mid))

            moved = last_quote_mid is not None and abs(mid - last_quote_mid) >= params.refresh_ticks * params.tick
            if need_requote or moved or t - last_quote_t >= params.refresh_secs:
                age = 0.0 if inv_since is None else t - inv_since
                qt = q.quote(t, best_bid, best_ask, pos, day_pnl=day_pnl, inventory_age=age,
                             bid_size=bsz, ask_size=asz,
                             last_buy_fill_t=last_fill_t["buy"], last_sell_fill_t=last_fill_t["sell"])
                if qt.reason not in ("two_sided",):
                    res.halted_reasons[qt.reason] = res.halted_reasons.get(qt.reason, 0) + 1
                orders["buy"] = Order("buy", qt.bid_px, qt.bid_qty, t + lat) if qt.bid_px else None
                orders["sell"] = Order("sell", qt.ask_px, qt.ask_qty, t + lat) if qt.ask_px else None
                last_quote_t, last_quote_mid, need_requote = t, mid, False

        elif ev["type"] == "trade":
            px, tq, taker = float(ev["px"]), float(ev["qty"]), ev["side"]
            q.on_trade(t, px, tq, taker)   # after-the-fact info only; fill check below uses live orders
            if params.flow_pull > 0:
                need_requote = True
            ours = orders["buy"] if taker == "sell" else orders["sell"]
            if ours is None or ours.qty <= 0 or t < ours.live_at:
                continue
            if ours.side == "buy":
                hit = px < ours.px or (fill_mode == "touch" and px <= ours.px)
            else:
                hit = px > ours.px or (fill_mode == "touch" and px >= ours.px)
            if not hit:
                continue
            fq = min(ours.qty, tq)
            notional = fq * ours.px
            fee = fees.net_fee(notional, is_maker=True)
            res.gross_fees += fees.gross_fee(notional, True)
            res.net_fees += fee
            res.volume += notional
            res.fills += 1
            sign = 1 if ours.side == "buy" else -1
            prev = pos
            pos += sign * fq
            cash -= sign * notional
            fills.append(Fill(t, ours.side, ours.px, fq, fee))
            last_fill_t[ours.side] = t
            ours.qty -= fq
            if abs(pos) < 1e-12:
                pos, inv_since = 0.0, None
            elif abs(prev) < 1e-12 or (prev > 0) != (pos > 0):
                inv_since = t
            need_requote = True

    last_mid = mids[-1] if mids else 0.0
    res.final_position = pos
    res.spread_pnl = cash + pos * last_mid
    res.net_pnl = res.spread_pnl - res.net_fees

    def mid_at(tt: float) -> float:
        i = bisect.bisect_left(mids_t, tt)
        return mids[min(i, len(mids) - 1)]

    for f in fills:
        s = 1 if f.side == "buy" else -1
        res.markout_5s += s * (mid_at(f.t + 5) - f.px) * f.qty
        res.markout_30s += s * (mid_at(f.t + 30) - f.px) * f.qty
    if res.volume:
        res.net_cost_per_million = -res.net_pnl / res.volume * 1_000_000
    return res


def load_config(path: str | None) -> tuple[StrategyParams, dict]:
    if not path:
        return StrategyParams(), {}
    import tomllib
    cfg = tomllib.loads(Path(path).read_text())
    sp = cfg.get("strategy", {})
    known = {f.name for f in fields(StrategyParams)}
    unknown = set(sp) - known
    if unknown:
        raise SystemExit(f"Unknown strategy keys: {sorted(unknown)}")
    return StrategyParams(**sp), cfg


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("events")
    ap.add_argument("--config")
    ap.add_argument("--maker", type=float)
    ap.add_argument("--taker", type=float)
    ap.add_argument("--commission", type=float, help="fraction of fees returned, e.g. 0.7")
    ap.add_argument("--bonus", type=float, help="USD per $1M volume, e.g. 60")
    ap.add_argument("--latency-ms", type=float)
    ap.add_argument("--fill-mode", choices=["through", "touch"])
    a = ap.parse_args(argv)

    params, cfg = load_config(a.config)
    fc = cfg.get("fees", {})
    fees = FeeModel(
        maker=a.maker if a.maker is not None else fc.get("maker", 0.0002),
        taker=a.taker if a.taker is not None else fc.get("taker", 0.0006),
        commission_rate=a.commission if a.commission is not None else fc.get("commission_rate", 0.0),
        volume_bonus_per_million=a.bonus if a.bonus is not None else fc.get("volume_bonus_per_million", 0.0),
    )
    bt = cfg.get("backtest", {})
    res = run(load_events(a.events), params, fees,
              latency_ms=a.latency_ms if a.latency_ms is not None else bt.get("latency_ms", 150.0),
              fill_mode=a.fill_mode or bt.get("fill_mode", "through"))
    json.dump(asdict(res), sys.stdout, indent=2)
    print()
    verdict = "PASS (net >= 0)" if res.net_pnl >= 0 else "FAIL (net < 0)"
    print(f"\nVolume ${res.volume:,.0f} | fills {res.fills} | net PnL ${res.net_pnl:,.2f} | "
          f"net cost per $1M ${res.net_cost_per_million:,.2f} | {verdict}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
