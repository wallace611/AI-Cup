"""News facts from the teammates' news and Observation API -> runs/<T>/ [code].

The API publishes one batch a day: news of [D-1 22:00, D 22:00) (Asia/Taipei, "cutoff date" D),
with facts extracted by its own model as a D-Plan fragment (sources, observations) plus links
from each fact to the stocks its evidence names. For trade date T this module takes the batches
with cutoff dates from the previous trading day to T-1: every day gets the news published since
the previous decision, none twice. News after T-1 22:00 (the US close, for example) is in batch
T, published on T's evening: too late for T's plan.

    fetch_news(T, out_dir) ->
        runs/<T>/news/<batch_id>.json   each batch as downloaded (manifest + observations)
        runs/<T>/sources.json           the official-format sources, renumbered S1.. (<= S899)
        runs/<T>/observations.json      the facts, renumbered O1.. (<= O499), dplan's format
        runs/<T>/news_links.json        {obs_id: [tickers its evidence names directly]}
        runs/<T>/news/batches.json      what was used, the id map, what was dropped and why

Ids are batch-local in the API, so they are renumbered across batches; the id map keeps the
way back. Each source is checked against the official schema and each fact against dplan's
Observation model, and every number in a fact's values must be written in the article excerpt
its link quotes as evidence; anything that fails is dropped (with the facts citing a dropped
source) and listed. Without any batch the existing files are left as they are (for example
news written by hand for a dry run). Only reads (HTTP GET); the API never crawls or calls a
model on request.
"""

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import jsonschema
from pydantic import BaseModel, ConfigDict, ValidationError

from dplan.llm import LLMCall
from dplan.market_data import previous_trading_day
from dplan.models import Observation
from dplan.paths import REPO_ROOT

NEWS_DIR = "news"
LINKS_FILENAME = "news_links.json"
MAX_OBS_ID, MAX_SOURCE_ID = 499, 899  # O500+ and S900+ belong to the quant facts
ATTEMPTS = 3
NUMBER = re.compile(r"\d+(?:\.\d+)?")
SCHEMA_PATH = REPO_ROOT / "docs" / "rules" / "D-Plan.schema_v4.3.json"


class NewsError(Exception):
    """The news API cannot be read, or answers in an unexpected shape."""


class ObservationStage(BaseModel):
    """runs/<date>/observations.json: news facts, and our LLM calls that extracted them."""

    model_config = ConfigDict(extra="forbid")

    observations: list[Observation]
    llm_calls: list[LLMCall] = []


class NewsResult(BaseModel):
    """runs/<T>/news/batches.json"""

    model_config = ConfigDict(extra="forbid")

    trade_date: date
    cutoff_dates: list[date]
    batches: list[dict[str, Any]]  # batch_id, window_end, completed_at, observation counts
    missing_dates: list[date]  # no published batch for that cutoff date (yet)
    news_only: list[date]  # a batch without observations
    sources: int
    observations: int
    id_map: dict[str, str]  # our id -> "<batch_id>:<their id>"
    dropped: list[str]  # what was left out, and why
    # use_latest only: the window end of /batches/latest, and the cutoff dates it was used for
    latest_window_end: str | None = None
    from_latest: list[date] = []


def cutoff_dates(trade_date: date) -> list[date]:
    """The cutoff dates whose news is new for trade_date: previous trading day .. T-1."""
    first, last = previous_trading_day(trade_date), trade_date - timedelta(days=1)
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


# --- Reading the API -----------------------------------------------------------------------------


def _get(client: httpx.Client, url: str, params: dict[str, str] | None = None) -> Any:
    last: Exception | None = None
    for _ in range(ATTEMPTS):
        try:
            response = client.get(url, params=params, timeout=(10, 120))
            if response.status_code in (429, 500, 502, 503, 504):
                last = NewsError(f"{url}: HTTP {response.status_code}")
                continue
            response.raise_for_status()
            return response.json()
        except (httpx.TransportError, ValueError) as e:
            last = e
        except httpx.HTTPStatusError as e:
            raise NewsError(f"{url}: HTTP {e.response.status_code} {e.response.text[:200]}") from e
    raise NewsError(f"{url}: failed after {ATTEMPTS} attempts: {last}")


def _window_end(cutoff: date) -> str:
    return f"{cutoff.isoformat()}T22:00:00+08:00"


def _batch_for(client: httpx.Client, base: str, cutoff: date) -> dict[str, Any] | None:
    """The newest published batch in the date index whose window ends at cutoff 22:00, or None."""
    listing = _get(client, f"{base}/batches", {"date": cutoff.isoformat()})
    items = [m for m in listing.get("items") or [] if m.get("window_end") == _window_end(cutoff)]
    items = [m for m in items if m.get("status") == "ready"]
    return max(items, key=lambda m: m.get("completed_at") or "") if items else None


# --- Checking and merging ------------------------------------------------------------------------


def _source_schema() -> dict[str, Any]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return {"$defs": schema.get("$defs", {}), **schema["properties"]["sources"]["items"]}


def _unseen_values(values: dict[str, float], evidence: Any) -> list[str]:
    """The keys of `values` whose number is not written in the article excerpt `evidence`
    (signs and thousands separators ignored): the facts' numbers must come from the source."""
    text = evidence.replace(",", "") if isinstance(evidence, str) else ""
    seen = {float(n) for n in NUMBER.findall(text)}
    return [key for key, value in values.items() if abs(value) not in seen]


