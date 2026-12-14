# Strategy research log (simulation only)

Data: research/raw on this branch, KuCoin Futures public feed, XBT/ETH/SOL/DOGE USDTM.
Fill models bracket reality: `through` (conservative: fill only if price trades past us)
and `touch` (optimistic: fill on any print at our price, ignores queue).

## Round 2 — 1.5 h of data (3 segments), 2026-12-14

Per-fill adverse selection at the touch (join_touch, commission scenario):
markouts are -0.7 to -2 bp at 1-30 s on every symbol, vs a quoted spread of
0.2 (XBT), 0.4 (ETH), 1 (SOL), 4 (DOGE) bp. Spread capture cannot pay for that.

| Variant (commission_70_bonus_60) | through vol / $ per 1M | touch vol / $ per 1M |
|---|---|---|
| Baseline (current defaults) | $25.7k / -$14 | $53.0k / +$92 |
| join_touch, soft cap 1000 | $53.9k / -$1 | $172k / +$108 |
| join_touch + imbalance pull 0.6 + 2 bp fill cooldown | $42.5k / +$15 | $136k / +$70 |
| **Candidate A: 0.5 bp off fair, no skew, no vol term** | **$20.3k / +$10** | **$44.6k / -$8** |

(positive $ per 1M = cost, negative = earned)

no_commission: no variant gets near zero with meaningful volume. Paying 2 bp per
maker fill on top of 1-2 bp adverse selection needs >3 bp edge, at which point
almost nothing fills (<$1k per 1.5 h across 4 symbols).

Caveats: 1.5 h is noise-dominated (changing only the position cap moves Candidate A
by ~$40/M). Per-symbol signs flip between fill models. Needs >=1-2 weeks before go/no-go.
