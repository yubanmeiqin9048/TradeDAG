from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch
from uuid import uuid4

import pytest
from starlette.testclient import TestClient
from tradedag_sdk import (
    BEIJING,
    HistoricalIntraday,
    HistoricalOpeningAuction,
    HistoricalTrades,
    HistoricalTradeTick,
    Security,
)
from tradedag_sdk.data import CorporateAction
from tradedag_sdk.sources import SourceObservation

from tests.support.backtest_helpers import build_minute_bars
from tests.unit.test_backtest_fine_matching import D1, D2, D3, STOCK_SH, FineMatchingBench
from tests.unit.test_backtest_reports_and_metrics import _edge, _node, _wait_report_terminal

SH = Security("SH", "600519")
SZ = Security("SZ", "000001")
PRICE = Decimal(10)


def _at(minute: int, second: int = 0) -> datetime:
    return datetime.combine(D1, time(9, minute, second), BEIJING)


def _ticks(
    bench: FineMatchingBench, sec: Security, times: list[datetime], precision: Literal["minute", "second"] = "second"
) -> None:
    market = bench.market_cap
    ticks = tuple(HistoricalTradeTick(i, at, PRICE, 400, "buy", "continuous") for i, at in enumerate(times))
    market.trades_by_key[sec, D1] = HistoricalTrades(
        sec, D1, market._stamp(D1), PRICE, ticks, timestamp_precision=precision
    )


def _create(http: TestClient, route: str, **body: Any) -> dict[str, Any]:
    response = http.post(route, headers={"Idempotency-Key": uuid4().hex}, json=body)
    assert response.is_success, response.text
    return response.json()


def _save(http: TestClient, name: str, graph: dict[str, Any]) -> str:
    workflow = _create(http, "workflows", name=name)
    wid = workflow["workflow_id"]
    _create(http, f"workflows/{wid}/revisions", expected_revision_id=workflow["revision_id"], graph=graph)
    return wid


def _report(
    http: TestClient, *workflows: str, mode: str = "standard", start: date = D1, end: date = D1
) -> dict[str, Any]:
    created = _create(
        http,
        "backtests",
        workflows=[{"workflow_id": wid} for wid in workflows],
        matching={"matching_mode": mode},
        start_date=start.isoformat(),
        end_date=end.isoformat(),
    )
    path = "backtests/" + created["report_id"]
    report = _wait_report_terminal(http, created["report_id"])
    assert report["summary"]["status"] == "completed", report["summary"]
    for resource in ("fills", "dividends", "runs"):
        report[resource] = http.get(f"{path}/{resource}").json()["items"]
    return report


def _replay(
    http: TestClient, wid: str, graph: dict[str, Any], *, mode: str = "standard", end: date = D1
) -> dict[str, Any]:
    return _create(
        http,
        f"workflows/{wid}/replay",
        source_kind="draft",
        graph=graph,
        start_date=D1.isoformat(),
        end_date=end.isoformat(),
        matching={"matching_mode": mode},
    )


def _notifications(http: TestClient, replay: dict[str, Any]) -> list[dict[str, Any]]:
    path = f"workflows/{replay['workflow_id']}/replay/{replay['session_id']}/runs"
    return [
        http.get(f"{path}/{r['run_id']}").json()["run"]
        for day in replay["days"]
        for r in day["rounds"]
        if r["entry_id"] == "notify"
    ]


def _daily(name: str, at: str) -> dict[str, Any]:
    return _node(name, {"kind": "trigger", "name": name, "schedule": {"mode": "daily", "times": [at]}})


def _buy(node: str, unit: str, shares: int) -> dict[str, Any]:
    return _node(
        node,
        {
            "kind": "trade",
            "action": "buy",
            "unit_scope": "fixed",
            "unit_ids": [unit],
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": shares, "unit": "shares"}},
            "rule": {
                "priority": 0,
                "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.2, "unit": "yuan"}},
            },
        },
    )


def _purchase(http: TestClient, shares: int, at: str = "09:30:00") -> tuple[str, dict[str, Any]]:
    unit = _create(http, "units", name="回测资金", environment="live", max_holdings=5)["unit_id"]
    graph = {
        "nodes": [
            _daily("submit", at),
            _node("stock", {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]}),
            _buy("buy", unit, shares),
        ],
        "edges": [
            _edge("open", "submit", "start", "stock", "start", "start"),
            _edge("purchase", "stock", "out", "buy", "in"),
        ],
    }
    return unit, graph


def _fill_entry(kind: str, windows: list[dict[str, str]]) -> dict[str, Any]:
    return _node(
        "notify",
        {
            "kind": "trigger",
            "name": "成交事件",
            "schedule": {
                "mode": "order_event",
                "event_kind": kind,
                "scope": "current_workflow",
                "node_ids": ["buy"],
                "windows": windows,
            },
        },
    )


