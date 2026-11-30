"""Constant-product bonding curve and post-migration AMM math.

Curve model (virtual + real reserves):
    X = virtual_token + real_token      (token reserve used for pricing)
    Y = virtual_quote + real_quote      (quote reserve, treated as USD)
    k = X * Y                           (constant product)
    price = Y / X                       (quote per token)

Post-migration AMM:  price = Reserve_Quote / Reserve_Token.

Liquidity depth:     lp_to_mcap = lp_usd / market_cap_usd.

All amounts are plain floats. Quote is assumed to be USD for the USD-denominated outputs.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Curve:
    virtual_quote: float
    virtual_token: float
    real_quote: float = 0.0
    real_token: float = 0.0

    def __post_init__(self):
        for name in ("virtual_quote", "virtual_token", "real_quote", "real_token"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be >= 0")
        if self.X <= 0 or self.Y <= 0:
            raise ValueError("curve needs positive token and quote reserves")

    @property
    def X(self) -> float:
        return self.virtual_token + self.real_token

    @property
    def Y(self) -> float:
        return self.virtual_quote + self.real_quote

    @property
    def k(self) -> float:
        return self.X * self.Y

    @property
    def price(self) -> float:
        return self.Y / self.X


def amm_price(reserve_quote: float, reserve_token: float) -> float:
    """Post-migration pool price = Reserve_Quote / Reserve_Token."""
    if reserve_quote <= 0 or reserve_token <= 0:
        raise ValueError("reserves must be positive")
    return reserve_quote / reserve_token


def required_inflow_for_price(curve: Curve, target_price: float) -> float:
    """Extra quote needed to move the marginal price from curve.price to target_price."""
    if target_price <= curve.price:
        raise ValueError("target_price must be above the current price")
    y_new = math.sqrt(curve.k * target_price)
    return y_new - curve.Y


def required_inflow_for_multiplier(curve: Curve, multiplier: float) -> float:
    """Quote inflow (USD) needed for the price to reach multiplier x current price."""
    if multiplier <= 1:
        raise ValueError("multiplier must be > 1")
    return required_inflow_for_price(curve, multiplier * curve.price)


def buy_quote(curve: Curve, quote_in: float) -> float:
    """Tokens received for quote_in (constant product, no fee)."""
    if quote_in < 0:
        raise ValueError("quote_in must be >= 0")
    y_new = curve.Y + quote_in
    x_new = curve.k / y_new
    return curve.X - x_new


def sell_tokens(curve: Curve, tokens_in: float) -> float:
    """Quote received for selling tokens_in into the curve."""
    if tokens_in < 0:
        raise ValueError("tokens_in must be >= 0")
    x_new = curve.X + tokens_in
    y_new = curve.k / x_new
    return curve.Y - y_new


def exit_slippage_pct(curve: Curve, position_usd: float) -> float:
    """Slippage (%) when a position valued at spot is sold back into the curve.

    The position is position_usd worth of tokens at the current marginal price.
    Slippage = 1 - proceeds / position_usd.
    """
    if position_usd <= 0:
        raise ValueError("position_usd must be > 0")
    tokens = position_usd / curve.price
    proceeds = sell_tokens(curve, tokens)
    return (1 - proceeds / position_usd) * 100


def entry_impact_pct(curve: Curve, position_usd: float) -> float:
    """Price impact (%) of buying position_usd of tokens: avg fill vs spot."""
    if position_usd <= 0:
        raise ValueError("position_usd must be > 0")
    tokens = buy_quote(curve, position_usd)
    avg_price = position_usd / tokens
    return (avg_price / curve.price - 1) * 100


def round_trip_slippage_pct(curve: Curve, position_usd: float, fee_pct: float = 0.0) -> float:
    """Buy position_usd, then sell all tokens back. Loss as % of position_usd.

    On a fee-free constant-product curve a round trip returns the original quote exactly
    (path independence), so the loss comes only from fees. fee_pct is charged on each leg.
    """
    if position_usd <= 0:
        raise ValueError("position_usd must be > 0")
    fee = fee_pct / 100
    tokens = buy_quote(curve, position_usd * (1 - fee))
    y_new = curve.Y + position_usd * (1 - fee)
    post = Curve(virtual_quote=0.0, virtual_token=curve.k / y_new,
                 real_quote=y_new, real_token=0.0)
    back = sell_tokens(post, tokens) * (1 - fee)
    return (1 - back / position_usd) * 100


def market_cap(price: float, total_supply: float) -> float:
    return price * total_supply


def lp_to_mcap_ratio(lp_usd: float, market_cap_usd: float) -> float:
    if market_cap_usd <= 0:
        raise ValueError("market_cap_usd must be > 0")
    return lp_usd / market_cap_usd


def curve_report(curve: Curve, position_usd: float, multipliers=(2.0, 5.0, 10.0),
                 fee_pct: float = 0.0) -> dict:
    return {
        "price": curve.price,
        "k": curve.k,
        "targets": [
            {"multiplier": m,
             "target_price": m * curve.price,
             "required_inflow_usd": required_inflow_for_multiplier(curve, m)}
            for m in multipliers
        ],
        "position_usd": position_usd,
        "entry_impact_pct": entry_impact_pct(curve, position_usd),
        "exit_slippage_pct": exit_slippage_pct(curve, position_usd),
        "round_trip_slippage_pct": round_trip_slippage_pct(curve, position_usd, fee_pct),
    }
