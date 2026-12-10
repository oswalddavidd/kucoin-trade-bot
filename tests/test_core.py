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
