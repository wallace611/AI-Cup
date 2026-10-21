"""Plain-text blocks for the review stage's prompt, and small portfolio helpers [code].

The ETF strategy (config/etf_strategy.yaml) and the observations are rendered the same way every
day, so the prompt stays consistent and the rendering is testable.
"""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from dplan.models import Observation, PortfolioContext
from dplan.paths import ETF_STRATEGY_PATH


def load_strategy(path: Path = ETF_STRATEGY_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def strategy_text(strategy: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"名稱：{strategy['name']}",
            f"主題：{strategy['theme']}",
            f"投資理念：{strategy['philosophy']}",
            f"選股因子：{'、'.join(strategy['factors'])}",
            f"風險升高時：{'、'.join(strategy['risk_off_behavior'])}",
        ]
    )


def holding_weights(context: PortfolioContext) -> dict[str, float]:
    return {
        t: shares * context.prev_close[t] / context.prev_nav
        for t, shares in context.holdings.items()
    }


def observations_text(observations: Sequence[Observation]) -> str:
    return "\n".join(
        f"{o.obs_id} [{o.topic or '-'}] {o.statement} | values "
        f"{json.dumps(o.values, ensure_ascii=False)}"
        for o in observations
    )
