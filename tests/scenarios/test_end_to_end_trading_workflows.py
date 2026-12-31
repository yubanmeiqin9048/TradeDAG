from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

import pytest
from tradedag_sdk import BEIJING, BookLevel, Problem, Quote, Security, Stamp
from tradedag_sdk.sources import SourceObservation
from tradedag_sdk.terminal import SendEvidence

from tests.scenarios.test_mixed_workflows import _sim_unit
from tests.support.scenes import OfflineMarketCapability, Scene
from tests.support.terminal_fake import fill_fact, order_fact, position_fact


def _node(node_id: str, config: dict[str, Any], *, name: str = "", x: int = 0, y: int = 0) -> dict[str, Any]:
    return {"node_id": node_id, "name": name, "x": x, "y": y, "enabled": True, "config": config}


def _edge(edge_id: str, src: str, src_port: str, dst: str, dst_port: str, kind: str = "data") -> dict[str, Any]:
    return {
        "edge_id": edge_id,
        "source_node_id": src,
        "source_port_id": src_port,
        "target_node_id": dst,
        "target_port_id": dst_port,
        "kind": kind,
    }


def _wait_for(scene: Scene, predicate: Callable[[], bool], *, timeout: float = 10.0) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        scene.wake_scheduler()
        sleep(0.02)
    assert predicate(), "等待异步业务结果超时"


def _make_quote(
    clock: Any,
    security: Security,
    *,
    last: Decimal,
    prev_close: Decimal = Decimal("10.00"),
    amount: Decimal = Decimal(1000000),
    bids: tuple[BookLevel, ...] = (),
    asks: tuple[BookLevel, ...] = (),
) -> Quote:
    now = clock.now()
    stamp = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), "offline_market")
    change_rate = last / prev_close - Decimal(1)
    return Quote(
        security=security,
        stamp=stamp,
        last=last,
        open=prev_close,
        previous_close=prev_close,
        change_rate=change_rate,
        bids=bids or (BookLevel(1, last, Decimal(50000)),),
        asks=asks or (BookLevel(1, last, Decimal(50000)),),
        book_stamp=stamp,
        high=max(last, prev_close),
        low=min(last, prev_close),
        volume_shares=Decimal(100000),
        amount=amount,
        problems=(),
    )


