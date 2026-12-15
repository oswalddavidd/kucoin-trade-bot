import math

from kbot.backtest import run
from kbot.fees import FeeModel
from kbot.strategy import Quoter, StrategyParams
from kbot.synth import generate


def test_fee_break_even_with_commission_and_bonus():
    # Futures VIP0 maker 0.02%, 70% commission, $60/M bonus -> net zero per $1M
    f = FeeModel(maker=0.0002, commission_rate=0.70, volume_bonus_per_million=60)
    assert math.isclose(f.net_fee(1_000_000, True), 0.0, abs_tol=1e-9)
    # Proposal's 70/30 taker/maker blend: $480 fees, $396 back -> $84 cost
    blended = 0.7 * f.net_fee(1_000_000, False) + 0.3 * f.net_fee(1_000_000, True)
    assert math.isclose(blended, 84.0, abs_tol=1e-6)


def test_quotes_never_cross_and_respect_min_edge():
    p = StrategyParams(tick=0.01, lot=0.01)
    q = Quoter(p, FeeModel())
    qt = q.quote(0.0, 100.00, 100.01, position=0.0)
    assert qt.bid_px < 100.01 and qt.ask_px > 100.00
    assert qt.ask_px - qt.bid_px >= 2 * q.min_half_spread(100.005) - 2 * p.tick


def test_soft_cap_quotes_reducing_side_only():
    p = StrategyParams(tick=0.01, lot=0.01, soft_cap_notional=1000)
    q = Quoter(p, FeeModel())
    long_q = q.quote(0.0, 100.0, 100.01, position=20.0)   # $2000 long
    assert long_q.bid_px is None and long_q.ask_px is not None


def test_long_inventory_skews_quotes_down():
    p = StrategyParams(tick=0.01, lot=0.01)
    flat = Quoter(p, FeeModel()).quote(0.0, 100.0, 100.01, 0.0)
    longq = Quoter(p, FeeModel()).quote(0.0, 100.0, 100.01, 10.0)
    assert longq.ask_px <= flat.ask_px and longq.bid_px <= flat.bid_px


def test_backtest_runs_and_accounts_consistently():
    evs = sorted(generate(hours=0.5), key=lambda e: e["t"])
    res = run(evs, StrategyParams(tick=0.01, lot=0.01), FeeModel(), fill_mode="touch")
    assert res.fills > 0 and res.volume > 0
    assert math.isclose(res.net_pnl, res.spread_pnl - res.net_fees, abs_tol=1e-9)


def test_report_writes_all_scenarios(tmp_path):
    import csv, json
    from kbot.report import main as report_main
    seg = tmp_path / "seg"; seg.mkdir()
    evs = sorted(generate(hours=0.2), key=lambda e: e["t"])
    (seg / "TESTUSDTM-20261210.jsonl").write_text("\n".join(json.dumps(e) for e in evs))
    (seg / "contracts.json").write_text(json.dumps({"TESTUSDTM": {"multiplier": 0.01, "tick": 0.01, "lot": 1}}))
    out = tmp_path / "res.csv"
    report_main(["--data", str(seg), "--segment-start", "2026-12-10T00:00:00Z", "--out", str(out)])
    rows = list(csv.DictReader(open(out)))
    assert len(rows) == 4 and {r["scenario"] for r in rows} == {"no_commission", "commission_70_bonus_60"}


def test_bps_skew_moves_quotes_on_high_priced_contracts():
    # XBT-like: tick 0.1 on a ~100k price. Tick-based skew barely moves; bps skew must.
    base = StrategyParams(tick=0.1, lot=0.001, order_notional=500)
    flat = Quoter(base, FeeModel()).quote(0.0, 100_000.0, 100_000.1, 0.0)
    tick_long = Quoter(base, FeeModel()).quote(0.0, 100_000.0, 100_000.1, 0.01)   # $1000 long
    from dataclasses import replace
    bps_long = Quoter(replace(base, skew_bps_per_order=1.0), FeeModel()).quote(
        0.0, 100_000.0, 100_000.1, 0.01)
    assert flat.ask_px - tick_long.ask_px <= 0.2               # ~0.01 bp: effectively no skew
    assert flat.ask_px - bps_long.ask_px >= 19.0               # 2 orders x 1 bp ~ $20


