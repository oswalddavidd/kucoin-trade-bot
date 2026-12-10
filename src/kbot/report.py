"""Run the standard simulation scenarios on one recorded segment and append results.

  python -m kbot.report --data data/ --segment-start 2026-12-10T06:07:00Z --out results/segments.csv

For each symbol with recorded events, runs:
  scenario  no_commission       : fees only (the default assumption)
  scenario  commission_70_bonus : 70% commission + $60/M bonus (pending KuCoin's written confirmation)
each with fill_mode "through" (conservative) and "touch" (optimistic).
No orders are sent anywhere: this is simulation only.
"""
from __future__ import annotations

import argparse
import csv
import json
from dataclasses import replace
from pathlib import Path

from .backtest import run
from .fees import FeeModel
from .strategy import StrategyParams

SCENARIOS = {
    "no_commission": FeeModel(maker=0.0002, taker=0.0006),
    "commission_70_bonus_60": FeeModel(maker=0.0002, taker=0.0006, commission_rate=0.70,
                                       volume_bonus_per_million=60),
}
FILL_MODES = ("through", "touch")
COLUMNS = ["segment_start_utc", "segment_hours", "symbol", "scenario", "fill_mode", "events",
           "volume_usd", "fills", "gross_fees", "net_fees", "spread_pnl", "net_pnl",
           "net_cost_per_million", "markout_5s", "markout_30s", "max_abs_position_notional",
           "final_position", "pause_events"]


def load_symbol_events(data: Path, symbol: str) -> list[dict]:
    evs = []
    for f in sorted(data.glob(f"{symbol}-*.jsonl")):
        with open(f) as fh:
            evs.extend(json.loads(line) for line in fh if line.strip())
    evs.sort(key=lambda e: e["t"])
    return evs


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="data")
    ap.add_argument("--segment-start", required=True)
    ap.add_argument("--out", default="results/segments.csv")
    a = ap.parse_args(argv)

    data = Path(a.data)
    contracts = json.loads((data / "contracts.json").read_text())
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    new_file = not out.exists()
    rows = []
    for symbol, info in contracts.items():
        evs = load_symbol_events(data, symbol)
        if len(evs) < 100:
            print(f"[report] {symbol}: only {len(evs)} events, skipped")
            continue
        hours = (evs[-1]["t"] - evs[0]["t"]) / 3_600_000
        params = replace(StrategyParams(), tick=info["tick"], lot=info["multiplier"] * info["lot"])
        for scen, fees in SCENARIOS.items():
            for fm in FILL_MODES:
                r = run(evs, params, fees, fill_mode=fm)
                rows.append({
                    "segment_start_utc": a.segment_start, "segment_hours": round(hours, 2),
                    "symbol": symbol, "scenario": scen, "fill_mode": fm, "events": len(evs),
                    "volume_usd": round(r.volume, 2), "fills": r.fills,
                    "gross_fees": round(r.gross_fees, 4), "net_fees": round(r.net_fees, 4),
                    "spread_pnl": round(r.spread_pnl, 4), "net_pnl": round(r.net_pnl, 4),
                    "net_cost_per_million": round(r.net_cost_per_million, 2),
                    "markout_5s": round(r.markout_5s, 4), "markout_30s": round(r.markout_30s, 4),
                    "max_abs_position_notional": round(r.max_abs_position_notional, 2),
                    "final_position": r.final_position,
                    "pause_events": sum(r.halted_reasons.values()),
                })
    with open(out, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        if new_file:
            w.writeheader()
        w.writerows(rows)
    print(f"[report] appended {len(rows)} rows to {out}")
    for r in rows:
        print(f"  {r['symbol']:<10} {r['scenario']:<24} {r['fill_mode']:<8} vol ${r['volume_usd']:>12,.0f}"
              f"  net ${r['net_pnl']:>9,.2f}  cost/M ${r['net_cost_per_million']:>8,.2f}")


if __name__ == "__main__":
    main()
