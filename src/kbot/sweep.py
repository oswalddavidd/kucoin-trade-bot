"""Parameter sweep over recorded segments: find variants that make volume at ~net-zero cost.

  python -m kbot.sweep research/raw --out sweep.csv [--fill-mode through] [--scenario no_commission]

Each subdirectory of the data root is one recorded segment (JSONL or JSONL.gz per
symbol + contracts.json, as written by kbot.recorder). Every variant in the grid is
run on every segment and symbol; rows are per (variant, scenario, fill mode, symbol)
summed over segments, plus an ALL-symbols row.

Ranking: a variant "breaks even" when its summed net PnL >= 0. Among those, more
volume is better; otherwise smaller net cost per $1M is better. Per-segment PnL
spread is reported too, because a variant that is only flat on average is not flat.
Simulation only: no orders are sent anywhere.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import itertools
import json
import statistics
from dataclasses import replace
from pathlib import Path

from .backtest import run
from .report import SCENARIOS
from .strategy import StrategyParams

# Baseline = current defaults. The grid varies only the knobs that matter for cost.
DEFAULT_GRID = {
    "edge_buffer_bps": [0.0, 1.0, 2.0, 4.0],
    "skew_bps_per_order": [0.0, 0.5, 1.0, 2.0],
    "use_microprice": [False, True],
    "vol_mult": [1.0, 2.0],
}


def segments(root: Path) -> list[Path]:
    return sorted(d for d in root.iterdir() if d.is_dir() and (d / "contracts.json").exists())


def load(seg: Path, symbol: str) -> list[dict]:
    evs: list[dict] = []
    for f in sorted(seg.glob(f"{symbol}-*.jsonl*")):
        op = gzip.open if f.suffix == ".gz" else open
        with op(f, "rt") as fh:
            evs.extend(json.loads(line) for line in fh if line.strip())
    evs.sort(key=lambda e: e["t"])
    return evs


def variants(grid: dict) -> list[dict]:
    keys = list(grid)
    return [dict(zip(keys, combo)) for combo in itertools.product(*(grid[k] for k in keys))]


def vid(v: dict) -> str:
    return " ".join(f"{k}={v[k]}" for k in v)


def sweep(root: Path, grid: dict, scenarios: list[str], fill_modes: list[str]) -> list[dict]:
    acc: dict[tuple, dict] = {}
    for seg in segments(root):
        contracts = json.loads((seg / "contracts.json").read_text())
        for symbol, info in contracts.items():
            evs = load(seg, symbol)
            if len(evs) < 100:
                continue
            hours = (evs[-1]["t"] - evs[0]["t"]) / 3_600_000
            base = replace(StrategyParams(), tick=info["tick"], lot=info["multiplier"] * info["lot"])
            for v in variants(grid):
                params = replace(base, **v)
                for scen in scenarios:
                    for fm in fill_modes:
                        r = run(evs, params, SCENARIOS[scen], fill_mode=fm)
                        for sym in (symbol, "ALL"):
                            a = acc.setdefault((vid(v), scen, fm, sym), {
                                "hours": 0.0, "volume": 0.0, "net_pnl": 0.0, "fills": 0,
                                "markout_30s": 0.0, "max_pos": 0.0, "seg_pnls": []})
                            a["volume"] += r.volume
                            a["net_pnl"] += r.net_pnl
                            a["fills"] += r.fills
                            a["markout_30s"] += r.markout_30s
                            a["max_pos"] = max(a["max_pos"], r.max_abs_position_notional)
                            a["hours"] += hours
                            a["seg_pnls"].append(r.net_pnl)  # one entry per symbol-segment
    rows = []
    for (v, scen, fm, sym), a in acc.items():
        sp = a["seg_pnls"]
        rows.append({
            "variant": v, "scenario": scen, "fill_mode": fm, "symbol": sym,
            "symbol_hours": round(a["hours"], 2), "volume_usd": round(a["volume"], 2),
            "fills": a["fills"], "net_pnl": round(a["net_pnl"], 4),
            "net_cost_per_million": round(-a["net_pnl"] / a["volume"] * 1e6, 2) if a["volume"] else "",
            "seg_pnl_stdev": round(statistics.pstdev(sp), 4) if len(sp) > 1 else 0.0,
            "seg_pnl_worst": round(min(sp), 4) if sp else 0.0,
            "markout_30s": round(a["markout_30s"], 4), "max_abs_position_notional": round(a["max_pos"], 2),
        })
    return rows


def rank_key(r: dict):
    """Variants with no volume rank last; then net >= 0 first (more volume better),
    then lowest net cost per $1M."""
    if not r["volume_usd"]:
        return (2, 0.0)
    if r["net_pnl"] >= 0:
        return (0, -r["volume_usd"])
    return (1, r["net_cost_per_million"])


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", help="directory of recorded segments")
    ap.add_argument("--out", default="sweep.csv")
    ap.add_argument("--scenario", action="append", choices=list(SCENARIOS))
    ap.add_argument("--fill-mode", action="append", choices=["through", "touch"])
    ap.add_argument("--grid", help="JSON object overriding DEFAULT_GRID")
    ap.add_argument("--top", type=int, default=10)
    a = ap.parse_args(argv)
    grid = json.loads(a.grid) if a.grid else DEFAULT_GRID
    rows = sweep(Path(a.root), grid, a.scenario or list(SCENARIOS), a.fill_mode or ["through"])
    with open(a.out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["variant"])
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["scenario"], r["fill_mode"], r["symbol"], rank_key(r))))
    for scen in a.scenario or list(SCENARIOS):
        for fm in a.fill_mode or ["through"]:
            top = sorted((r for r in rows if r["scenario"] == scen and r["fill_mode"] == fm
                          and r["symbol"] == "ALL"), key=rank_key)[: a.top]
            print(f"\n== {scen} / {fm}: top {len(top)} of {len(variants(grid))} variants (all symbols)")
            for r in top:
                print(f"  net ${r['net_pnl']:>8.2f}  vol ${r['volume_usd']:>10,.0f}  "
                      f"cost/M ${r['net_cost_per_million']:>8}  worst seg ${r['seg_pnl_worst']:>6.2f}  {r['variant']}")


if __name__ == "__main__":
    main()