def test_e2e_five_step_shortest_selection_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(tmp_path / "five_step")
    scene.clock.at = datetime(2026, 11, 20, 9, 29, 55, tzinfo=BEIJING)

    securities = tuple(Security("SZ", f"0000{i:02d}", f"样本股{i:02d}") for i in range(1, 13))
    quote_map: dict[str, tuple[Decimal, Decimal]] = {
        f"0000{i:02d}": (
            Decimal("10.80") if i == 12 else Decimal("10.20"),
            Decimal(i * 1_000_000),
        )
        for i in range(1, 13)
    }

    def custom_quotes(
        self: OfflineMarketCapability,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: Any = None,
    ) -> dict[Security, Quote | Problem]:
        del deadline, fields, stop
        return {
            security: _make_quote(
                self.clock,
                security,
                last=quote_map.get(security.code, (Decimal("10.00"), Decimal(500000)))[0],
                prev_close=Decimal("10.00"),
                amount=quote_map.get(security.code, (Decimal("10.00"), Decimal(500000)))[1],
            )
            for security in securities
        }

    def read_source(strategy_id: str, trading_date: date, deadline: datetime, observed: Any = ()) -> SourceObservation:
        del strategy_id, trading_date, deadline, observed
        now = scene.clock.now()
        return SourceObservation("complete", securities, received_at=now, available_at=now)

    monkeypatch.setattr(OfflineMarketCapability, "quotes", custom_quotes)
    monkeypatch.setattr(scene, "source", read_source)

    with scene.open() as s:
        sim_uid = _sim_unit(s, "五步等额单元", "200000", max_holdings=15)["unit_id"]
        wf = s.call("POST", "workflows", {"name": "五步最短选股"})
        wid, rev0 = wf["workflow_id"], wf["revision_id"]

        graph = {
            "nodes": [
                _node(
                    "n1_trigger",
                    {"kind": "trigger", "name": "每日09:30", "schedule": {"mode": "daily", "times": ["09:30:00"]}},
                    name="每日09:30",
                ),
                _node(
                    "n2_source",
                    {"kind": "source", "plugin_id": "niulai", "strategy_id": "morning_star"},
                    name="选股来源",
                ),
                _node(
                    "n3_filter",
                    {
                        "kind": "route",
                        "rules": [
                            {
                                "port_id": "lt_5pct",
                                "name": "涨幅小于5%",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "market", "field": "change_rate"},
                                            "comparison": {
                                                "operator": "lt",
                                                "threshold": {"kind": "constant", "value": 0.05},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                    name="涨幅筛选",
                ),
                _node(
                    "n4_sort",
                    {
                        "kind": "sort",
                        "method": "lexicographic",
                        "terms": [
                            {
                                "value": {"kind": "field", "namespace": "market", "field": "amount"},
                                "direction": "descending",
                            }
                        ],
                        "top_n": 10,
                    },
                    name="成交额前十",
                ),
                _node(
                    "n5_buy",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [sim_uid],
                        "sizing": {"mode": "equal_budget", "value": {"kind": "constant", "value": 0.5}},
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "counterparty", "rank": 1},
                            "confirmation": "manual",
                            "shortage_policy": "best_effort",
                        },
                    },
                    name="等额买入",
                ),
            ],
            "edges": [
                _edge("e1", "n1_trigger", "start", "n2_source", "start", "start"),
                _edge("e2", "n2_source", "out", "n3_filter", "in"),
                _edge("e3", "n3_filter", "lt_5pct", "n4_sort", "in"),
                _edge("e4", "n4_sort", "out", "n5_buy", "in"),
            ],
        }
        assert len(graph["nodes"]) == 5
        s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev0, "graph": graph})
        s.call("POST", f"workflows/{wid}/entries/n1_trigger/resume")
        s.call(
            "PUT",
            f"workflows/{wid}/entries/n1_trigger/authorization",
            {"environment": "simulated", "authorized": True},
        )

        s.advance(datetime(2026, 11, 20, 9, 30, 0, tzinfo=BEIJING))
        _wait_for(
            s,
            lambda: bool(
                (runs := s.call("GET", f"workflows/{wid}/runs")["items"]) and runs[0]["status"] == "succeeded"
            ),
        )
        run = s.call("GET", f"workflows/{wid}/runs")["items"][0]
        run_id = run["run_id"]

        sorted_members = s.call("GET", f"runs/{run_id}/nodes/n4_sort/ports/out/members")["items"]
        assert [m["subject"]["code"] for m in sorted_members] == [f"0000{i:02d}" for i in range(11, 1, -1)]
        assert [m["rank"] for m in sorted_members] == list(range(1, 11))

        batch = s.call("GET", f"batches?run_id={run_id}")["items"][0]
        plans = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        assert len(plans) == 10
        assert all(p["side"] == "buy" and p["action"] == "buy" and p["status"] == "pending" for p in plans)
        assert len({p["shares"] for p in plans}) == 1

        top_trace = s.call("GET", f"runs/{run_id}/trace?query=样本股11")
        assert top_trace["detail_state"] == "available"
        assert top_trace["matches"][0]["security"]["code"] == "000011"
        assert any(h["rank"] == 1 for h in top_trace["matches"][0]["hops"] if h["node_id"] == "n4_sort")
        assert len(top_trace["matches"][0]["units"][0]["plans"]) == 1

        excluded_trace = s.call("GET", f"runs/{run_id}/trace?query=000012")
        assert excluded_trace["detail_state"] == "available"
        assert excluded_trace["matches"][0]["units"] == []
        assert any(h["port_id"] == "other" for h in excluded_trace["matches"][0]["hops"] if h["node_id"] == "n3_filter")


