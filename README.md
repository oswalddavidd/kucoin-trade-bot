# kucoin-trade-bot

A maker-only market-making bot for KuCoin Futures. The goal is **trading volume at net-zero cost**, not profit:

> spread captured + commission + volume bonus ≥ fees + inventory losses

## Status

| Piece | State |
|---|---|
| Fee model (fees, commission, volume bonus) | ✅ |
| Quoting strategy (inventory skew, caps, volatility pause, stale-inventory unwind) | ✅ |
| Event-replay backtester (fill model, latency, markouts) | ✅ |
| Market data recorder (WebSocket → JSONL) | ✅ written, not yet run against live KuCoin |
| Paper trading on live feed | ⏳ |
| Live execution (post-only orders, STP) | ⏳ |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export PYTHONPATH=src

# 1. Record real data (public, no API key). Leave running 1–2 weeks.
python -m kbot.recorder XBTUSDTM ETHUSDTM --out data/

# 2. Backtest on recorded data
cp config.example.toml config.toml   # set tick/lot from data/contracts.json
python -m kbot.backtest data/XBTUSDTM-20261211.jsonl --config config.toml

# 3. Compare: without vs. with affiliate commission + bonus
python -m kbot.backtest data/XBTUSDTM-20261211.jsonl --config config.toml --commission 0.7 --bonus 60

# Smoke test only (synthetic random walk, not for tuning)
python -m kbot.synth --hours 4 --out data/synth.jsonl
python -m pytest -q
```

## How it decides

1. **Reference price:** the book mid.
2. **Half-spread:** `max(net breakeven fee + buffer, k × 1s volatility × mid)`.
3. **Skew:** quotes shift against inventory (`γ` ticks per order-size held).
4. **Caps:** past the soft cap it quotes only the side that reduces the position; past the hard cap it stops adding.
5. **Guards:** pauses on volatility spikes, stops at the daily loss limit, and after `stale_inventory_secs` joins the best price on the reducing side.
6. **Post-only** always. Quotes never cross the book.

## Go / no-go metrics

- `net_pnl ≥ 0`, which is the whole point.
- `net_cost_per_million`: what $1M of volume really costs you.
- `markout_5s` / `markout_30s`: if these are consistently negative, informed flow is picking you off.
- `max_abs_position_notional`: inventory risk actually taken.

## Open questions (pending KuCoin BD)

- Does API/bot volume from referral-linked accounts earn the 70% commission and the $60/M bonus? The public referral terms say API trading is not eligible.
- Is volume the partner generates on their own accounts allowed?
- Does the "invitee VIP 3+ earns no commission" rule apply?

Until these are confirmed **in writing**, keep `commission_rate = 0` and `volume_bonus_per_million = 0` in `config.toml`.

## Rules this bot must never break

- **No self-trading.** Every live order sets `stp` (self-trade prevention). Wash trading can get VIP status and commissions revoked.
- Use a trade-only API key with an IP whitelist and withdrawals off.

## KuCoin skills

`.claude/skills/kucoin-*` comes from [Kucoin/kucoin-skills-hub](https://github.com/Kucoin/kucoin-skills-hub) (MIT, commit `a9bda62`). The skills give Claude Code read-only access to KuCoin market data, orders, and positions in this repo.
