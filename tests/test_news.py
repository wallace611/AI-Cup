"""dplan.news: which batches a trade date takes, renumbering, checks, files written."""

import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from dplan.news import LINKS_FILENAME, NewsError, cutoff_dates, fetch_news, merge_batches
from dplan.review import news_by_stock

API = "https://news.test"


def source(sid: str) -> dict[str, Any]:
    return {
        "source_id": sid, "authority": "media", "name": "台積電法說會",
        "url": f"https://news.example.com/{sid}",
        "published_at": "2026-09-24T20:17:03+08:00",
        "content_as_of": "2026-09-24T20:17:03+08:00",
        "fetched_at": "2026-09-24T20:48:40+08:00",
    }  # fmt: skip


def observation(oid: str, sid: str) -> dict[str, Any]:
    return {
        "obs_id": oid,
        "source_ref": [sid],
        "topic": "revenue",
        "statement": "台積電 9 月營收年增 30%。",
        "values": {"revenue_yoy_pct": 30.0},
    }


def batch(batch_id: str, n: int, tickers: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """An /observations answer with n sources, one fact each, ids local to the batch."""
    return {
        "batch_id": batch_id,
        "dplan_fragment": {
            "sources": [source(f"S{i}") for i in range(1, n + 1)],
            "observations": [observation(f"O{i}", f"S{i}") for i in range(1, n + 1)],
        },
        "observation_links": [
            {
                "obs_id": f"O{i}",
                "direct_targets": [{"ticker": t} for t in (tickers or {}).get(f"O{i}", [])],
                "evidence": "台積電公布9月營收，較去年同期成長30%，創同期新高",
            }
            for i in range(1, n + 1)
        ],
    }


def manifest(batch_id: str, cutoff: str, *, ready: bool = True) -> dict[str, Any]:
    return {
        "batch_id": batch_id,
        "status": "ready",
        "observation_ready": ready,
        "window_end": f"{cutoff}T22:00:00+08:00",
        "completed_at": f"{cutoff}T22:30:00+08:00",
    }


def api(listings: dict[str, list[dict]], batches: dict[str, dict]) -> httpx.Client:
    """A fake news API: /batches?date=D and /batches/<id>/observations."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/batches":
            return httpx.Response(200, json={"items": listings.get(request.url.params["date"], [])})
        batch_id = request.url.path.split("/")[2]
        return httpx.Response(200, json=batches[batch_id])

    return httpx.Client(transport=httpx.MockTransport(handle))


def test_cutoff_dates_run_from_the_previous_trading_day_to_t_minus_1() -> None:
    assert cutoff_dates(date(2026, 9, 30)) == [date(2026, 9, 29)]
    # Monday 10/05: Friday's, Saturday's and Sunday's news
    assert cutoff_dates(date(2026, 10, 5)) == [date(2026, 10, 2), date(2026, 10, 3),
                                               date(2026, 10, 4)]  # fmt: skip


def test_batches_are_renumbered_into_one_id_space() -> None:
    sources, observations, links, id_map, dropped = merge_batches(
        [batch("A", 2, {"O2": ["2330"]}), batch("B", 2, {"O1": ["2330", "2454"]})]
    )
    assert [s["source_id"] for s in sources] == ["S1", "S2", "S3", "S4"]
    assert [(o.obs_id, o.source_ref) for o in observations] == [
        ("O1", ["S1"]), ("O2", ["S2"]), ("O3", ["S3"]), ("O4", ["S4"]),
    ]  # fmt: skip
    assert links == {"O2": ["2330"], "O3": ["2330", "2454"]}
    assert id_map["O3"] == "B:O1" and id_map["S4"] == "B:S2"
    assert dropped == []
    assert news_by_stock(links) == {"2330": ["O2", "O3"], "2454": ["O3"]}


def test_an_invalid_source_is_dropped_with_its_facts() -> None:
    bad = batch("A", 2)
    bad["dplan_fragment"]["sources"][0]["authority"] = "blog"  # not in the schema's enum
    sources, observations, _, _, dropped = merge_batches([bad])
    assert [(s["source_id"], s["url"]) for s in sources] == [("S1", "https://news.example.com/S2")]
    assert [o.source_ref for o in observations] == [["S1"]]  # their S2, renumbered
    assert len(dropped) == 2 and "not a valid source" in dropped[0] and "A:O1" in dropped[1]


def test_an_invalid_observation_is_dropped() -> None:
    bad = batch("A", 2)
    bad["dplan_fragment"]["observations"][1]["values"] = {"revenue_yoy_pct": "30%"}  # not a number
    _, observations, _, _, dropped = merge_batches([bad])
    assert [o.obs_id for o in observations] == ["O1"]
    assert dropped == [dropped[0]] and "A:O2: not a valid observation" in dropped[0]


def test_fetch_news_writes_the_run_files(tmp_path: Path) -> None:
    client = api(
        {"2026-10-02": [manifest("old", "2026-10-02"), manifest("new", "2026-10-02") |
                        {"completed_at": "2026-10-02T23:00:00+08:00"}],
         "2026-10-04": [manifest("sun", "2026-10-04", ready=False)]},
        {"new": batch("new", 1, {"O1": ["2330"]}), "old": batch("old", 3)},
    )  # fmt: skip
    result = fetch_news(date(2026, 10, 5), tmp_path, api_url=API, client=client)
    assert [b["batch_id"] for b in result.batches] == ["new"]  # the newest ready batch of 10/02
    assert result.missing_dates == [date(2026, 10, 3)]
    assert result.news_only == [date(2026, 10, 4)]
    assert (result.sources, result.observations) == (1, 1)
    assert json.loads((tmp_path / LINKS_FILENAME).read_text("utf-8")) == {"O1": ["2330"]}
    assert len(json.loads((tmp_path / "sources.json").read_text("utf-8"))) == 1
    assert (tmp_path / "observations.json").is_file()
    assert (tmp_path / "news" / "new.json").is_file() and (tmp_path / "news" / "batches.json")


def test_without_news_the_existing_files_stay(tmp_path: Path) -> None:
    (tmp_path / "observations.json").write_text("hand-written", encoding="utf-8")
    result = fetch_news(date(2026, 9, 30), tmp_path, api_url=API, client=api({}, {}))
    assert result.missing_dates == [date(2026, 9, 29)] and result.observations == 0
    assert (tmp_path / "observations.json").read_text("utf-8") == "hand-written"


def test_an_api_that_keeps_failing_raises_news_error(tmp_path: Path) -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(NewsError, match="failed after 3 attempts"):
        fetch_news(date(2026, 9, 30), tmp_path, api_url=API, client=client)


def test_a_fact_whose_numbers_are_not_in_its_evidence_is_dropped() -> None:
    bad = batch("A", 3)
    bad["dplan_fragment"]["observations"][1]["values"] = {"revenue_yoy_pct": 35.0}
    del bad["observation_links"][2]  # no evidence at all
    _, observations, _, _, dropped = merge_batches([bad])
    assert [o.statement for o in observations] == ["台積電 9 月營收年增 30%。"]
    assert dropped == [
        "A:O2: values not in its evidence: ['revenue_yoy_pct']",
        "A:O3: values not in its evidence: ['revenue_yoy_pct']",
    ]
