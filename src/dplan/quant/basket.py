"""Shared arithmetic for TRIM, SELL and SWAP: weight encoding and the whole-batch precheck [code].

Weight encoding (TRIM spec §6.2): a target in shares is written to the D-Plan as a weight. Any
weight in [q P / N, (q + 1000) P / N) gives back q under the official floor formula; we pick an
interior value and check it with dplan.orders.target_shares, the very function that will turn it
into an order, so the D-Plan reproduces the planned shares exactly.

Batch precheck (TRIM §7, SELL §9, SWAP §8): every trade of the day priced at the T-1 close, one
fee for the day's total (rounded half up to whole NTD), tax on sells, then cash ratio, holding
count and weights against the limits. It is an estimate: fills happen at the day's average price.
"""

import math
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from dplan.orders import LOT, target_shares

COMMISSION_RATE = Decimal("0.001425")
TAX_RATE = Decimal("0.003")


def encode_weight(shares: int, price: float, nav: int, cap: float) -> float | None:
    """A weight (6 decimals) that the official formula turns back into `shares`, within (0, cap].

    None when no such weight exists (e.g. the shares are worth more than the cap allows).
    """
    if shares <= 0:
        return 0.0 if shares == 0 else None
    low = shares * price / nav
    high = min((shares + LOT) * price / nav, cap)
    if not low < high:
        return None
    for fraction in (0.5, 0.25, 0.75, 0.1, 0.9):
        weight = round(low + fraction * (high - low), 6)
        if low <= weight <= cap and target_shares(weight, nav, price) == shares:
            return weight
    return None


def day_fee(amount: Decimal) -> Decimal:
    """Commission on the day's total traded amount, rounded half up to whole NTD."""
    return (COMMISSION_RATE * amount).quantize(Decimal(1), rounding=ROUND_HALF_UP)


@dataclass
class BasketCheck:
    buy_amount: float
    sell_amount: float
    fee: float
    tax: float
    cash_after: float
    nav_after: float
    holdings_after: int
    over_cap: dict[str, float] = field(default_factory=dict)  # code -> weight after
    over_group_cap: dict[int, float] = field(default_factory=dict)  # group -> weight after
    problems: list[str] = field(default_factory=list)

    @property
    def cash_ratio(self) -> float:
        return self.cash_after / self.nav_after

    @property
    def ok(self) -> bool:
        return not self.problems


def precheck(
    current: dict[str, int],
    target: dict[str, int],
    prices: dict[str, float],
    *,
    cash: float,
    nav: float,
    caps: dict[str, float],
    min_holdings: int,
    max_holdings: int,
    cash_max: float,
    cash_min: float = 0.0,
    groups: dict[str, int] | None = None,
    group_cap: float | None = None,
) -> BasketCheck:
    """Check the portfolio after moving every holding from `current` to `target` shares.

    Codes missing from `target` keep their current shares. Problems use the SWAP spec's names:
    NEEDS_REALLOCATION (too much cash), CASH_BELOW_MIN, NEEDS_REPLACEMENT (too few holdings),
    TOO_MANY_HOLDINGS, REVIEW_REBALANCE (a stock or group over its cap).
    """
    after = {**current, **target}
    buy = sum(
        (after[c] - current.get(c, 0)) * prices[c] for c in after if after[c] > current.get(c, 0)
    )
    sell = sum(
        (current[c] - after.get(c, 0)) * prices[c] for c in current if after.get(c, 0) < current[c]
    )
    fee = day_fee(Decimal(str(round(buy + sell, 2))))
    tax = TAX_RATE * Decimal(str(round(sell, 2)))
    costs = float(fee + tax)
    cash_after = cash + sell - buy - costs
    nav_after = nav - costs
    held = {c: s for c, s in after.items() if s > 0}
    check = BasketCheck(buy, sell, float(fee), float(tax), cash_after, nav_after, len(held))

    ratio = Decimal(str(cash_after)) / Decimal(str(nav_after))
    if ratio > Decimal(str(cash_max)):
        check.problems.append(f"NEEDS_REALLOCATION: cash {float(ratio):.2%} > {cash_max:.0%}")
    if ratio < Decimal(str(cash_min)):
        check.problems.append(f"CASH_BELOW_MIN: cash {float(ratio):.2%} < {cash_min:.0%}")
    if len(held) < min_holdings:
        check.problems.append(f"NEEDS_REPLACEMENT: {len(held)} holdings < {min_holdings}")
    if len(held) > max_holdings:
        check.problems.append(f"TOO_MANY_HOLDINGS: {len(held)} holdings > {max_holdings}")
    for code, shares in held.items():
        weight = Decimal(shares) * Decimal(str(prices[code])) / Decimal(str(nav_after))
        if weight > Decimal(str(caps[code])):
            check.over_cap[code] = float(weight)
    if check.over_cap:
        check.problems.append(f"REVIEW_REBALANCE: over the stock cap {sorted(check.over_cap)}")
    if groups is not None and group_cap is not None:
        totals: dict[int, float] = {}
        for code, shares in held.items():
            if code in groups:
                totals[groups[code]] = totals.get(groups[code], 0.0) + shares * prices[code]
        for group, value in totals.items():
            if value / nav_after > group_cap:
                check.over_group_cap[group] = value / nav_after
        if check.over_group_cap:
            check.problems.append(f"REVIEW_RISK: over the group cap {sorted(check.over_group_cap)}")
    return check


def lots_down(value: float) -> int:
    """Whole lots in `value` shares, rounded down."""
    return LOT * math.floor(value / LOT)