@pytest.mark.parametrize(("window_end", "expected_codes"), [("09:32:00", [SH.code]), ("09:33:00", [SH.code, SZ.code])])
def test_fine_observer_cannot_change_fills_event_window_or_equity(
    tmp_path: Path, window_end: str, expected_codes: list[str]
) -> None:
    bench = FineMatchingBench(tmp_path)
    _ticks(bench, SH, [_at(31), _at(31)], "minute")
    _ticks(bench, SZ, [_at(32), _at(32)], "minute")
    with bench.open() as http:
        unit, graph = _purchase(http, 100)
        graph["nodes"].extend(
            [
                _fill_entry("first_fill", [{"start": "09:31:00", "end": window_end}]),
                _node("target", {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]}),
                _buy("follow", unit, 100),
            ]
        )
        graph["edges"].extend(
            [
                _edge("event", "notify", "start", "target", "start", "start"),
                _edge("follow", "target", "out", "follow", "in"),
            ]
        )
        trading = _save(http, "首次成交跟单", graph)
        lookup = {
            "nodes": [_daily("query", "09:31:45"), _node("lookup", {"kind": "open_orders", "unit_ids": [unit]})],
            "edges": [_edge("look", "query", "start", "lookup", "start", "start")],
        }
        observer = _save(http, "只读观察", lookup)
        alone = _report(http, trading, mode="fine")
        observed = _report(http, trading, observer, mode="fine")
        for report in (alone, observed):
            assert report["assumptions"]["fine_degraded_order_count"] == 0
            assert sorted(f["position"]["security"]["code"] for f in report["fills"]) == sorted(expected_codes)
            events = [r["virtual_time"] for r in report["runs"] if r["entry_id"] == "notify"]
            assert events == ([_at(32).isoformat()] if len(expected_codes) == 2 else [])
        assert observed["summary"]["ending_equity"] == alone["summary"]["ending_equity"]
        graph["nodes"].extend(lookup["nodes"])
        graph["edges"].extend(lookup["edges"])
        replay = _replay(http, trading, graph, mode="fine")
        assert replay["ending_equity"] == alone["summary"]["ending_equity"]
        assert [f["position"]["security"]["code"] for f in replay["fills"]] == expected_codes


def test_intraday_cutoff_processes_only_visible_ticks(tmp_path: Path) -> None:
    bench = FineMatchingBench(tmp_path, now=_at(31, 45))
    _ticks(bench, SH, [_at(31, 1), _at(31, 45), _at(31, 46)])
    with bench.open() as http:
        unit, graph = _purchase(http, 300)
        notify = _fill_entry("each_fill", [])
        notify["config"]["run_seconds"] = 5
        graph["nodes"].extend([notify, _node("lookup", {"kind": "open_orders", "unit_ids": [unit]})])
        graph["edges"].append(_edge("look", "notify", "start", "lookup", "start", "start"))
        wid = _save(http, "盘中截止", graph)
        report = _report(http, wid, mode="fine")
        replay = _replay(http, wid, graph, mode="fine")
        for result in (report, replay):
            assert sorted(f["filled_at"] for f in result["fills"]) == [_at(31, 1).isoformat(), _at(31, 45).isoformat()]
        for runs in (report["runs"], replay["days"][0]["rounds"]):
            assert [r["virtual_time"] for r in runs if r["entry_id"] == "notify"] == [_at(31, 45).isoformat()] * 2
        assert replay["orders"][0]["remaining_shares"] == 100


def test_cancel_only_dispatches_earlier_fills_of_the_cancelled_order(tmp_path: Path) -> None:
    bench = FineMatchingBench(tmp_path)
    _ticks(bench, SH, [_at(31, 10), _at(31, 20)])
    _ticks(bench, SZ, [_at(31, 15), _at(31, 50)])
    with bench.open() as http:
        unit, graph = _purchase(http, 200)
        graph["nodes"][1]["config"]["securities"].append({"market": SZ.market, "code": SZ.code})
        graph["nodes"].extend(
            [
                _daily("stop", "09:31:45"),
                _node("lookup", {"kind": "open_orders", "unit_ids": [unit]}),
                _node(
                    "cancel",
                    {
                        "kind": "cancel",
                        "unit_scope": "fixed",
                        "unit_ids": [unit],
                        "scope": "current_workflow",
                        "side": "buy",
                    },
                ),
                _fill_entry("each_fill", []),
                _node("after", {"kind": "open_orders", "unit_ids": [unit]}),
            ]
        )
        graph["edges"].extend(
            [
                _edge("check", "stop", "start", "lookup", "start", "start"),
                _edge("withdraw", "lookup", "out", "cancel", "in"),
                _edge("observe", "notify", "start", "after", "start", "start"),
            ]
        )
        wid = _save(http, "只撤剩余原单", graph)
        replay = _replay(http, wid, graph, mode="fine")
        (cancel,) = replay["cancels"]
        assert cancel["security"]["code"] == SZ.code and cancel["cancelled_shares"] == 100
        assert [f["filled_at"] for f in replay["fills"]] == [_at(31, second).isoformat() for second in (10, 15, 20)]
        runs = _notifications(http, replay)
        assert [(r["event_time"], r["started_at"]) for r in runs] == [
            (_at(31, 15).isoformat(), _at(31, 45).isoformat()),
            (_at(31, 10).isoformat(), _at(32).isoformat()),
            (_at(31, 20).isoformat(), _at(32).isoformat()),
        ]


