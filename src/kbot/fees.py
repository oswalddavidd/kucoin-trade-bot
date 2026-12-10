"""Fee model: exchange fees minus affiliate commission and volume bonus.

All rates are fractions (0.0002 == 0.02%).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FeeModel:
    maker: float = 0.0002          # KuCoin Futures VIP0 maker
    taker: float = 0.0006          # KuCoin Futures VIP0 taker
    commission_rate: float = 0.0   # share of fees returned (e.g. 0.70) -- ONLY if confirmed eligible
    volume_bonus_per_million: float = 0.0  # USD per $1M notional (e.g. 60) -- ONLY if confirmed eligible

    def gross_fee(self, notional: float, is_maker: bool) -> float:
        return abs(notional) * (self.maker if is_maker else self.taker)

    def net_fee(self, notional: float, is_maker: bool) -> float:
        """Fee after commission and volume bonus. Can be negative."""
        gross = self.gross_fee(notional, is_maker)
        rebate = gross * self.commission_rate
        bonus = abs(notional) * self.volume_bonus_per_million / 1_000_000
        return gross - rebate - bonus

    def net_round_trip_rate(self, maker_both_sides: bool = True) -> float:
        """Net cost of a buy + sell, as a fraction of one side's notional."""
        one = 1.0
        if maker_both_sides:
            return 2 * self.net_fee(one, True)
        return self.net_fee(one, True) + self.net_fee(one, False)
