"""Generate synthetic events for smoke-testing the backtester (NOT for tuning).

  python -m kbot.synth --hours 2 --out data/synth.jsonl
"""
from __future__ import annotations

import argparse
import json
import math
import random


def generate(hours: float = 1.0, start_px: float = 100.0, tick: float = 0.01,
             vol_1s: float = 0.0002, trades_per_sec: float = 2.0, seed: int = 7,
             start_ms: int = 1_765_000_000_000):
    rng = random.Random(seed)
    t = start_ms
    fair = start_px
    end = start_ms + int(hours * 3600 * 1000)
    while t < end:
        t += 250
        fair *= math.exp(rng.gauss(0, vol_1s * math.sqrt(0.25)))
        spread_ticks = rng.choice([1, 1, 1, 2, 3])
        bid = math.floor(fair / tick) * tick
        ask = bid + spread_ticks * tick
        yield {"t": t, "type": "book", "bid": round(bid, 10), "ask": round(ask, 10)}
        for _ in range(_poisson(rng, trades_per_sec * 0.25)):
            side = rng.choice(["buy", "sell"])
            depth = rng.choice([0, 0, 0, 1, 2, 3])  # how far the print sweeps beyond the touch
            px = ask + depth * tick if side == "buy" else bid - depth * tick
            yield {"t": t + rng.randint(1, 200), "type": "trade", "px": round(px, 10),
                   "qty": round(rng.expovariate(1 / (500 / start_px)), 4), "side": side}


def _poisson(rng: random.Random, lam: float) -> int:
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= L:
            return k
        k += 1


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=1.0)
    ap.add_argument("--out", default="data/synth.jsonl")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args(argv)
    evs = sorted(generate(a.hours, seed=a.seed), key=lambda e: e["t"])
    with open(a.out, "w") as f:
        for e in evs:
            f.write(json.dumps(e) + "\n")
    print(f"wrote {len(evs)} events to {a.out}")


if __name__ == "__main__":
    main()
