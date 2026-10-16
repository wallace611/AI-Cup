"""Pydantic models mirroring docs/rules/D-Plan.schema_v4.3.json.

These models enforce only what the JSON Schema enforces (structure, types, patterns, lengths).
Semantic rules such as reference integrity, ID numbering or posture consistency belong to the
Validator, so that a structurally valid but semantically broken plan can still be loaded and
reported on.

Timestamps and dates are kept as strings so that a load/dump round trip is byte-for-byte
faithful; use `parse_timestamp` when a datetime is needed.

`sources` (L0) is produced by a separate system and is carried through untouched as plain
dicts. Its structure is checked only by the Validator's JSON Schema stage.
"""

import json
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictFloat,
    StrictInt,
    model_serializer,
)

# --- Shared field types ------------------------------------------------------------------------

SCHEMA_VERSION = "4.3"  # what we write; the schema accepts any 4.x

TIMESTAMP_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?\+08:00$"
DATE_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"


def parse_timestamp(value: str) -> datetime:
    """Parse a schema timestamp (always +08:00) into an aware datetime."""
    return datetime.fromisoformat(value)


def _check_timestamp(value: str) -> str:
    parse_timestamp(value)  # rejects impossible values such as month 13
    return value


def _check_date(value: str) -> str:
    date.fromisoformat(value)
    return value


def _check_unique(values: list[str]) -> list[str]:
    if len(set(values)) != len(values):
        raise ValueError("items must be unique")
    return values


Timestamp = Annotated[str, Field(pattern=TIMESTAMP_PATTERN), AfterValidator(_check_timestamp)]
DateStr = Annotated[str, Field(pattern=DATE_PATTERN), AfterValidator(_check_date)]
Ticker = Annotated[str, Field(pattern=r"^[0-9]{4}$")]

SourceId = Annotated[str, Field(pattern=r"^S[0-9]{1,3}$")]
ObsId = Annotated[str, Field(pattern=r"^O[0-9]{1,3}$")]
InfId = Annotated[str, Field(pattern=r"^I[0-9]{1,3}$")]
DecisionId = Annotated[str, Field(pattern=r"^D[0-9]{1,3}$")]

# JSON "number": int or float, but never bool or NaN/inf. Ints stay ints on dump.
Number = StrictInt | Annotated[StrictFloat, Field(allow_inf_nan=False)]
Confidence = Annotated[float, Field(ge=0, le=1)]
CashPct = Annotated[float, Field(ge=0, le=0.25)]
CounterEvidence = Annotated[str | None, Field(max_length=500)]

Regime = Literal["risk_on", "neutral", "risk_off"]
Stance = Literal["aggressive", "neutral", "defensive"]
ExposureIntent = Literal["increase", "hold", "reduce"]
Action = Literal["BUY", "ADD", "TRIM", "SELL_ALL"]
Side = Literal["BUY", "SELL"]
ModelProvider = Literal[
    "anthropic",
    "openai",
    "google",
    "xai",
    "deepseek",
    "alibaba",
    "meta",
    "mistral",
    "cohere",
    "amazon",
    "microsoft",
    "nvidia",
    "taide",
    "other",
]