def test_e2e_morning_watchlist_and_intraday_tiered_buy_only_rebalance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "morning_intraday")
    scene.clock.at = datetime(2026, 11, 20, 9, 31, 0, tzinfo=BEIJING)

    prices: dict[str, Decimal] = {"000001": Decimal("10.00"), "000002": Decimal("10.00")}
    amounts: dict[str, Decimal] = {"000001": Decimal(9000000), "000002": Decimal(5000000)}

    def custom_quotes(
        self: OfflineMarketCapability,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: Any = None,
    ) -> dict[Security, Quote | Problem]:
        del deadline, fields, stop
        return {
            security: _make_quote(
                self.clock,
                security,
                last=prices[security.code],
                prev_close=Decimal("10.00"),
                amount=amounts[security.code],
                bids=(BookLevel(1, prices[security.code], Decimal(50000)),),
                asks=(BookLevel(1, prices[security.code], Decimal(50000)),),
            )
            for security in securities
        }

    def read_source(strategy_id: str, trading_date: date, deadline: datetime, observed: Any = ()) -> SourceObservation:
        del strategy_id, trading_date, deadline, observed
        now = scene.clock.now()
        return SourceObservation(
            "complete",
            (
                Security("SZ", "000001", "平安银行"),
                Security("SZ", "000002", "万科A"),
            ),
            received_at=now,
            available_at=now,
        )

    monkeypatch.setattr(OfflineMarketCapability, "quotes", custom_quotes)
    monkeypatch.setattr(scene, "source", read_source)

    with scene.open() as s:
        live_uid = s.setup_unit("实盘分档单元", 50000)
        wl = s.call("POST", "watchlists", {"name": "早盘观察池", "lifetime": "trading_day"})
        wl_id = wl["watchlist_id"]

        wf = s.call("POST", "workflows", {"name": "早盘入池与盘中分档补仓"})
        wid, rev0 = wf["workflow_id"], wf["revision_id"]

        graph = {
            "nodes": [
                _node(
                    "e_morning",
                    {"kind": "trigger", "name": "早盘选股", "schedule": {"mode": "manual"}},
                    name="早盘选股",
                ),
                _node(
                    "src_morning",
                    {"kind": "source", "plugin_id": "niulai", "strategy_id": "morning_star"},
                    name="早盘来源",
                ),
                _node(
                    "calc_morning",
                    {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "早盘得分",
                                "value": {"kind": "expression", "text": "DYNAINFO(10) / 100000"},
                                "unit": "number",
                            }
                        ],
                    },
                    name="早盘评分",
                ),
                _node(
                    "sort_morning",
                    {
                        "kind": "sort",
                        "method": "lexicographic",
                        "terms": [
                            {
                                "value": {"kind": "field", "namespace": "computed", "field": "早盘得分"},
                                "direction": "descending",
                            }
                        ],
                    },
                    name="早盘排序",
                ),
                _node(
                    "write_wl",
                    {"kind": "watchlist_write", "watchlist_id": wl_id, "operation": "replace"},
                    name="覆盖观察池",
                ),
                _node(
                    "e_intraday",
                    {"kind": "trigger", "name": "盘中跟踪", "schedule": {"mode": "manual"}},
                    name="盘中跟踪",
                ),
                _node("read_wl", {"kind": "watchlist", "watchlist_id": wl_id}, name="读取观察池"),
                _node(
                    "calc_dev",
                    {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "较入池偏离",
                                "value": {
                                    "kind": "expression",
                                    "text": "DYNAINFO(7) / 入池价格 - 1",
                                },
                                "unit": "percent",
                            }
                        ],
                    },
                    name="偏离计算",
                ),
                _node(
                    "route_tier",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "rules": [
                            {
                                "port_id": "deep_tier",
                                "name": "深跌档(400股)",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "computed", "field": "较入池偏离"},
                                            "comparison": {
                                                "operator": "le",
                                                "threshold": {"kind": "constant", "value": -0.05},
                                            },
                                        }
                                    ],
                                },
                            },
                            {
                                "port_id": "shallow_tier",
                                "name": "浅跌档(200股)",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "computed", "field": "较入池偏离"},
                                            "comparison": {
                                                "operator": "le",
                                                "threshold": {"kind": "constant", "value": -0.02},
                                            },
                                        }
                                    ],
                                },
                            },
                        ],
                    },
                    name="从深到浅分档",
                ),
                _node(
                    "rebal_400",
                    {
                        "kind": "trade",
                        "action": "rebalance",
                        "unit_scope": "fixed",
                        "unit_ids": [live_uid],
                        "sizing": {
                            "mode": "target_shares",
                            "value": {"kind": "constant", "value": 400},
                            "direction": "buy_only",
                        },
                        "rule": {
                            "priority": 10,
                            "pricing": {"mode": "counterparty", "rank": 1},
                            "confirmation": "manual",
                            "shortage_policy": "best_effort",
                        },
                    },
                    name="深档买至400股",
                ),
                _node(
                    "rebal_200",
                    {
                        "kind": "trade",
                        "action": "rebalance",
                        "unit_scope": "fixed",
                        "unit_ids": [live_uid],
                        "sizing": {
                            "mode": "target_shares",
                            "value": {"kind": "constant", "value": 200},
                            "direction": "buy_only",
                        },
                        "rule": {
                            "priority": 10,
                            "pricing": {"mode": "counterparty", "rank": 1},
                            "confirmation": "manual",
                            "shortage_policy": "best_effort",
                        },
                    },
                    name="浅档买至200股",
                ),
            ],
            "edges": [
                _edge("m1", "e_morning", "start", "src_morning", "start", "start"),
                _edge("m2", "src_morning", "out", "calc_morning", "in"),
                _edge("m3", "calc_morning", "out", "sort_morning", "in"),
                _edge("m4", "sort_morning", "out", "write_wl", "in"),
                _edge("i1", "e_intraday", "start", "read_wl", "start", "start"),
                _edge("i2", "read_wl", "out", "calc_dev", "in"),
                _edge("i3", "calc_dev", "out", "route_tier", "in"),
                _edge("i4", "route_tier", "deep_tier", "rebal_400", "in"),
                _edge("i5", "route_tier", "shallow_tier", "rebal_200", "in"),
            ],
        }
        rev = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev0, "graph": graph})[
            "revision_id"
        ]
        s.call("POST", f"workflows/{wid}/entries/e_morning/resume")
        s.call("POST", f"workflows/{wid}/entries/e_intraday/resume")
        s.call(
            "PUT",
            f"workflows/{wid}/entries/e_intraday/authorization",
            {"environment": "live", "authorized": True},
        )

        s.run(wid, rev, entry="e_morning", advance_clock=False)
        wl_detail = s.call("GET", f"watchlists/{wl_id}")
        members_by_code = {m["security"]["code"]: m for m in wl_detail["members"]}
        assert members_by_code["000001"]["entry_rank"] == 1
        assert members_by_code["000002"]["entry_rank"] == 2
        assert Decimal(members_by_code["000001"]["entry_price"]) == Decimal("10.00")

        scene.clock.at = datetime(2026, 11, 20, 10, 5, 0, tzinfo=BEIJING)
        prices["000001"] = Decimal("9.70")
        prices["000002"] = Decimal("9.40")

        run_i1 = s.run(wid, rev, entry="e_intraday", advance_clock=False)
        batch1 = s.call("GET", f"batches?run_id={run_i1}")["items"][0]
        plans1 = {
            p["position"]["security"]["code"]: p for p in s.call("GET", f"plans?batch_id={batch1['batch_id']}")["items"]
        }
        assert plans1["000001"]["shares"] == 200
        assert plans1["000001"]["target_shares"] == 200
        assert plans1["000002"]["shares"] == 400
        assert plans1["000002"]["target_shares"] == 400

        p1_000001 = plans1["000001"]
        order1 = s.call("POST", f"plans/{p1_000001['plan_id']}/confirm")
        oid1 = order1["order_id"]
        ext1 = order1["external_order_id"]

        scene.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "买入",
                ext1,
                "20261120",
                quantity=200,
                filled=100,
                price="9.70",
                status="已撤",
                cancelled=100,
                amount="970",
            ),
        )
        scene.window.fills = (
            fill_fact(
                "000001",
                "SZ",
                "买入",
                ext1,
                "20261120",
                filled_day="20261120",
                identity="F1001",
                quantity=100,
                amount="970",
            ),
        )
        scene.window.holdings = (position_fact("000001", "SZ", "100", "0"),)
        scene.window.available_cash = Decimal(49025)
        s.call("POST", f"orders/{oid1}/query")
        reconciled = s.call("GET", f"orders/{oid1}")
        assert reconciled["termination"] == "remainder_cancelled"
        assert reconciled["filled_shares"] == 100

        scene.clock.at = datetime(2026, 11, 20, 10, 6, 0, tzinfo=BEIJING)
        run_i2 = s.run(wid, rev, entry="e_intraday", advance_clock=False)
        trace_i2 = s.call("GET", f"runs/{run_i2}/trace?query=000001")
        assert trace_i2["detail_state"] == "available"
        match = trace_i2["matches"][0]
        wl_hops = [h for h in match["hops"] if h["node_id"] == "read_wl"]
        assert wl_hops and wl_hops[0]["watchlist_snapshot"] is not None
        assert wl_hops[0]["watchlist_snapshot"]["entry_rank"] == 1
        assert Decimal(wl_hops[0]["watchlist_snapshot"]["entry_price"]) == Decimal("10.00")

        route_hops = [h for h in match["hops"] if h["node_id"] == "route_tier"]
        assert route_hops and route_hops[0]["matched_port_id"] == "shallow_tier"

        unit_plans = match["units"][0]["plans"]
        assert len(unit_plans) == 1
        assert unit_plans[0]["action"] == "rebalance"
        assert unit_plans[0]["current_shares"] == 100
        assert unit_plans[0]["target_shares"] == 200
        assert unit_plans[0]["delta_shares"] == 100
        assert unit_plans[0]["shares"] == 100