def test_microprice_leans_toward_heavier_side():
    from dataclasses import replace
    p = replace(StrategyParams(tick=0.01, lot=0.01), use_microprice=True)
    heavy_bid = Quoter(p, FeeModel()).quote(0.0, 100.0, 100.02, 0.0, bid_size=90, ask_size=10)
    heavy_ask = Quoter(p, FeeModel()).quote(0.0, 100.0, 100.02, 0.0, bid_size=10, ask_size=90)
    assert heavy_bid.bid_px >= heavy_ask.bid_px and heavy_bid.ask_px >= heavy_ask.ask_px
    assert (heavy_bid.bid_px, heavy_bid.ask_px) != (heavy_ask.bid_px, heavy_ask.ask_px)


def test_new_knobs_default_to_original_behaviour():
    p = StrategyParams(tick=0.01, lot=0.01)
    a = Quoter(p, FeeModel()).quote(0.0, 100.0, 100.01, 3.0)
    b = Quoter(p, FeeModel()).quote(0.0, 100.0, 100.01, 3.0, bid_size=50, ask_size=1)
    assert (a.bid_px, a.ask_px) == (b.bid_px, b.ask_px)


def test_sweep_runs_on_segment_dirs(tmp_path):
    import gzip, json
    from kbot.sweep import sweep
    seg = tmp_path / "20261210T0000"; seg.mkdir()
    evs = sorted(generate(hours=0.1), key=lambda e: e["t"])
    with gzip.open(seg / "TESTUSDTM-20261210.jsonl.gz", "wt") as fh:
        fh.write("\n".join(json.dumps(e) for e in evs))
    (seg / "contracts.json").write_text(json.dumps({"TESTUSDTM": {"multiplier": 0.01, "tick": 0.01, "lot": 1}}))
    rows = sweep(tmp_path, {"skew_bps_per_order": [0.0, 1.0]}, ["no_commission"], ["touch"])
    assert {r["symbol"] for r in rows} == {"TESTUSDTM", "ALL"} and len(rows) == 4


def test_fill_cooldown_widens_only_the_filled_side_and_decays():
    from dataclasses import replace
    p = replace(StrategyParams(tick=0.01, lot=0.01), fill_widen_bps=10.0, fill_widen_secs=20.0)
    base = Quoter(p, FeeModel()).quote(100.0, 100.0, 100.01, 0.0)
    just = Quoter(p, FeeModel()).quote(100.0, 100.0, 100.01, 0.0, last_buy_fill_t=100.0)
    later = Quoter(p, FeeModel()).quote(100.0, 100.0, 100.01, 0.0, last_buy_fill_t=70.0)
    assert just.bid_px <= base.bid_px - 0.09 and just.ask_px == base.ask_px
    assert later.bid_px == base.bid_px


def test_join_touch_quotes_at_best_prices_when_flat():
    from dataclasses import replace
    p = replace(StrategyParams(tick=0.1, lot=0.001), join_touch=True)
    q = Quoter(p, FeeModel()).quote(0.0, 46_000.0, 46_000.1, 0.0)
    assert math.isclose(q.bid_px, 46_000.0) and math.isclose(q.ask_px, 46_000.1)


def test_sweep_ranks_zero_volume_last():
    from kbot.sweep import rank_key
    zero = {"volume_usd": 0.0, "net_pnl": 0.0, "net_cost_per_million": ""}
    lossy = {"volume_usd": 1000.0, "net_pnl": -1.0, "net_cost_per_million": 1000.0}
    assert rank_key(lossy) < rank_key(zero)


def test_imbalance_pull_drops_thin_side_but_never_the_reducing_side():
    from dataclasses import replace
    p = replace(StrategyParams(tick=0.01, lot=0.01), join_touch=True, imbalance_pull=0.5)
    thin_bid = Quoter(p, FeeModel()).quote(0.0, 100.0, 100.01, 0.0, bid_size=5, ask_size=95)
    assert thin_bid.bid_px is None and thin_bid.ask_px is not None
    short = Quoter(p, FeeModel()).quote(0.0, 100.0, 100.01, -3.0, bid_size=5, ask_size=95)
    assert short.bid_px is not None      # buying reduces a short: keep it


def test_flow_pull_steps_aside_from_one_sided_selling():
    from dataclasses import replace
    p = replace(StrategyParams(tick=0.01, lot=0.01), flow_pull=0.6, flow_halflife_secs=5.0)
    q = Quoter(p, FeeModel())
    for k in range(5):
        q.on_trade(float(k), 100.0, 10.0, "sell")
    assert q.flow(5.0) < -0.9
    flat = q.quote(5.0, 100.0, 100.01, 0.0)
    assert flat.bid_px is None and flat.ask_px is not None
    short = q.quote(5.0, 100.0, 100.01, -3.0)
    assert short.bid_px is not None        # buying reduces the short: keep it