def merge_batches(
    batches: list[dict[str, Any]],
) -> tuple[
    list[dict[str, Any]], list[Observation], dict[str, list[str]], dict[str, str], list[str]
]:
    """Sources, observations, links and the id map from downloaded /observations answers.

    Returns (sources, observations, links {obs_id: [tickers]}, id_map, dropped).
    """
    schema = _source_schema()
    checker = jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())
    sources: list[dict[str, Any]] = []
    observations: list[Observation] = []
    links: dict[str, list[str]] = {}
    id_map: dict[str, str] = {}
    dropped: list[str] = []
    for batch in batches:
        batch_id = batch["batch_id"]
        fragment = batch.get("dplan_fragment") or {}
        local_sources: dict[str, str] = {}
        for raw in fragment.get("sources") or []:
            theirs = raw.get("source_id")
            if len(sources) >= MAX_SOURCE_ID:
                dropped.append(f"{batch_id}:{theirs}: more than {MAX_SOURCE_ID} sources")
                continue
            ours = f"S{len(sources) + 1}"
            source = {**raw, "source_id": ours}
            errors = [e.message for e in checker.iter_errors(source)]
            if errors:
                dropped.append(f"{batch_id}:{theirs}: not a valid source ({errors[0]})")
                continue
            local_sources[theirs] = ours
            id_map[ours] = f"{batch_id}:{theirs}"
            sources.append(source)
        batch_links = {link.get("obs_id"): link for link in batch.get("observation_links") or []}
        for raw in fragment.get("observations") or []:
            theirs = raw.get("obs_id")
            link = batch_links.get(theirs) or {}
            refs = [local_sources.get(r) for r in raw.get("source_ref") or []]
            if not refs or None in refs:
                dropped.append(f"{batch_id}:{theirs}: cites a source that was dropped or missing")
                continue
            if len(observations) >= MAX_OBS_ID:
                dropped.append(f"{batch_id}:{theirs}: more than {MAX_OBS_ID} observations")
                continue
            ours = f"O{len(observations) + 1}"
            try:
                obs = Observation.model_validate({**raw, "obs_id": ours, "source_ref": refs})
            except ValidationError as e:
                first = e.errors()[0]
                dropped.append(f"{batch_id}:{theirs}: not a valid observation ({first['msg']})")
                continue
            if unseen := _unseen_values(obs.values, link.get("evidence")):
                dropped.append(f"{batch_id}:{theirs}: values not in its evidence: {unseen}")
                continue
            observations.append(obs)
            id_map[ours] = f"{batch_id}:{theirs}"
            if tickers := sorted({t["ticker"] for t in link.get("direct_targets") or []
                                  if t.get("ticker")}):  # fmt: skip
                links[ours] = tickers
    return sources, observations, links, id_map, dropped


# --- The stage -----------------------------------------------------------------------------------


def fetch_news(
    trade_date: date,
    out_dir: Path,
    *,
    api_url: str,
    client: httpx.Client | None = None,
    use_latest: bool = False,
) -> NewsResult:
    """Download the news batches for trade_date and write runs/<T>/ (see the module docstring).

    The API's date index may lack the daily batches (only /batches/latest reaches them).
    use_latest also takes /batches/latest for a cutoff date the index does not list, when the
    latest batch's window ends at that cutoff: never a batch outside trade_date's cutoff dates.
    Raises NewsError when the API cannot be read; a missing batch is reported, not an error.
    """
    http = client or httpx.Client(follow_redirects=True)
    base = api_url.rstrip("/")
    cutoffs = cutoff_dates(trade_date)
    latest = _get(http, f"{base}/batches/latest") if use_latest else None
    downloaded, manifests, missing, news_only, from_latest = [], [], [], [], []
    for cutoff in cutoffs:
        manifest = _batch_for(http, base, cutoff)
        if (
            manifest is None
            and latest
            and latest.get("window_end") == _window_end(cutoff)
            and latest.get("status") == "ready"
        ):
            manifest = latest
            from_latest.append(cutoff)
        if manifest is None:
            missing.append(cutoff)
            continue
        if not manifest.get("observation_ready"):
            news_only.append(cutoff)
            continue
        batch = _get(http, f"{base}/batches/{manifest['batch_id']}/observations")
        if batch.get("batch_id") != manifest["batch_id"]:
            raise NewsError(f"asked for {manifest['batch_id']}, got {batch.get('batch_id')}")
        folder = out_dir / NEWS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{manifest['batch_id']}.json").write_text(
            json.dumps({"manifest": manifest, **batch}, ensure_ascii=False, indent=2), "utf-8"
        )
        downloaded.append(batch)
        manifests.append(manifest)

    sources, observations, links, id_map, dropped = merge_batches(downloaded)
    result = NewsResult(
        trade_date=trade_date,
        cutoff_dates=cutoffs,
        batches=[
            {
                k: m.get(k)
                for k in (
                    "batch_id",
                    "window_start",
                    "window_end",
                    "completed_at",
                    "article_count",
                    "observation_count",
                    "model",
                )
            }
            for m in manifests
        ],  # fmt: skip
        missing_dates=missing,
        news_only=news_only,
        sources=len(sources),
        observations=len(observations),
        id_map=id_map,
        dropped=dropped,
        latest_window_end=latest.get("window_end") if latest else None,
        from_latest=from_latest,
    )
    if observations:
        (out_dir / "sources.json").write_text(
            json.dumps(sources, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out_dir / "observations.json").write_text(
            ObservationStage(observations=observations).model_dump_json(indent=2), "utf-8"
        )
        (out_dir / LINKS_FILENAME).write_text(
            json.dumps(links, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    (out_dir / NEWS_DIR).mkdir(parents=True, exist_ok=True)
    (out_dir / NEWS_DIR / "batches.json").write_text(result.model_dump_json(indent=2), "utf-8")
    return result