def test_e2e_day_trading_t0_cancel_and_order_event_rebalance_and_serial_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "t0_grid")
    scene.clock.at = datetime(2026, 11, 20, 10, 0, 0, tzinfo=BEIJING)
    scene.window.holdings = (position_fact("000001", "SZ", "1000", "1000"),)

    def custom_quotes(
        self: OfflineMarketCapability,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: Any = None,
    ) -> dict[Security, Quote | Problem]:
        del deadline, fields, stop
        return {
            security: _make_quote(self.clock, security, last=Decimal("10.00"), prev_close=Decimal("10.00"))
            for security in securities
        }

    monkeypatch.setattr(OfflineMarketCapability, "quotes", custom_quotes)

    with scene.open() as s:
        live_uid = s.setup_unit(
            "实盘做T单元",
            50000,
            [
                {
                    "security": {"market": "SZ", "code": "000001"},
                    "shares": 1000,
                    "amount": 10000,
                    "fee": 0,
                    "bought": "2026-11-18",
                }
            ],
        )

        wf = s.call("POST", "workflows", {"name": "做T与串行网格"})
        wid, rev0 = wf["workflow_id"], wf["revision_id"]

        graph = {
            "nodes": [
                _node(
                    "e_sell", {"kind": "trigger", "name": "高抛入口", "schedule": {"mode": "manual"}}, name="高抛入口"
                ),
                _node(
                    "sec_sell",
                    {"kind": "securities", "securities": [{"market": "SZ", "code": "000001", "name": "平安银行"}]},
                    name="指定股票",
                ),
                _node(
                    "do_sell",
                    {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "fixed",
                        "unit_ids": [live_uid],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 300}},
                        "rule": {
                            "priority": 10,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                            "confirmation": "manual",
                            "shortage_policy": "best_effort",
                        },
                    },
                    name="卖出300股",
                ),
                _node(
                    "e_cancel", {"kind": "trigger", "name": "撤余入口", "schedule": {"mode": "manual"}}, name="撤余入口"
                ),
                _node(
                    "oo_src",
                    {"kind": "open_orders", "unit_ids": [live_uid], "side": "sell", "scope": "current_workflow"},
                    name="在途卖单",
                ),
                _node(
                    "do_cancel",
                    {
                        "kind": "cancel",
                        "unit_scope": "fixed",
                        "unit_ids": [live_uid],
                        "side": "sell",
                        "scope": "current_workflow",
                    },
                    name="撤销卖单余量",
                ),
                _node(
                    "e_buyback",
                    {
                        "kind": "trigger",
                        "name": "终结接回",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "cancelled_remainder",
                            "scope": "current_workflow",
                            "side": "sell",
                        },
                    },
                    name="终结接回",
                ),
                _node(
                    "rebal_day_start",
                    {
                        "kind": "trade",
                        "action": "rebalance",
                        "unit_scope": "fixed",
                        "unit_ids": [live_uid],
                        "sizing": {
                            "mode": "target_shares",
                            "value": {
                                "kind": "field",
                                "namespace": "position",
                                "field": "day_start_shares",
                                "unit_scope": "fixed",
                                "unit_id": live_uid,
                            },
                            "direction": "buy_only",
                        },
                        "rule": {
                            "priority": 10,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                            "confirmation": "manual",
                            "shortage_policy": "best_effort",
                        },
                    },
                    name="调回日初持仓",
                ),
                _node(
                    "e_sell_all",
                    {"kind": "trigger", "name": "测试可卖上限", "schedule": {"mode": "manual"}},
                    name="测试可卖上限",
                ),
                _node(
                    "sec_sell_all",
                    {"kind": "securities", "securities": [{"market": "SZ", "code": "000001", "name": "平安银行"}]},
                    name="指定股票2",
                ),
                _node(
                    "do_sell_all",
                    {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "fixed",
                        "unit_ids": [live_uid],
                        "sizing": {"mode": "all"},
                        "rule": {
                            "priority": 10,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                            "confirmation": "manual",
                            "shortage_policy": "best_effort",
                        },
                    },
                    name="全卖受T+1约束",
                ),
            ],
            "edges": [
                _edge("s1", "e_sell", "start", "sec_sell", "start", "start"),
                _edge("s2", "sec_sell", "out", "do_sell", "in"),
                _edge("c1", "e_cancel", "start", "oo_src", "start", "start"),
                _edge("c2", "oo_src", "out", "do_cancel", "in"),
                _edge("b1", "e_buyback", "out", "rebal_day_start", "in"),
                _edge("sa1", "e_sell_all", "start", "sec_sell_all", "start", "start"),
                _edge("sa2", "sec_sell_all", "out", "do_sell_all", "in"),
            ],
        }
        rev = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev0, "graph": graph})[
            "revision_id"
        ]
        for entry_id in ("e_sell", "e_cancel", "e_buyback", "e_sell_all"):
            s.call("POST", f"workflows/{wid}/entries/{entry_id}/resume")
            s.call(
                "PUT",
                f"workflows/{wid}/entries/{entry_id}/authorization",
                {"environment": "live", "authorized": True},
            )

        run_sell = s.run(wid, rev, entry="e_sell", advance_clock=False)
        batch_sell = s.call("GET", f"batches?run_id={run_sell}")["items"][0]
        sell_plan = s.call("GET", f"plans?batch_id={batch_sell['batch_id']}")["items"][0]
        assert sell_plan["shares"] == 300
        sell_order = s.call("POST", f"plans/{sell_plan['plan_id']}/confirm")
        sell_oid = sell_order["order_id"]
        sell_ext = sell_order["external_order_id"]

        scene.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "卖出",
                sell_ext,
                "20261120",
                quantity=300,
                filled=100,
                price="10.00",
                status="已报",
                cancelled=0,
                amount="1000",
            ),
        )
        scene.window.fills = (
            fill_fact(
                "000001",
                "SZ",
                "卖出",
                sell_ext,
                "20261120",
                filled_day="20261120",
                identity="FT01",
                quantity=100,
                amount="1000",
            ),
        )
        scene.window.holdings = (position_fact("000001", "SZ", "900", "900"),)
        s.call("POST", f"orders/{sell_oid}/query")
        assert s.call("GET", f"orders/{sell_oid}")["filled_shares"] == 100
        assert s.call("GET", f"orders/{sell_oid}")["termination"] == "open"

        run_blocked1 = s.run(wid, rev, entry="e_sell", advance_clock=False)
        trace_blocked1 = s.call("GET", f"runs/{run_blocked1}/trace?query=000001")
        assert trace_blocked1["matches"][0]["units"][0]["plans"] == []
        assert trace_blocked1["matches"][0]["units"][0]["skips"][0]["blocking_order_id"] == sell_oid

        run_cancel = s.run(wid, rev, entry="e_cancel", advance_clock=False)
        cancel_trace = s.call("GET", f"runs/{run_cancel}/trace?query=000001")
        cancel_hops = [h for h in cancel_trace["matches"][0]["hops"] if h["node_id"] == "do_cancel"]
        assert cancel_hops and cancel_hops[0]["cancel_actions"][0]["order_id"] == sell_oid
        assert cancel_hops[0]["cancel_actions"][0]["outcome"] in ("requested", "confirmed")

        run_blocked2 = s.run(wid, rev, entry="e_sell", advance_clock=False)
        trace_blocked2 = s.call("GET", f"runs/{run_blocked2}/trace?query=000001")
        assert trace_blocked2["matches"][0]["units"][0]["plans"] == []
        assert trace_blocked2["matches"][0]["units"][0]["skips"][0]["blocking_order_id"] == sell_oid

        scene.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "卖出",
                sell_ext,
                "20261120",
                quantity=300,
                filled=100,
                price="10.00",
                status="已撤",
                cancelled=200,
                amount="1000",
            ),
        )
        s.call("POST", f"orders/{sell_oid}/query")

        _wait_for(
            s,
            lambda: any(
                r["entry_id"] == "e_buyback" and r["status"] == "succeeded"
                for r in s.call("GET", f"workflows/{wid}/runs")["items"]
            ),
        )
        buyback_run = next(r for r in s.call("GET", f"workflows/{wid}/runs")["items"] if r["entry_id"] == "e_buyback")

        bb_trace = s.call("GET", f"runs/{buyback_run['run_id']}/trace?query=000001")
        assert bb_trace["detail_state"] == "available"
        bb_match = bb_trace["matches"][0]
        assert any(
            h["order_event"] is not None and h["order_event"]["cumulative_filled_shares"] == 100
            for h in bb_match["hops"]
        )
        bb_plan = bb_match["units"][0]["plans"][0]
        assert bb_plan["side"] == "buy"
        assert bb_plan["action"] == "rebalance"
        assert bb_plan["current_shares"] == 900
        assert bb_plan["target_shares"] == 1000
        assert bb_plan["delta_shares"] == 100
        assert bb_plan["shares"] == 100

        bb_order = s.call("POST", f"plans/{bb_plan['plan_id']}/confirm")
        bb_oid = bb_order["order_id"]
        bb_ext = bb_order["external_order_id"]
        scene.window.orders = (
            scene.window.orders[0],
            order_fact(
                "000001",
                "SZ",
                "买入",
                bb_ext,
                "20261120",
                quantity=100,
                filled=100,
                price="10.00",
                status="已成",
                cancelled=0,
                amount="1000",
            ),
        )
        scene.window.fills = (
            scene.window.fills[0],
            fill_fact(
                "000001",
                "SZ",
                "买入",
                bb_ext,
                "20261120",
                filled_day="20261120",
                identity="FT02",
                quantity=100,
                amount="1000",
            ),
        )
        scene.window.holdings = (position_fact("000001", "SZ", "1000", "900"),)
        s.call("POST", f"orders/{bb_oid}/query")

        run_sell_all = s.run(wid, rev, entry="e_sell_all", advance_clock=False)
        sa_trace = s.call("GET", f"runs/{run_sell_all}/trace?query=000001")
        sa_plan = sa_trace["matches"][0]["units"][0]["plans"][0]
        assert sa_plan["side"] == "sell"
        assert sa_plan["shares"] == 900


