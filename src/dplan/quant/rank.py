"""Cross-sectional ranks shared by every quant module (docs/spec/BUY-v2.0-EXCEL106.md §4).

Values rank from small to large, ties take the average rank, missing values do not take part:

    Q(x) = (rank(x) - 1) / (n - 1),   Z(x) = 2 Q(x) - 1,   with Q = 0.5, Z = 0 when n <= 1.

A stock factor blends its rank within its group and within the whole pool, trusting the group
rank more when the group has more valid values for that factor:

    Z_i(x) = n_g / (n_g + k) * Z_g(x_i) + k / (n_g + k) * Z_A(x_i),   k = shrinkage (5)
"""

import pandas as pd


def q_rank(values: pd.Series) -> pd.Series:
    """Q in [0, 1] for the valid values; NaN stays NaN."""
    valid = values.dropna()
    n = len(valid)
    if n == 0:
        return values.astype(float) * float("nan")
    if n == 1:
        q = pd.Series(0.5, index=valid.index)
    else:
        q = (valid.rank(method="average") - 1) / (n - 1)
    return q.reindex(values.index)


def z_rank(values: pd.Series) -> pd.Series:
    return 2 * q_rank(values) - 1


def _blend(values: pd.Series, groups: pd.Series, shrinkage: float, scorer) -> pd.Series:  # noqa: ANN001
    groups = groups.reindex(values.index)
    pool_score = scorer(values)
    group_score = values.groupby(groups).transform(scorer)
    n_group = values.notna().groupby(groups).transform("sum")
    weight = n_group / (n_group + shrinkage)
    return (weight * group_score + (1 - weight) * pool_score).where(values.notna())


def shrunk_z(values: pd.Series, groups: pd.Series, shrinkage: float = 5) -> pd.Series:
    """Z_i: the group and pool Z ranks blended by the group's valid count."""
    return _blend(values, groups, shrinkage, z_rank)


def shrunk_positive_q(values: pd.Series, groups: pd.Series, shrinkage: float = 5) -> pd.Series:
    """Q+ blended the same way: 1[x > 0] * Q(x), ranks taken over all valid values, zeros included
    (the overheat penalty, spec §10)."""

    def positive_q(x: pd.Series) -> pd.Series:
        return q_rank(x).where(x > 0, 0.0).where(x.notna())

    return _blend(values, groups, shrinkage, positive_q)
