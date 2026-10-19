"""Quant module settings (config/quant/*.json): weights, windows and thresholds.

A settings file is code: changing it changes decisions, so it must be committed. Weight groups
must be non-negative and sum to 1; an invalid file is an error, never silently normalized.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dplan.paths import REPO_ROOT

QUANT_CONFIG_DIR = REPO_ROOT / "config" / "quant"
BUY_CONFIG_PATH = QUANT_CONFIG_DIR / "buy_module_config.json"

_TOLERANCE = 1e-9


class QuantConfigError(Exception):
    """A settings file is missing a value or has invalid weights."""


@dataclass(frozen=True)
class BuyConfig:
    version: str
    weights: dict[str, Any]
    windows: dict[str, int]
    parameters: dict[str, float]
    sha256: str  # of the file as read, kept with every run's output

    def w(self, group: str) -> dict[str, float]:
        return self.weights[group]

    def p(self, name: str) -> float:
        return self.parameters[name]


def _check_weights(weights: dict[str, Any], path: Path) -> None:
    for name, group in weights.items():
        if name == "overheat_penalty":
            if group < 0:
                raise QuantConfigError(f"{path.name}: overheat_penalty must be >= 0")
            continue
        if any(v < 0 for v in group.values()):
            raise QuantConfigError(f"{path.name}: weights.{name} has a negative weight")
        if abs(sum(group.values()) - 1) > _TOLERANCE:
            raise QuantConfigError(
                f"{path.name}: weights.{name} sums to {sum(group.values())}, not 1"
            )


def load_buy_config(path: Path = BUY_CONFIG_PATH) -> BuyConfig:
    raw = path.read_bytes()
    data = json.loads(raw.decode("utf-8"))
    for key in ("version", "weights", "windows", "parameters"):
        if key not in data:
            raise QuantConfigError(f"{path.name}: missing {key!r}")
    _check_weights(data["weights"], path)
    windows = data["windows"]
    if windows["train_gap"] != windows["long"]:
        raise QuantConfigError(f"{path.name}: windows.train_gap must equal windows.long")
    return BuyConfig(
        version=data["version"],
        weights=data["weights"],
        windows=windows,
        parameters=data["parameters"],
        sha256=hashlib.sha256(raw).hexdigest(),
    )