@pytest.mark.parametrize("end", ["09:34:00", "09:35:00"])
def test_busy_event_entry_preserves_facts_and_rechecks_window(tmp_path: Path, end: str) -> None:
    bench = FineMatchingBench(tmp_path)
    _ticks(bench, SH, [_at(30, 40), _at(31, 40)])

    def read(
        strategy_id: str, trading_date: date, as_of: datetime, deadline: datetime, **kwargs: Any
    ) -> SourceObservation:
        if as_of < _at(34):
            return SourceObservation(
                "pending", members=(), received_at=as_of, next_check_at=_at(34), cutoff=_at(35), replace=False
            )
        return SourceObservation("complete", members=(STOCK_SH,), received_at=as_of, available_at=_at(34), replace=True)

    with patch.object(bench.sources_cap, "read", side_effect=read), bench.open() as http:
        _, graph = _purchase(http, 200)
        graph["nodes"].extend(
            [
                _fill_entry("each_fill", [{"start": "09:30:00", "end": end}]),
                _node("pick", {"kind": "source", "plugin_id": "mem_sources", "strategy_id": "morning_pick"}),
            ]
        )
        graph["edges"].append(_edge("wait", "notify", "start", "pick", "start", "start"))
        wid = _create(http, "workflows", name="等待选股来源")["workflow_id"]
        result = _replay(http, wid, graph, mode="fine")
        runs = _notifications(http, result)
        expected = [(_at(30, 40), _at(31), _at(34))]
        if end == "09:35:00":
            expected.append((_at(31, 40), _at(34), _at(34)))
        assert [(r["event_time"], r["started_at"], r["ended_at"]) for r in runs] == [
            tuple(t.isoformat() for t in times) for times in expected
        ]


@pytest.mark.parametrize("volume", [100, 1000])
def test_empty_auction_never_borrows_first_minute_volume(tmp_path: Path, volume: int) -> None:
    bench = FineMatchingBench(tmp_path)
    market = bench.market_cap
    bars = build_minute_bars(
        D1, default_price=PRICE, overrides={time(9, 31): (PRICE, PRICE, PRICE, PRICE, Decimal(volume))}
    )
    market.intraday_by_key[SH, D1] = HistoricalIntraday(SH, D1, market._stamp(D1), "ohlc", PRICE, None, bars)
    market.opening_auctions_by_key[SH, D1] = HistoricalOpeningAuction(SH, D1, market._stamp(D1), None, None, None, None)
    with bench.open() as http:
        _, graph = _purchase(http, 200, "09:18:00")
        wid = _save(http, "缺失竞价证据", graph)
        for result in (_report(http, wid), _replay(http, wid, graph)):
            (fill,) = result["fills"]
            assert datetime.fromisoformat(fill["filled_at"]) == _at(32 if volume == 100 else 31)
            assert Decimal(fill["price"]) == Decimal("10.01") and fill["shares"] == 200


def test_dividends_agree_with_cold_partial_and_refreshed_cache(tmp_path: Path) -> None:
    def run(prewarm: bool) -> list[tuple[Decimal, Decimal]]:
        bench = FineMatchingBench(tmp_path / str(prewarm), now=datetime.combine(D1, time(17, 30), BEIJING))
        with bench.open() as http:
            _, graph = _purchase(http, 1000)
            wid = _save(http, "跨除息日", graph)
            if prewarm:
                _report(http, wid)
            bench.market_cap.actions_by_sec[SH] = (CorporateAction(ex_date=D2, cash_dividend_per_10=Decimal(2)),)
            bench.clock.at = datetime.combine(D3, time(17, 30), BEIJING)
            results = []
            for _ in range(2 if prewarm else 1):
                if results:
                    assert not _report(http, wid, start=D2, end=D2)["dividends"]
                report = _report(http, wid, end=D2)
                assert [d["base_shares"] for d in report["dividends"]] == [1000]
                dividends = sum((Decimal(d["cash_payout"]) for d in report["dividends"]), Decimal(0))
                results.append((dividends, Decimal(report["summary"]["ending_equity"])))
            replay = _replay(http, wid, graph, end=D2)
            (unit,) = replay["units"]
            assert Decimal(unit["ending_cash"]) + Decimal(unit["ending_market_value"]) == results[0][1]
            assert Decimal(unit["total_cash_dividend"]) == results[0][0]
            return results

    (cold,) = run(False)
    assert cold == (Decimal(200), Decimal("100169.80"))
    assert run(True) == [cold, cold]