class SchemaModel(BaseModel):
    """Base for all D-Plan models.

    Rejects unknown fields, and on dump drops optional fields that are None while keeping
    required nullable fields (e.g. `counter_evidence: null`), as the schema requires.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @model_serializer(mode="wrap")
    def _drop_unset_optionals(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        for name, field in type(self).model_fields.items():
            key = field.alias or name
            if not field.is_required() and key in data and data[key] is None:
                del data[key]
        return data


# --- L1 to L4 (L0 sources are opaque, see module docstring) -----------------------------------


class Observation(SchemaModel):
    obs_id: ObsId
    source_ref: Annotated[list[SourceId], Field(min_length=1, max_length=10)]
    statement: Annotated[str, Field(min_length=5, max_length=500)]
    values: Annotated[dict[str, Number], Field(min_length=1)]
    topic: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")] | None = None


class Posture(SchemaModel):
    net_exposure_intent: ExposureIntent
    target_cash_pct_range: tuple[CashPct, CashPct]


class MarketView(SchemaModel):
    basis_refs: Annotated[list[ObsId], Field(min_length=1, max_length=10)]
    logic: Annotated[str, Field(min_length=20, max_length=1000)]
    regime: Regime
    stance: Stance
    posture: Posture
    counter_evidence: CounterEvidence
    confidence: Confidence | None = None


class Inference(SchemaModel):
    inf_id: InfId
    premise_refs: Annotated[list[ObsId], Field(min_length=1, max_length=10)]
    logic: Annotated[str, Field(min_length=20, max_length=1000)]
    counter_evidence: CounterEvidence
    conclusion: Annotated[str, Field(max_length=300)] | None = None
    confidence: Confidence | None = None


class Decision(SchemaModel):
    decision_id: DecisionId
    ticker: Ticker
    action: Action
    target_weight: Annotated[float, Field(ge=0, le=0.25)]
    inference_refs: Annotated[list[InfId], Field(min_length=1, max_length=8)]
    risk_check: Annotated[str, Field(max_length=300)] | None = None
    funding_for: (
        Annotated[
            list[DecisionId], Field(min_length=1, max_length=5), AfterValidator(_check_unique)
        ]
        | None
    ) = None


class NoTradeDecision(SchemaModel):
    ticker: Ticker
    reason_refs: Annotated[list[InfId], Field(min_length=1, max_length=5)]
    reason: Annotated[str, Field(max_length=300)] | None = None


class Order(SchemaModel):
    ticker: Ticker
    side: Side
    shares: Annotated[StrictInt, Field(ge=1000, multiple_of=1000)]
    decision_ref: DecisionId
    derivation_detail: Annotated[str, Field(max_length=300)] | None = None


class AgentMetadata(SchemaModel):
    model_provider: ModelProvider
    model_version: Annotated[str, Field(min_length=3, max_length=60)]
    run_started_at: Timestamp
    run_completed_at: Timestamp
    code_version: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:/\-]{1,64}$")]
    input_tokens: Annotated[StrictInt, Field(ge=0)] | None = None
    output_tokens: Annotated[StrictInt, Field(ge=0)] | None = None
    tool_use_count: Annotated[StrictInt, Field(ge=0)] | None = None


class DPlan(SchemaModel):
    schema_version: Annotated[str, Field(pattern=r"^4\.\d+$")]
    doc_type: Literal["D-Plan"]
    team_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")]
    trade_date: DateStr
    sources: Annotated[list[dict[str, Any]], Field(min_length=1, max_length=50)]
    observations: Annotated[list[Observation], Field(min_length=1, max_length=100)]
    market_view: MarketView
    inferences: Annotated[list[Inference], Field(min_length=1, max_length=60)]
    decisions: Annotated[list[Decision], Field(max_length=60)]
    no_trade_decisions: Annotated[list[NoTradeDecision], Field(max_length=30)]
    orders: Annotated[list[Order], Field(max_length=60)]
    agent_metadata: AgentMetadata
    # Informal note field used by the organizer's example files; never set it in our own plans.
    note: str | None = Field(default=None, alias="_NOTE")

    @property
    def source_ids(self) -> list[str | None]:
        """`source_id` of each opaque source entry (None if the entry lacks one)."""
        return [source.get("source_id") for source in self.sources]

    @property
    def filename(self) -> str:
        """Official file name: D-Plan_<team_id>_<trade_date>.json."""
        return f"D-Plan_{self.team_id}_{self.trade_date}.json"


# --- File I/O ----------------------------------------------------------------------------------


def dump_dplan(plan: DPlan) -> dict[str, Any]:
    """Serialize a plan to a JSON-ready dict using the schema's field names."""
    return plan.model_dump(mode="json", by_alias=True)


def load_dplan(path: Path) -> DPlan:
    with path.open(encoding="utf-8") as f:
        return DPlan.model_validate(json.load(f))


def write_dplan(plan: DPlan, path: Path) -> None:
    with path.open("w", encoding="utf-8") as f:
        json.dump(dump_dplan(plan), f, ensure_ascii=False, indent=2)
        f.write("\n")
