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

## Round 3 — 5.5 h of data (11 segments), 2026-12-15

**Candidate A failed out of sample.** On the 8 segments recorded after it was chosen
(commission scenario): through $243k / +$151 per 1M, touch $343k / +$179 per 1M;
positive in only 1-3 of 8 segments. The round-2 result was noise.

Loss decomposition (Candidate A, out of sample, commission, through): price moves
against each fill by $130-230 per 1M within 1 s on every symbol and does not revert
by 120 s. Fills are taker sweeps through our level (informed or momentum flow).

New knob tested: `flow_pull` (pull the side being hit when recent taker flow is
one-sided). Tuned on segments 1-5, tested on 6-11:

| Held-out segments 6-11 | commission through | commission touch | no_commission through | no_commission touch |
|---|---|---|---|---|
| Current defaults | $129k / +$129 | $181k / +$167 | $74k / +$172 | $95k / +$208 |
| 0.5 bp off fair, no vol term | $193k / +$135 | $275k / +$182 | $53k / +$226 | $67k / +$162 |
| + flow_pull 0.3 (best in train) | $144k / +$290 | $213k / +$220 | $33k / +$353 | $49k / +$140 |

**Conclusion after 3 rounds:** no maker-only variant tried (bps skew, edge, microprice,
join-touch, book-imbalance pull, post-fill cooldown, flow pull, caps) gets near net zero
out of sample, with or without the 70% commission + $60/M bonus. Realistic cost is
~$130-210 per $1M of volume. Further tuning on this data would overfit. What could change
the economics is outside the strategy: lower or negative maker fees (VIP tier or a
KuCoin market-maker program), and confirmed commission/bonus.
