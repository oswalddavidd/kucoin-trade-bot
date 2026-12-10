# Project context for Claude

Goal: a KuCoin Futures market-making bot that generates **volume** at **net-zero cost**. Profit is not the target.

## Layout
- `src/kbot/fees.py`: FeeModel (maker/taker, commission share, $/M volume bonus)
- `src/kbot/strategy.py`: Quoter. Pure logic with no I/O, shared by the backtester and the live bot.
- `src/kbot/backtest.py`: event replay over JSONL (`book` and `trade` events, `t` in ms, trade side = taker side)
- `src/kbot/recorder.py`: public WebSocket recorder (tickerV2 + execution topics)
- `src/kbot/synth.py`: synthetic data, for smoke tests only
- `.claude/skills/kucoin-*`: official KuCoin skills (read-only REST GET endpoints)

## Rules
- Maker-only: every order is post-only. Never add market or taker orders except in an explicit stop/kill path.
- Every live order must set `stp` (self-trade prevention). Never generate trades against our own orders or sub-accounts.
- Keep `commission_rate` and `volume_bonus_per_million` at 0 by default. They apply only after KuCoin confirms eligibility in writing.
- Strategy changes need a test in `tests/` and a before/after backtest summary.
- Run tests with `python -m pytest -q`.
