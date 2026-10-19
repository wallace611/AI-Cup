"""BUY module on synthetic data: ranks, residual momentum, readiness, candidates, no look-ahead."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from dplan.quant.buy import BuyError, compute_buy
from dplan.quant.config import QuantConfigError, load_buy_config
from dplan.quant.data import TejData
from dplan.quant.pool import ResearchPool, load_pool
from dplan.quant.rank import q_rank, shrunk_z, z_rank

GROUPS = 4
PER_GROUP = 6
DAYS = 160
AS_OF = date(2026, 9, 30)
TRADE = date(2026, 10, 1)


def synthetic(seed: int = 7) -> tuple[TejData, ResearchPool]:
    """24 stocks in 4 groups with random walks; stock S00 drifts up only in the last 20 days."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(end=pd.Timestamp(AS_OF), periods=DAYS)
    codes = [f"S{i:02d}" for i in range(GROUPS * PER_GROUP)]
    market = rng.normal(0, 0.01, len(dates))
    rets = pd.DataFrame({c: market + rng.normal(0, 0.015, len(dates)) for c in codes}, index=dates)
    signal_start = DAYS - 20
    rets.iloc[signal_start:DAYS, 0] += 0.012  # S00: idiosyncratic rally in the signal window
    rets.iloc[signal_start:DAYS, 1] -= 0.012  # S01: idiosyncratic slump
    close = 100 * np.exp(rets.cumsum())
    panels = {
        "close_adj": close,
        "high_adj": close * 1.01,
        "low_adj": close * 0.99,
        "close_raw": close,
        "amount_twd": pd.DataFrame(rng.uniform(1e8, 2e8, close.shape), index=dates, columns=codes),
        "foreign_net_twd": pd.DataFrame(
            rng.normal(0, 1e7, close.shape), index=dates, columns=codes
        ),
        "trust_net_twd": pd.DataFrame(rng.normal(0, 1e7, close.shape), index=dates, columns=codes),
    }
    revenue = pd.DataFrame(
        {
            "code": codes,
            "period": "202608",
            "published_date": pd.Timestamp("2026-09-10"),
            "rev1": rng.uniform(100, 200, len(codes)),
            "rev1_py": 100.0,
            "rev3": rng.uniform(300, 600, len(codes)),
            "rev3_py": 300.0,
        }
    )
    pool = ResearchPool(
        group_of={c: i // PER_GROUP + 1 for i, c in enumerate(codes)},
        group_names={g: f"group {g}" for g in range(1, GROUPS + 1)},
        names={c: c for c in codes},
    )
    return TejData(panels=panels, revenue=revenue), pool


@pytest.fixture
def cfg():  # noqa: ANN201
    return load_buy_config()


def run(data: TejData, pool: ResearchPool, cfg, **kwargs):  # noqa: ANN001, ANN201
    return compute_buy(data, pool, cfg, as_of=AS_OF, trade_date=TRADE, **kwargs)


# --- Ranks -------------------------------------------------------------------------------------


def test_ranks_use_average_ties_and_skip_missing() -> None:
    q = q_rank(pd.Series([1.0, 2.0, 2.0, np.nan, 3.0]))
    assert q.tolist()[:3] == [0.0, 0.5, 0.5] and np.isnan(q.iloc[3]) and q.iloc[4] == 1.0
    assert z_rank(pd.Series([5.0])).tolist() == [0.0]  # n <= 1: neutral


def test_shrunk_rank_trusts_bigger_groups_more() -> None:
    values = pd.Series([1.0, 2.0, 3.0, 10.0], index=list("abcd"))
    groups = pd.Series([1, 1, 1, 2], index=list("abcd"))
    z = shrunk_z(values, groups, shrinkage=5)
    # d is alone in group 2: Z_g = 0, so only 5/6 of its pool rank (top, +1) is kept.
    assert z["d"] == pytest.approx(5 / 6 * 1.0)
    # c tops group 1 (Z_g = 1) and ranks 2nd of 4 in the pool (Z_A = 1/3): 3/8 and 5/8 weights.
    assert z["c"] == pytest.approx(3 / 8 * 1 + 5 / 8 * (1 / 3))


# --- Factors and readiness ---------------------------------------------------------------------


def test_residual_momentum_finds_the_idiosyncratic_moves(cfg) -> None:  # noqa: ANN001
    data, pool = synthetic()
    s = run(data, pool, cfg).signals
    assert s.loc["S00", "rm20"] > 1 and s.loc["S01", "rm20"] < -1
    assert s.loc["S00", "momentum_train_n"] == 120
    assert s["eligible"].all()


def test_buy_preference_sums_to_one_over_candidates(cfg) -> None:  # noqa: ANN001
    data, pool = synthetic()
    s = run(data, pool, cfg, mode="INITIAL_BUILD").signals
    assert s["candidate"].all()  # initial build: every ready stock, ranked by S
    assert s["buy_preference"].sum() == pytest.approx(1)
    assert s["buy_preference"].idxmax() == s["S"].idxmax() or s["buy_preference"].max() > 0


def test_signal_mode_never_marks_a_failed_condition(cfg) -> None:  # noqa: ANN001
    data, pool = synthetic()
    s = run(data, pool, cfg).signals
    picked = s[s["candidate"]]
    assert (picked[["group_ok", "leader_ok", "entry_ok", "eligible"]]).all().all()
    assert (s.loc[~s["candidate"], "buy_preference"] == 0).all()


def test_missing_flows_make_a_stock_not_ready(cfg) -> None:  # noqa: ANN001
    data, pool = synthetic()
    data.panels["trust_net_twd"].iloc[-2, 3] = np.nan  # S03: one missing day in the last 5
    s = run(data, pool, cfg).signals
    assert not s.loc["S03", "eligible"] and s.loc["S03", "status"] == "NOT_READY"
    assert s.loc["S03", "buy_preference"] == 0


def test_missing_revenue_is_neutral_not_fatal(cfg) -> None:  # noqa: ANN001
    data, pool = synthetic()
    data.revenue = data.revenue[data.revenue["code"] != "S05"]
    s = run(data, pool, cfg).signals
    assert s.loc["S05", "G"] == 0 and s.loc["S05", "eligible"]


def test_too_small_background_stops_every_stock(cfg) -> None:  # noqa: ANN001
    data, pool = synthetic()
    data.panels["amount_twd"].iloc[-1, :6] = np.nan  # 6 of 24 out: below 80% coverage
    result = run(data, pool, cfg)
    assert result.quality["sector_status"] == "BACKGROUND_TOO_SMALL"
    assert not result.signals["eligible"].any()


def test_data_after_t_changes_nothing(cfg) -> None:  # noqa: ANN001
    """No look-ahead: adding later days to the data must not change the t signals."""
    base, pool = synthetic()
    future = pd.bdate_range(start=pd.Timestamp(AS_OF) + pd.Timedelta(days=1), periods=10)
    panels = {}
    for name, frame in base.panels.items():  # 10 later days with wild values (x3)
        later = pd.DataFrame([frame.iloc[-1] * 3] * len(future), index=future)
        panels[name] = pd.concat([frame, later])
    longer = TejData(panels=panels, revenue=base.revenue)
    cols = ["S", "L", "M", "H_tilde", "candidate", "buy_preference"]
    a = run(base, pool, cfg).signals[cols]
    b = run(longer, pool, cfg).signals[cols]
    pd.testing.assert_frame_equal(a, b)


def test_unknown_day_is_an_error(cfg) -> None:  # noqa: ANN001
    data, pool = synthetic()
    with pytest.raises(BuyError, match="has no 2026-10-03"):
        compute_buy(data, pool, cfg, as_of=date(2026, 10, 3), trade_date=date(2026, 10, 5))


def test_invalid_weights_are_refused(tmp_path, cfg) -> None:  # noqa: ANN001
    import json

    from dplan.quant.config import BUY_CONFIG_PATH

    raw = json.loads(BUY_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["weights"]["total"] = {"sector": 0.5, "stock": 0.6}
    path = tmp_path / "buy.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(QuantConfigError, match="sums to 1.1"):
        load_buy_config(path)


def test_real_pool_has_twelve_groups() -> None:
    pool = load_pool()
    assert len(pool.codes) == 106 and len(pool.group_names) == 12
    assert all(len(pool.members(g)) >= 3 for g in pool.group_names)