def test_e2e_grid_resting_limit_order_and_unknown_outcome_serial_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "grid_unknown")
    scene.clock.at = datetime(2026, 11, 20, 10, 0, 0, tzinfo=BEIJING)

    def custom_quotes(
        self: OfflineMarketCapability,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: Any = None,
    ) -> dict[Security, Quote | Problem]:
        del deadline, fields, stop
        return {
            security: _make_quote(self.clock, security, last=Decimal("10.00"), prev_close=Decimal("10.00"))
            for security in securities
        }

    monkeypatch.setattr(OfflineMarketCapability, "quotes", custom_quotes)

    with scene.open() as s:
        live_uid = s.setup_unit("实盘网格单元", 50000)
        wf = s.call("POST", "workflows", {"name": "串行条件网格"})
        wid, rev0 = wf["workflow_id"], wf["revision_id"]

        graph = {
            "nodes": [
                _node(
                    "e_grid", {"kind": "trigger", "name": "网格检查", "schedule": {"mode": "manual"}}, name="网格检查"
                ),
                _node(
                    "sec",
                    {"kind": "securities", "securities": [{"market": "SZ", "code": "000001", "name": "平安银行"}]},
                    name="目标股",
                ),
                _node(
                    "grid_buy",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [live_uid],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100}},
                        "rule": {
                            "priority": 10,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 9.8, "unit": "yuan"}},
                            "confirmation": "manual",
                            "shortage_policy": "best_effort",
                        },
                    },
                    name="挂限价买单",
                ),
            ],
            "edges": [
                _edge("g1", "e_grid", "start", "sec", "start", "start"),
                _edge("g2", "sec", "out", "grid_buy", "in"),
            ],
        }
        rev = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev0, "graph": graph})[
            "revision_id"
        ]
        s.call("POST", f"workflows/{wid}/entries/e_grid/resume")
        s.call("PUT", f"workflows/{wid}/entries/e_grid/authorization", {"environment": "live", "authorized": True})

        orig_send = scene.window.send

        def send_unknown(request: Any, gate: Any) -> SendEvidence:
            del request
            gate.dispatch(lambda: scene.window.commands.append("dispatched_unknown"))
            return SendEvidence("unknown", None, "发送回显超时")

        monkeypatch.setattr(scene.window, "send", send_unknown)

        run1 = s.run(wid, rev, entry="e_grid", advance_clock=False)
        plan1 = s.call("GET", f"runs/{run1}/trace?query=000001")["matches"][0]["units"][0]["plans"][0]
        confirm_resp = s.http.post(
            f"plans/{plan1['plan_id']}/confirm",
            headers={"Idempotency-Key": uuid4().hex},
        )
        assert confirm_resp.status_code in (200, 503)
        orders = s.call("GET", "orders")["items"]
        assert len(orders) == 1
        unknown_oid = orders[0]["order_id"]
        assert orders[0]["send_state"] == "possibly_sent"
        assert orders[0]["termination"] == "unknown"

        run2 = s.run(wid, rev, entry="e_grid", advance_clock=False)
        trace2 = s.call("GET", f"runs/{run2}/trace?query=000001")
        assert trace2["matches"][0]["units"][0]["plans"] == []
        assert trace2["matches"][0]["units"][0]["skips"][0]["blocking_order_id"] == unknown_oid

        s.call(
            "POST",
            f"orders/{unknown_oid}/evidence",
            {
                "evidence_id": uuid4().hex,
                "order_id": unknown_oid,
                "external_order_id": "9901",
                "observed_at": scene.clock.now().isoformat(),
                "trading_date": "2026-11-20",
                "source_reference": "broker_manual_check",
                "fact": "filled",
                "cumulative_shares": 100,
                "cumulative_amount": "980",
                "cancelled_shares": 0,
                "fills": [
                    {
                        "fill_id": "FG01",
                        "order_id": unknown_oid,
                        "external_order_id": "9901",
                        "trading_date": "2026-11-20",
                        "shares": 100,
                        "amount": "980",
                    }
                ],
            },
        )
        assert s.call("GET", f"orders/{unknown_oid}")["termination"] == "filled"

        monkeypatch.setattr(scene.window, "send", orig_send)
        run3 = s.run(wid, rev, entry="e_grid", advance_clock=False)
        trace3 = s.call("GET", f"runs/{run3}/trace?query=000001")
        assert len(trace3["matches"][0]["units"][0]["plans"]) == 1
        assert trace3["matches"][0]["units"][0]["plans"][0]["shares"] == 100
