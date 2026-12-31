from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from tradedag_sdk import BookLevel, Problem, Quote, Security, SecurityFacts
from tradedag_sdk.market import StopSignal

from tests.support.scenes import Clock, OfflineMarketCapability, Scene
from tests.support.terminal_fake import position_fact


class _SizingMarket(OfflineMarketCapability):
    def __init__(
        self, clock: Clock, *, suspended: set[str] | None = None, prices: dict[str, Decimal] | None = None
    ) -> None:
        super().__init__(clock)
        self.suspended = suspended or set()
        self.prices = prices or {}

    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        raw = super().quotes(securities, deadline, fields=fields, stop=stop)
        want_book = "book" in fields
        out: dict[Security, Quote | Problem] = {}
        for security, entry in raw.items():
            if not isinstance(entry, Quote):
                out[security] = entry
                continue
            px = self.prices.get(security.code, Decimal(10))
            levels = tuple(BookLevel(i, px, Decimal(10_000)) for i in range(1, 6)) if want_book else ()
            out[security] = replace(
                entry,
                last=px,
                open=px,
                previous_close=px,
                change_rate=Decimal(0),
                asks=levels,
                bids=levels,
                amount=px * Decimal(100_000),
            )
        return out

    def facts(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        raw = super().facts(securities, deadline, fields=fields, stop=stop)
        out: dict[Security, SecurityFacts | Problem] = {}
        for security, entry in raw.items():
            if not isinstance(entry, SecurityFacts):
                out[security] = entry
                continue
            px = self.prices.get(security.code, Decimal(10))
            out[security] = replace(
                entry,
                suspended=True if "suspended" in fields and security.code in self.suspended else entry.suspended,
                upper_limit=px * 2 if "upper_limit" in fields else entry.upper_limit,
                lower_limit=Decimal("0.01") if "lower_limit" in fields else entry.lower_limit,
            )
        return out


class _HttpScene(Scene):
    def __init__(
        self, root: Path, *, suspended: set[str] | None = None, prices: dict[str, Decimal] | None = None
    ) -> None:
        self._suspended = suspended or set()
        self._prices = prices or {}
        super().__init__(root)

    def _create_market_capability(self) -> OfflineMarketCapability:
        return _SizingMarket(self.clock, suspended=self._suspended, prices=self._prices)


def _zero_fee_sim_unit(s: Scene, name: str, cash: str, *, max_holdings: int = 10) -> str:
    uid = s.call(
        "POST",
        "units",
        {
            "environment": "simulated",
            "name": name,
            "max_holdings": max_holdings,
            "initial_cash": cash,
        },
    )["unit_id"]
    s.call(
        "PUT",
        f"units/{uid}/fee-rule",
        {
            "commission_rate": "0",
            "minimum_commission": "0",
            "transfer_fee_rate": "0",
            "stamp_tax_rate": "0",
            "etf_commission_rate": "0",
            "etf_minimum_commission": "0",
        },
    )
    return str(uid)


def test_http_source_filter_equal_batch_and_validation(tmp_path: Path) -> None:
    scene = _HttpScene(
        tmp_path / "ticket-274-eq-batch",
        prices={"000001": Decimal(10), "000002": Decimal(10), "000003": Decimal(25)},
    )
    scene.auction_codes = ["000001", "000002", "000003"]
    with scene.open() as s:
        sim = _zero_fee_sim_unit(s, "等额模拟", "100000")
        nodes = {
            "src": {"kind": "source", "plugin_id": "niulai", "strategy_id": "auction_long"},
            "flt": {
                "kind": "route",
                "match_mode": "exclusive",
                "rules": [
                    {
                        "port_id": "ok",
                        "name": "低价",
                        "condition": {
                            "kind": "group",
                            "combine": "all",
                            "items": [
                                {
                                    "kind": "compare",
                                    "left": {"kind": "field", "namespace": "market", "field": "last"},
                                    "comparison": {
                                        "operator": "le",
                                        "threshold": {"kind": "constant", "value": 15.0, "unit": "yuan"},
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
            "buy": {
                "kind": "trade",
                "action": "buy",
                "unit_scope": "fixed",
                "unit_ids": [sim],
                "sizing": {"mode": "equal_budget", "value": {"kind": "constant", "value": 0.8, "unit": "percent"}},
                "rule": {
                    "priority": 0,
                    "confirmation": "manual",
                    "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                },
            },
        }
        wid, rev = s.graph(nodes, [("src", "flt"), ("flt", "buy", "ok")], entries={"entry": ["src"]})
        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        by_code = {p["position"]["security"]["code"]: p for p in plans}
        assert set(by_code) == {"000001", "000002"}
        assert by_code["000001"]["shares"] == 4000
        assert by_code["000002"]["shares"] == 4000
        assert Decimal(by_code["000001"]["planned_budget"]) == Decimal("40000.00")

        bad_graph = {
            "nodes": [
                {
                    "node_id": "e1",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "s1",
                    "x": 100,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                },
                {
                    "node_id": "t1",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "fixed",
                        "unit_ids": [sim],
                        "sizing": {"mode": "all"},
                        "max_buy_count": 2,
                        "rule": {
                            "priority": 0,
                            "confirmation": "manual",
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e-start",
                    "source_node_id": "e1",
                    "source_port_id": "start",
                    "target_node_id": "s1",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e-data",
                    "source_node_id": "s1",
                    "source_port_id": "out",
                    "target_node_id": "t1",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        val_resp = s.http.post(f"workflows/{wid}/inspect", json=bad_graph)
        assert val_resp.status_code == 200
        val_body = val_resp.json()
        assert val_body["valid"] is False and any(i["field"] == "max_buy_count" for i in val_body["issues"])

        fields = s.call("POST", f"workflows/{wid}/fields", {"graph": bad_graph, "node_id": "t1"})["fields"]
        assert any(f["namespace"] == "position" and f["field"] == "shares" for f in fields)


def test_http_fixed_per_stock_budget_immutable_on_suspension_and_formula_sizing(tmp_path: Path) -> None:
    scene = _HttpScene(
        tmp_path / "ticket-274-fixed-budget",
        suspended={"000002"},
        prices={"000001": Decimal(10), "000002": Decimal(20), "000003": Decimal(30)},
    )
    with scene.open() as s:
        sim = _zero_fee_sim_unit(s, "固定预算模拟", "50000")
        formula = s.call(
            "PUT",
            "formulas/f-budget-tier",
            {
                "formula_id": "f-budget-tier",
                "name": "按价定额",
                "text": "BUDGET: IF(DYNAINFO(7) <= 10, 6000, IF(DYNAINFO(7) <= 20, 3000, 1000));",
                "parameters": [],
                "outputs": [{"name": "BUDGET", "kind": "number"}],
            },
        )["definition"]

        nodes = {
            "sec": {
                "kind": "securities",
                "securities": [
                    {"market": "SZ", "code": "000001"},
                    {"market": "SZ", "code": "000002"},
                    {"market": "SZ", "code": "000003"},
                ],
            },
            "comp": {
                "kind": "compute",
                "fields": [
                    {
                        "kind": "field",
                        "name": "budget",
                        "unit": "yuan",
                        "value": {
                            "kind": "formula",
                            "use": {
                                "formula_id": formula["formula_id"],
                                "outputs": ["BUDGET"],
                                "parameters": {},
                                "inputs": {
                                    "period": "day",
                                    "adjustment": "none",
                                    "include_in_progress": False,
                                    "window": 1,
                                },
                            },
                            "output": "BUDGET",
                        },
                    }
                ],
            },
            "buy": {
                "kind": "trade",
                "action": "buy",
                "unit_scope": "fixed",
                "unit_ids": [sim],
                "sizing": {
                    "mode": "fixed_amount",
                    "value": {"kind": "field", "namespace": "computed", "field": "budget"},
                },
                "rule": {"priority": 0, "confirmation": "manual", "pricing": {"mode": "counterparty", "rank": 1}},
            },
        }
        wid, rev = s.graph(nodes, [("sec", "comp"), ("comp", "buy")], entries={"entry": ["sec"]})
        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        skips = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
        intents_by_id = {i["intent_id"]: i for i in batch["intents"]}

        by_code = {p["position"]["security"]["code"]: p for p in plans}
        assert set(by_code) == {"000001"}
        assert by_code["000001"]["shares"] == 600
        assert Decimal(by_code["000001"]["planned_budget"]) == Decimal("6000.00")
        skip_by_code = {intents_by_id[sk["intent_id"]]["position"]["security"]["code"]: sk["reason"] for sk in skips}
        assert "停牌" in skip_by_code["000002"]
        assert "预算" in skip_by_code["000003"] or "不足" in skip_by_code["000003"]

        sim_direct = _zero_fee_sim_unit(s, "公式直连模拟", "50000")
        nodes_direct = {
            "sec": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
            "buy": {
                "kind": "trade",
                "action": "buy",
                "unit_scope": "fixed",
                "unit_ids": [sim_direct],
                "sizing": {
                    "mode": "fixed_amount",
                    "value": {
                        "kind": "formula",
                        "use": {
                            "formula_id": formula["formula_id"],
                            "outputs": ["BUDGET"],
                            "parameters": {},
                            "inputs": {
                                "period": "day",
                                "adjustment": "none",
                                "include_in_progress": False,
                                "window": 1,
                            },
                        },
                        "output": "BUDGET",
                    },
                },
                "rule": {"priority": 0, "confirmation": "manual", "pricing": {"mode": "counterparty", "rank": 1}},
            },
        }
        wid2, rev2 = s.graph(nodes_direct, [("sec", "buy")], entries={"entry": ["sec"]})
        rid2 = s.run(wid2, rev2)
        (batch2,) = s.call("GET", f"batches?run_id={rid2}")["items"]
        (plan2,) = s.call("GET", f"plans?batch_id={batch2['batch_id']}")["items"]
        assert plan2["shares"] == 600
        assert Decimal(plan2["planned_budget"]) == Decimal("6000.00")


def test_http_equal_weight_rebalance_scale_down_and_min_delta_and_shortage_skip(tmp_path: Path) -> None:
    scene = _HttpScene(
        tmp_path / "ticket-274-ew-reb",
        prices={"000001": Decimal(10), "000002": Decimal(10), "000009": Decimal(10)},
    )
    scene.window.holdings = (
        position_fact("000001", "SZ", "1000", "1000"),
        position_fact("000002", "SZ", "3000", "3000"),
        position_fact("000009", "SZ", "4000", "4000"),
    )
    with scene.open() as s:
        s.call(
            "PUT",
            "account/fee-rule",
            {
                "commission_rate": "0",
                "minimum_commission": "0",
                "transfer_fee_rate": "0",
                "stamp_tax_rate": "0",
                "etf_commission_rate": "0",
                "etf_minimum_commission": "0",
            },
        )
        unit_id = s.call("POST", "units", {"environment": "live", "name": "等权单元", "max_holdings": 5})["unit_id"]
        account = s.call("POST", "account/refresh")["snapshot"]
        aid = s.call(
            "POST",
            "allocations",
            {
                "unit_id": unit_id,
                "cash": 20000,
                "account_snapshot_id": account["account_snapshot_id"],
                "lots": [
                    {
                        "security": {"market": "SZ", "code": "000001"},
                        "shares": 1000,
                        "amount": 10000,
                        "fee": 0,
                        "bought": "2026-11-19",
                    },
                    {
                        "security": {"market": "SZ", "code": "000002"},
                        "shares": 3000,
                        "amount": 30000,
                        "fee": 0,
                        "bought": "2026-11-19",
                    },
                    {
                        "security": {"market": "SZ", "code": "000009"},
                        "shares": 4000,
                        "amount": 40000,
                        "fee": 0,
                        "bought": "2026-11-19",
                    },
                ],
            },
        )["allocation_id"]
        s.call("POST", f"allocations/{aid}/confirm")

        nodes = {
            "sec": {
                "kind": "securities",
                "securities": [{"market": "SZ", "code": "000001"}, {"market": "SZ", "code": "000002"}],
            },
            "reb": {
                "kind": "trade",
                "action": "rebalance",
                "unit_scope": "fixed",
                "unit_ids": [unit_id],
                "sizing": {
                    "mode": "equal_weight_batch",
                    "value": {"kind": "constant", "value": 0.8, "unit": "percent"},
                    "direction": "both",
                },
                "rule": {
                    "priority": 0,
                    "confirmation": "manual",
                    "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                },
            },
        }
        wid, rev = s.graph(nodes, [("sec", "reb")], entries={"entry": ["sec"]})
        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        by_code = {p["position"]["security"]["code"]: p for p in plans}
        assert set(by_code) == {"000001", "000002"}
        assert by_code["000001"]["shares"] == 1500
        assert Decimal(by_code["000001"]["planned_budget"]) == Decimal("15000.00")
        assert by_code["000002"]["shares"] == 500
        assert Decimal(by_code["000002"]["planned_budget"]) == Decimal("5000.00")

        for p in plans:
            s.call("POST", f"plans/{p['plan_id']}/cancel")

        nodes2 = {
            "sec": {
                "kind": "securities",
                "securities": [{"market": "SZ", "code": "000001"}, {"market": "SZ", "code": "000002"}],
            },
            "reb": {
                "kind": "trade",
                "action": "rebalance",
                "unit_scope": "fixed",
                "unit_ids": [unit_id],
                "sizing": {
                    "mode": "target_weight_pct",
                    "value": {"kind": "constant", "value": 0.31, "unit": "percent"},
                    "direction": "buy_only",
                    "min_delta": {"kind": "constant", "value": 0.02, "unit": "percent"},
                    "min_delta_unit": "weight_pct",
                },
                "rule": {
                    "priority": 0,
                    "confirmation": "manual",
                    "shortage_policy": "skip",
                    "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                },
            },
        }
        wid2, rev2 = s.graph(nodes2, [("sec", "reb")], entries={"entry": ["sec"]})
        rid2 = s.run(wid2, rev2)
        (batch2,) = s.call("GET", f"batches?run_id={rid2}")["items"]
        plans2 = s.call("GET", f"plans?batch_id={batch2['batch_id']}")["items"]
        skips2 = s.call("GET", f"batches/{batch2['batch_id']}/skips")["items"]
        intents2 = {i["intent_id"]: i for i in batch2["intents"]}
        assert plans2 == []
        skip_reasons2 = {intents2[sk["intent_id"]]["position"]["security"]["code"]: sk["reason"] for sk in skips2}
        assert "可用资金不足" in skip_reasons2["000001"]
        assert "最小调整阈值" in skip_reasons2["000002"]

        nodes3 = {
            "sec": {"kind": "securities", "securities": [{"market": "SZ", "code": "000002"}]},
            "reb": {
                "kind": "trade",
                "action": "rebalance",
                "unit_scope": "fixed",
                "unit_ids": [unit_id],
                "sizing": {
                    "mode": "target_weight_pct",
                    "value": {"kind": "constant", "value": 0.32, "unit": "percent"},
                    "direction": "buy_only",
                    "min_delta": {"kind": "constant", "value": 0.015, "unit": "percent"},
                    "min_delta_unit": "weight_pct",
                },
                "rule": {
                    "priority": 0,
                    "confirmation": "manual",
                    "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                },
            },
        }
        wid3, rev3 = s.graph(nodes3, [("sec", "reb")], entries={"entry": ["sec"]})
        rid3 = s.run(wid3, rev3)
        (batch3,) = s.call("GET", f"batches?run_id={rid3}")["items"]
        (plan3,) = s.call("GET", f"plans?batch_id={batch3['batch_id']}")["items"]
        assert (plan3["side"], plan3["current_shares"], plan3["target_shares"], plan3["shares"]) == (
            "buy",
            3000,
            3200,
            200,
        )


def test_http_max_buy_count_backfill_vs_take_three(tmp_path: Path) -> None:
    scene = _HttpScene(
        tmp_path / "ticket-274-backfill",
        suspended={"000002"},
        prices={
            "000001": Decimal(10),
            "000002": Decimal(10),
            "000003": Decimal(10),
            "000004": Decimal(10),
        },
    )
    with scene.open() as s:
        sim_take = _zero_fee_sim_unit(s, "截取单元", "100000")
        sim_limit = _zero_fee_sim_unit(s, "限买单元", "100000")

        nodes = {
            "sec": {
                "kind": "securities",
                "securities": [
                    {"market": "SZ", "code": "000001"},
                    {"market": "SZ", "code": "000002"},
                    {"market": "SZ", "code": "000003"},
                    {"market": "SZ", "code": "000004"},
                ],
            },
            "take3": {"kind": "take", "count": 3},
            "buy_take": {
                "kind": "trade",
                "action": "buy",
                "unit_scope": "fixed",
                "unit_ids": [sim_take],
                "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200.0, "unit": "shares"}},
                "rule": {
                    "priority": 0,
                    "confirmation": "manual",
                    "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                },
            },
            "buy_limit": {
                "kind": "trade",
                "action": "buy",
                "unit_scope": "fixed",
                "unit_ids": [sim_limit],
                "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200.0, "unit": "shares"}},
                "max_buy_count": 3,
                "rule": {
                    "priority": 0,
                    "confirmation": "manual",
                    "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                },
            },
        }
        wid, rev = s.graph(
            nodes,
            [("sec", "take3"), ("take3", "buy_take"), ("sec", "buy_limit")],
            entries={"entry": ["sec"]},
        )
        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        take_codes = [p["position"]["security"]["code"] for p in plans if p["position"]["unit_id"] == sim_take]
        limit_codes = [p["position"]["security"]["code"] for p in plans if p["position"]["unit_id"] == sim_limit]
        assert take_codes == ["000001", "000003"]
        assert limit_codes == ["000001", "000003", "000004"]
