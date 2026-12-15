"""Maker-only quoting logic with inventory skew and risk guards.

Pure logic, no I/O: the same code runs in the backtester and (later) live.
Units: prices in quote currency, sizes/positions in base units.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .fees import FeeModel


@dataclass
class StrategyParams:
    tick: float = 0.1                 # price tick size of the instrument
    lot: float = 0.001                # minimum size increment (base units)
    order_notional: float = 500.0     # quote notional per order
    edge_buffer_ticks: int = 1        # extra edge on top of net fee breakeven
    vol_mult: float = 1.0             # k: half_spread >= k * sigma * mid
    skew_ticks_per_order: float = 0.5 # gamma: ticks of skew per order-size of inventory
    soft_cap_notional: float = 2000.0 # above this, quote only the reducing side
    hard_cap_notional: float = 5000.0 # above this, quote nothing new on the increasing side
    refresh_ticks: int = 2            # requote if mid moved this many ticks
    refresh_secs: float = 5.0         # ...or this long since last quote
    vol_halflife_secs: float = 30.0   # EWMA half-life for volatility
    vol_pause: float = 0.002          # pause quoting if 1s sigma (fraction) exceeds this
    daily_loss_limit: float = 50.0    # stop for the day when net PnL < -limit (quote ccy)
    stale_inventory_secs: float = 120.0  # after this, join best price on the reducing side
    # Price-relative knobs (basis points of mid). Tick-based knobs above are tiny on
    # high-priced contracts (1 XBT tick ~ 0.01 bp), so these scale with price instead.
    # Defaults of 0 / False keep the original behaviour.
    edge_buffer_bps: float = 0.0      # extra edge, bps of mid, on top of fee breakeven
    skew_bps_per_order: float = 0.0   # bps of mid shifted per order-size of inventory
    use_microprice: bool = False      # size-weighted reference price instead of mid
    join_touch: bool = False          # quote AT best bid/ask (then skew/cooldown), ignoring
                                      # the fee/vol half-spread: for zero-net-fee regimes only
    imbalance_pull: float = 0.0       # if >0: drop the bid when (bsz-asz)/(bsz+asz) < -x
                                      # (thin bid, likely to tick down), drop the ask when > x
    flow_pull: float = 0.0            # if >0: pull the side being hit when recent taker flow
                                      # is one-sided: |signed/total| EWMA notional > x
    flow_halflife_secs: float = 5.0
    fill_widen_bps: float = 0.0       # after a fill, widen THAT side by this many bps...
    fill_widen_secs: float = 0.0      # ...decaying linearly to 0 over this many seconds


@dataclass
class Quote:
    bid_px: float | None
    bid_qty: float
    ask_px: float | None
    ask_qty: float
    reason: str = ""


@dataclass
class VolEstimator:
    """EWMA of squared log mid returns, normalised to a 1-second horizon."""
    halflife_secs: float
    var_per_sec: float = 0.0
    last_mid: float | None = None
    last_t: float | None = None
    _warm: int = field(default=0, repr=False)

    def update(self, t: float, mid: float) -> None:
        if self.last_mid is not None and self.last_t is not None and t > self.last_t:
            dt = t - self.last_t
            r = math.log(mid / self.last_mid)
            alpha = 1 - 0.5 ** (dt / self.halflife_secs)
            self.var_per_sec = (1 - alpha) * self.var_per_sec + alpha * (r * r / dt)
            self._warm += 1
        self.last_mid, self.last_t = mid, t

    @property
    def sigma_1s(self) -> float:
        return math.sqrt(max(self.var_per_sec, 0.0))

    @property
    def warm(self) -> bool:
        return self._warm >= 20


def _round_down(x: float, step: float) -> float:
    return math.floor(x / step + 1e-9) * step


def _round_up(x: float, step: float) -> float:
    return math.ceil(x / step - 1e-9) * step


class Quoter:
    def __init__(self, params: StrategyParams, fees: FeeModel):
        self.p = params
        self.fees = fees
        self.vol = VolEstimator(params.vol_halflife_secs)
        self._flow_signed = self._flow_total = 0.0
        self._flow_t: float | None = None

    def on_trade(self, t: float, px: float, qty: float, taker_side: str) -> None:
        """Feed public trades (taker side) for the flow filter."""
        if self._flow_t is not None and t > self._flow_t:
            decay = 0.5 ** ((t - self._flow_t) / self.p.flow_halflife_secs)
            self._flow_signed *= decay
            self._flow_total *= decay
        self._flow_t = t
        n = px * qty
        self._flow_signed += n if taker_side == "buy" else -n
        self._flow_total += n

    def flow(self, t: float) -> float:
        """Recent taker flow in [-1, 1]: +1 all aggressive buying, -1 all selling."""
        return self._flow_signed / self._flow_total if self._flow_total > 0 else 0.0

    def min_half_spread(self, mid: float) -> float:
        """Half-spread (price units) needed to break even on a maker round trip."""
        rt = max(self.fees.net_round_trip_rate(maker_both_sides=True), 0.0)
        return (mid * rt / 2 + self.p.edge_buffer_ticks * self.p.tick
                + mid * self.p.edge_buffer_bps / 10_000)

    def quote(self, t: float, best_bid: float, best_ask: float, position: float,
              day_pnl: float = 0.0, inventory_age: float = 0.0,
              bid_size: float = 0.0, ask_size: float = 0.0,
              last_buy_fill_t: float | None = None, last_sell_fill_t: float | None = None) -> Quote:
        p = self.p
        mid = (best_bid + best_ask) / 2
        self.vol.update(t, mid)
        ref = mid
        if p.use_microprice and bid_size > 0 and ask_size > 0:
            # Heavier bid size -> price more likely to tick up -> lean the reference up.
            ref = (best_bid * ask_size + best_ask * bid_size) / (bid_size + ask_size)

        if day_pnl < -p.daily_loss_limit:
            return Quote(None, 0, None, 0, "daily_loss_limit")
        if self.vol.warm and self.vol.sigma_1s > p.vol_pause:
            return Quote(None, 0, None, 0, "vol_pause")

        half = max(self.min_half_spread(mid), p.vol_mult * self.vol.sigma_1s * mid)

        qty = max(_round_down(p.order_notional / mid, p.lot), p.lot)
        inv_orders = position * mid / p.order_notional        # inventory in "order units"
        skew = inv_orders * (p.skew_ticks_per_order * p.tick
                             + mid * p.skew_bps_per_order / 10_000)  # long -> shift quotes down

        # Fill cooldown: a fill that was swept through often means the move continues,
        # so back off on the side that just filled.
        def widen(last_t: float | None) -> float:
            if p.fill_widen_bps <= 0 or p.fill_widen_secs <= 0 or last_t is None:
                return 0.0
            left = 1 - (t - last_t) / p.fill_widen_secs
            return mid * p.fill_widen_bps / 10_000 * max(left, 0.0)

        if p.join_touch:
            bid_base, ask_base = best_bid, best_ask
        else:
            bid_base, ask_base = ref - half, ref + half
        bid = _round_down(bid_base - skew - widen(last_buy_fill_t), p.tick)
        ask = _round_up(ask_base - skew + widen(last_sell_fill_t), p.tick)

        # Stale inventory: join the touch on the reducing side (still maker).
        if inventory_age > p.stale_inventory_secs and position != 0:
            if position > 0:
                ask = min(ask, best_ask)
            else:
                bid = max(bid, best_bid)

        # Post-only: never cross the book.
        bid = min(bid, best_ask - p.tick)
        ask = max(ask, best_bid + p.tick)

        pos_notional = position * mid
        bid_qty, ask_qty = qty, qty
        reason = "two_sided"
        if pos_notional >= p.soft_cap_notional:
            bid_qty, reason = 0.0, "soft_cap_long"
        elif pos_notional <= -p.soft_cap_notional:
            ask_qty, reason = 0.0, "soft_cap_short"
        if pos_notional >= p.hard_cap_notional:
            bid_qty, reason = 0.0, "hard_cap_long"
        if pos_notional <= -p.hard_cap_notional:
            ask_qty, reason = 0.0, "hard_cap_short"

        if p.imbalance_pull > 0 and bid_size > 0 and ask_size > 0:
            imb = (bid_size - ask_size) / (bid_size + ask_size)
            # Never pull the side that reduces inventory.
            if imb < -p.imbalance_pull and position >= 0:
                bid_qty, reason = 0.0, "imbalance_pull_bid"
            elif imb > p.imbalance_pull and position <= 0:
                ask_qty, reason = 0.0, "imbalance_pull_ask"

        if p.flow_pull > 0:
            f = self.flow(t)
            if f < -p.flow_pull and position >= 0:      # sellers hitting bids: step aside
                bid_qty, reason = 0.0, "flow_pull_bid"
            elif f > p.flow_pull and position <= 0:     # buyers lifting asks
                ask_qty, reason = 0.0, "flow_pull_ask"

        return Quote(bid if bid_qty else None, bid_qty, ask if ask_qty else None, ask_qty, reason)
