from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from app.plugin_api import StopSignal
from contracts.common import Problem, Security
from contracts.data import Quote
from contracts.formulas import ExpressionValue, FieldRefValue
from scheduler.calculation import _value_spec_is_realtime
from tests.test_trading_journeys import OfflineMarketCapability, Scene


class _EtfFieldMarketCapability(OfflineMarketCapability):
    def __init__(self, clock) -> None:
        super().__init__(clock)
        self.last_prices: dict[Security, Decimal | None] = {}
        self.quote_problems: dict[Security, tuple[Problem, ...]] = {}
        self.industries: dict[Security, str | None] = {}
        self.listing_dates: dict[Security, date | None] = {}
        self.quote_many_requests: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []

    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        base = super().quote(security, deadline, stop=stop)
        last = self.last_prices.get(security, base.last)
        problems = self.quote_problems.get(security, ())
        return replace(base, last=last, problems=problems)

    def quote_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        self.quote_many_requests.append((securities, fields))
        return super().quote_many(securities, deadline, fields=fields, stop=stop)

    def facts(
        self,
        security: Security,
        deadline: datetime,
        *,
        financial: bool = False,
        stop: StopSignal | None = None,
    ):
        base = super().facts(security, deadline, financial=financial, stop=stop)
        if security in self.industries:
            base = replace(base, industry=self.industries[security])
        if security in self.listing_dates:
            base = replace(
                base,
                listing_date=self.listing_dates[security],
                finance_stamp=base.finance_stamp or self._stamp(),
            )
        return base

    def facts_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ):
        financial = bool(set(fields) & {"circulating_shares", "total_shares", "listing_date"})
        return {sec: self.facts(sec, deadline, financial=financial, stop=stop) for sec in securities}


class _EtfFieldScene(Scene):
    def _create_market_capability(self) -> OfflineMarketCapability:
        return _EtfFieldMarketCapability(self.clock)


def _trial_batch_items(res: dict) -> dict[str, dict]:
    return {f"{item['subject']['market']}.{item['subject']['code']}": item for item in res["items"]}


def test_formula_validation_and_trial_for_iopv_premium_rate_and_is_etf(tmp_path: Path) -> None:
    with _EtfFieldScene(tmp_path).open() as s:
        market = s.market_capability
        assert isinstance(market, _EtfFieldMarketCapability)

        sh_etf = Security("SH", "510300")
        sz_etf = Security("SZ", "159915")
        money_etf = Security("SH", "511990")
        zero_iopv_etf = Security("SH", "512000")
        no_last_etf = Security("SH", "513100")
        stock = Security("SH", "600519")
        index_sec = Security("SH", "000300")

        market.last_prices[sh_etf] = Decimal("4.185")
        market.iopv[sh_etf] = Decimal("4.1234")
        market.last_prices[sz_etf] = Decimal("2.050")
        market.iopv[sz_etf] = Decimal("2.0000")
        market.last_prices[money_etf] = Decimal("100.001")
        market.iopv[money_etf] = None
        market.last_prices[zero_iopv_etf] = Decimal("1.000")
        market.iopv[zero_iopv_etf] = Decimal(0)
        market.last_prices[no_last_etf] = None
        market.iopv[no_last_etf] = Decimal("1.5000")
        market.last_prices[stock] = Decimal("1500.00")
        market.iopv[stock] = Decimal("1499.0000")
        market.last_prices[index_sec] = Decimal("3800.00")
        market.iopv[index_sec] = Decimal("3790.0000")

        catalog = s.call("GET", "field-catalog")
        market_fields = {item["field"]: item for item in catalog["fields"]["market"]}
        assert market_fields["iopv"]["label"] == "IOPV"
        assert market_fields["iopv"]["unit"] == "yuan"
        assert market_fields["iopv"]["expression_token"] == "IOPV"
        assert market_fields["premium_rate"]["label"] == "折溢价率"
        assert market_fields["premium_rate"]["unit"] == "percent"
        assert market_fields["premium_rate"]["expression_token"] == "折溢价率"
        assert market_fields["is_etf"]["unit"] == "number"
        assert market_fields["is_etf"]["expression_token"] == "是否场内ETF"

        bad_iopv = s.http.post(
            "formulas/validate",
            json={
                "name": "非法序列",
                "text": "均值:MA(IOPV,5);",
                "parameters": [],
                "outputs": [{"name": "均值", "kind": "number"}],
            },
        )
        assert bad_iopv.status_code == 422

        bad_prem = s.http.post(
            "formulas/validate",
            json={
                "name": "非法序列2",
                "text": "均值:MA(折溢价率,5);",
                "parameters": [],
                "outputs": [{"name": "均值", "kind": "number"}],
            },
        )
        assert bad_prem.status_code == 422

        market.calls.clear()
        market.quote_many_requests.clear()
        is_etf_def = {
            "formula_id": "f-is-etf",
            "name": "品种判断",
            "text": "品种:是否场内ETF;",
            "parameters": [],
            "outputs": [{"name": "品种", "kind": "number"}],
        }
        is_etf_res = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "collection",
                "securities": [
                    {"market": "SH", "code": "510300"},
                    {"market": "SH", "code": "588000"},
                    {"market": "SZ", "code": "159915"},
                    {"market": "SZ", "code": "158001"},
                    {"market": "SH", "code": "600519"},
                    {"market": "SH", "code": "000300"},
                ],
                "definition": is_etf_def,
                "use": {
                    "formula_id": "f-is-etf",
                    "outputs": ["品种"],
                    "parameters": {},
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 1},
                },
            },
        )
        assert market.calls == []
        assert market.quote_many_requests == []
        by_sec = _trial_batch_items(is_etf_res)
        assert by_sec["SH.510300"]["outputs"]["品种"] == 1.0
        assert by_sec["SH.588000"]["outputs"]["品种"] == 1.0
        assert by_sec["SZ.159915"]["outputs"]["品种"] == 1.0
        assert by_sec["SZ.158001"]["outputs"]["品种"] == 1.0
        assert by_sec["SH.600519"]["outputs"]["品种"] == 0.0
        assert by_sec["SH.000300"]["outputs"]["品种"] == 0.0

        iopv_def = {
            "formula_id": "f-iopv",
            "name": "实时净值与折溢价",
            "text": "净值:IOPV;\n溢价:折溢价率;\n低溢价:折溢价率<1.5%;",
            "parameters": [],
            "outputs": [
                {"name": "净值", "kind": "number"},
                {"name": "溢价", "kind": "number"},
                {"name": "低溢价", "kind": "signal"},
            ],
        }
        iopv_res = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "collection",
                "securities": [
                    {"market": "SH", "code": "510300"},
                    {"market": "SZ", "code": "159915"},
                    {"market": "SH", "code": "511990"},
                    {"market": "SH", "code": "512000"},
                    {"market": "SH", "code": "513100"},
                    {"market": "SH", "code": "600519"},
                    {"market": "SH", "code": "000300"},
                ],
                "definition": iopv_def,
                "use": {
                    "formula_id": "f-iopv",
                    "outputs": ["净值", "溢价", "低溢价"],
                    "parameters": {},
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 1},
                },
            },
        )
        items = _trial_batch_items(iopv_res)
        assert items["SH.510300"]["status"] == "ok"
        assert items["SH.510300"]["outputs"]["净值"] == pytest.approx(4.1234, rel=1e-6)
        assert items["SH.510300"]["outputs"]["溢价"] == pytest.approx(4.185 / 4.1234 - 1, rel=1e-6)
        assert items["SH.510300"]["outputs"]["低溢价"] == 1.0

        assert items["SZ.159915"]["status"] == "ok"
        assert items["SZ.159915"]["outputs"]["净值"] == pytest.approx(2.0, rel=1e-6)
        assert items["SZ.159915"]["outputs"]["溢价"] == pytest.approx(0.025, rel=1e-6)
        assert items["SZ.159915"]["outputs"]["低溢价"] == 0.0

        for missing_key in ("SH.511990", "SH.512000", "SH.513100", "SH.600519", "SH.000300"):
            assert items[missing_key]["status"] == "not_computable", missing_key
            assert items[missing_key]["problem"]["code"] == "missing_input"
            assert items[missing_key]["problem"]["message"]

        assert any(set(fields) >= {"iopv", "last"} for _, fields in market.quote_many_requests)

        stock_only_iopv = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "security",
                "security": {"market": "SH", "code": "600519"},
                "definition": {
                    "formula_id": "f-only-iopv",
                    "name": "仅净值",
                    "text": "净值:IOPV;",
                    "parameters": [],
                    "outputs": [{"name": "净值", "kind": "number"}],
                },
                "use": {
                    "formula_id": "f-only-iopv",
                    "outputs": ["净值"],
                    "parameters": {},
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 1},
                },
            },
        )
        assert stock_only_iopv["items"][0]["status"] == "not_computable"
        assert stock_only_iopv["items"][0]["problem"]["code"] == "missing_input"


def test_builtin_exclude_board_keeps_star_etfs_and_documents_ordinary_stock_scope(tmp_path: Path) -> None:
    with _EtfFieldScene(tmp_path).open() as s:
        formulas = s.call("GET", "formulas")["items"]
        exclude_board = next(item for item in formulas if item["formula_id"] == "builtin-exclude-board")
        assert "588" in exclude_board["text"] and "589" in exclude_board["text"]
        assert "普通股票" in exclude_board["text"]

        trial = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "collection",
                "securities": [
                    {"market": "SH", "code": "600519"},
                    {"market": "SZ", "code": "000001"},
                    {"market": "SZ", "code": "300750"},
                    {"market": "SH", "code": "688001"},
                    {"market": "SH", "code": "588000"},
                    {"market": "SH", "code": "589000"},
                    {"market": "SH", "code": "510300"},
                    {"market": "SZ", "code": "159915"},
                ],
                "definition": exclude_board,
                "use": {
                    "formula_id": "builtin-exclude-board",
                    "outputs": [],
                    "parameters": {
                        "MAIN": {"kind": "constant", "value": 1, "unit": "number"},
                        "GEM": {"kind": "constant", "value": 1, "unit": "number"},
                        "STAR": {"kind": "constant", "value": 1, "unit": "number"},
                    },
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 1},
                },
            },
        )
        items = _trial_batch_items(trial)
        for stock_code in ("SH.600519", "SZ.000001", "SZ.300750", "SH.688001"):
            assert items[stock_code]["status"] == "not_matched", stock_code
            assert items[stock_code]["matched"] is False
        for etf_code in ("SH.588000", "SH.589000", "SH.510300", "SZ.159915"):
            assert items[etf_code]["status"] == "matched", etf_code
            assert items[etf_code]["matched"] is True


def _save_and_run_workflow(s: Scene, name: str, graph: dict, *, expected_status: str = "succeeded") -> tuple[str, str]:
    wf = s.call("POST", "workflows", {"name": name})
    wid = wf["workflow_id"]
    inspected = s.call("POST", f"workflows/{wid}/inspect", graph)
    assert inspected["valid"] is True, inspected
    rev = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph})
    s.call("POST", f"workflows/{wid}/resume")
    s.call("POST", f"workflows/{wid}/entries/trg/resume")
    run = s.call("POST", f"workflows/{wid}/entries/trg/runs", {"revision_id": rev["revision_id"]})
    s.wait_run(run["run_id"], expected_status=expected_status)
    return wid, run["run_id"]


def test_workflow_route_compute_sort_and_substitute_decision_with_etf_fields(tmp_path: Path) -> None:
    with _EtfFieldScene(tmp_path).open() as s:
        market = s.market_capability
        assert isinstance(market, _EtfFieldMarketCapability)

        unit = s.call("POST", "units", {"name": "ETF单元", "environment": "simulated", "max_holdings": 5})
        uid = unit["unit_id"]

        sh_etf = Security("SH", "510300")
        star_etf = Security("SH", "588000")
        sz_etf = Security("SZ", "159915")
        money_etf = Security("SH", "511990")
        stock = Security("SH", "600519")

        market.last_prices[sh_etf] = Decimal("4.185")
        market.iopv[sh_etf] = Decimal("4.1234")
        market.last_prices[star_etf] = Decimal("1.000")
        market.iopv[star_etf] = Decimal("1.0050")
        market.last_prices[sz_etf] = Decimal("2.050")
        market.iopv[sz_etf] = Decimal("2.0000")
        market.last_prices[money_etf] = Decimal("100.001")
        market.iopv[money_etf] = None
        market.last_prices[stock] = Decimal("1500.00")
        market.iopv[stock] = Decimal("1499.0000")

        static_split_graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "secs",
                    "name": "",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SH", "code": "510300"},
                            {"market": "SZ", "code": "159915"},
                        ],
                    },
                },
                {
                    "node_id": "split",
                    "name": "",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": True,
                        "unit_ids": [],
                        "rules": [
                            {
                                "port_id": "etf_only",
                                "name": "场内ETF",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "market",
                                                "field": "is_etf",
                                                "unit_scope": "current",
                                            },
                                            "comparison": {
                                                "operator": "eq",
                                                "threshold": {"kind": "constant", "value": 1, "unit": "number"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "secs",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "data",
                    "source_node_id": "secs",
                    "source_port_id": "out",
                    "target_node_id": "split",
                    "target_port_id": "in",
                },
            ],
        }
        market.calls.clear()
        market.quote_many_requests.clear()
        _, static_run_id = _save_and_run_workflow(s, "静态分流零请求", static_split_graph)
        assert market.calls == []
        assert market.quote_many_requests == []
        etf_members = s.call("GET", f"runs/{static_run_id}/nodes/split/ports/etf_only/members")["items"]
        other_members = s.call("GET", f"runs/{static_run_id}/nodes/split/ports/other/members")["items"]
        assert {m["subject"]["code"] for m in etf_members} == {"510300", "159915"}
        assert {m["subject"]["code"] for m in other_members} == {"600519"}

        full_graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "secs",
                    "name": "",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SH", "code": "510300"},
                            {"market": "SH", "code": "588000"},
                            {"market": "SZ", "code": "159915"},
                            {"market": "SH", "code": "511990"},
                        ],
                    },
                },
                {
                    "node_id": "rt_prem",
                    "name": "",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": True,
                        "unit_ids": [],
                        "rules": [
                            {
                                "port_id": "low_prem",
                                "name": "低溢价ETF",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "market",
                                                "field": "premium_rate",
                                                "unit_scope": "current",
                                            },
                                            "comparison": {
                                                "operator": "lt",
                                                "threshold": {"kind": "constant", "value": 0.015, "unit": "percent"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
                {
                    "node_id": "comp",
                    "name": "计算ETF指标",
                    "x": 480,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "实时净值",
                                "unit": "yuan",
                                "value": {
                                    "kind": "field",
                                    "namespace": "market",
                                    "field": "iopv",
                                    "unit_scope": "current",
                                },
                            },
                            {
                                "kind": "field",
                                "name": "实时折溢价",
                                "unit": "percent",
                                "value": {
                                    "kind": "field",
                                    "namespace": "market",
                                    "field": "premium_rate",
                                    "unit_scope": "current",
                                },
                            },
                            {
                                "kind": "field",
                                "name": "表达式折溢价",
                                "unit": "percent",
                                "value": {"kind": "expression", "text": "折溢价率"},
                            },
                            {
                                "kind": "field",
                                "name": "品种标识",
                                "unit": "number",
                                "value": {
                                    "kind": "field",
                                    "namespace": "market",
                                    "field": "is_etf",
                                    "unit_scope": "current",
                                },
                            },
                            {
                                "kind": "field",
                                "name": "基准ETF溢价",
                                "unit": "percent",
                                "value": {
                                    "kind": "expression",
                                    "text": "折溢价率",
                                    "security": {"market": "SH", "code": "510300"},
                                },
                            },
                        ],
                    },
                },
                {
                    "node_id": "sort_prem",
                    "name": "",
                    "x": 640,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "sort",
                        "method": "single",
                        "terms": [
                            {
                                "value": {
                                    "kind": "field",
                                    "namespace": "market",
                                    "field": "premium_rate",
                                    "unit_scope": "current",
                                },
                                "direction": "ascending",
                                "weight": 1,
                            }
                        ],
                    },
                },
                {
                    "node_id": "rt_sub_expr",
                    "name": "",
                    "x": 480,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": True,
                        "unit_ids": [],
                        "rules": [
                            {
                                "port_id": "etf_sub",
                                "name": "表达式替代分流",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "expression", "text": "是否场内ETF"},
                                            "comparison": {
                                                "operator": "eq",
                                                "threshold": {"kind": "constant", "value": 1, "unit": "number"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
                {
                    "node_id": "cnl_sub",
                    "name": "",
                    "x": 640,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "cancel",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "side": None,
                        "scope": "current_workflow",
                    },
                },
                {
                    "node_id": "comp_ref_on_stock",
                    "name": "普通股引用ETF基准",
                    "x": 640,
                    "y": 260,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "基准净值",
                                "unit": "yuan",
                                "value": {
                                    "kind": "expression",
                                    "text": "IOPV",
                                    "security": {"market": "SH", "code": "510300"},
                                },
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "secs",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "data",
                    "source_node_id": "secs",
                    "source_port_id": "out",
                    "target_node_id": "rt_prem",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e3",
                    "kind": "data",
                    "source_node_id": "rt_prem",
                    "source_port_id": "low_prem",
                    "target_node_id": "comp",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e4",
                    "kind": "data",
                    "source_node_id": "comp",
                    "source_port_id": "out",
                    "target_node_id": "sort_prem",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e5",
                    "kind": "data",
                    "source_node_id": "rt_prem",
                    "source_port_id": "incomputable",
                    "target_node_id": "rt_sub_expr",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e6",
                    "kind": "data",
                    "source_node_id": "rt_sub_expr",
                    "source_port_id": "etf_sub",
                    "target_node_id": "cnl_sub",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e7",
                    "kind": "data",
                    "source_node_id": "rt_sub_expr",
                    "source_port_id": "other",
                    "target_node_id": "comp_ref_on_stock",
                    "target_port_id": "in",
                },
            ],
        }
        _, run_id = _save_and_run_workflow(s, "ETF 折溢价分流计算排序与替代判断", full_graph, expected_status="partial")

        low_members = s.call("GET", f"runs/{run_id}/nodes/rt_prem/ports/low_prem/members")["items"]
        other_prem = s.call("GET", f"runs/{run_id}/nodes/rt_prem/ports/other/members")["items"]
        inc_prem = s.call("GET", f"runs/{run_id}/nodes/rt_prem/ports/incomputable/members")["items"]
        assert {m["subject"]["code"] for m in low_members} == {"510300", "588000"}
        assert {m["subject"]["code"] for m in other_prem} == {"159915"}
        assert {m["subject"]["code"] for m in inc_prem} == {"600519", "511990"}
        for m in inc_prem:
            assert m["problem"]["code"] == "missing_input"

        sorted_members = s.call("GET", f"runs/{run_id}/nodes/sort_prem/ports/out/members")["items"]
        assert [m["subject"]["code"] for m in sorted_members] == ["588000", "510300"]
        comp_by_code = {
            m["subject"]["code"]: {cf["name"]: cf["value"] for cf in m["computed_fields"]} for m in sorted_members
        }
        assert comp_by_code["588000"]["实时净值"] == pytest.approx(1.005, rel=1e-6)
        assert comp_by_code["588000"]["实时折溢价"] == pytest.approx(1.0 / 1.005 - 1, rel=1e-6)
        assert comp_by_code["588000"]["表达式折溢价"] == pytest.approx(1.0 / 1.005 - 1, rel=1e-6)
        assert comp_by_code["588000"]["品种标识"] == 1.0
        assert comp_by_code["588000"]["基准ETF溢价"] == pytest.approx(4.185 / 4.1234 - 1, rel=1e-6)

        sub_etf = s.call("GET", f"runs/{run_id}/nodes/rt_sub_expr/ports/etf_sub/members")["items"]
        sub_other = s.call("GET", f"runs/{run_id}/nodes/rt_sub_expr/ports/other/members")["items"]
        assert [m["subject"]["code"] for m in sub_etf] == ["511990"]
        assert [m["subject"]["code"] for m in sub_other] == ["600519"]

        stock_ref_out = s.call("GET", f"runs/{run_id}/nodes/comp_ref_on_stock/ports/out/members")["items"]
        assert len(stock_ref_out) == 1
        stock_cfs = {cf["name"]: cf["value"] for cf in stock_ref_out[0]["computed_fields"]}
        assert stock_cfs["基准净值"] == pytest.approx(4.1234, rel=1e-6)


def test_etf_missing_corporate_finance_and_industry_route_to_incomputable(tmp_path: Path) -> None:
    with _EtfFieldScene(tmp_path).open() as s:
        market = s.market_capability
        assert isinstance(market, _EtfFieldMarketCapability)

        stock = Security("SH", "600519")
        market.industries[stock] = "白酒"
        market.listing_dates[stock] = date(2001, 8, 27)

        graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "secs",
                    "name": "",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SH", "code": "510300"},
                        ],
                    },
                },
                {
                    "node_id": "rt_fin",
                    "name": "",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": True,
                        "unit_ids": [],
                        "rules": [
                            {
                                "port_id": "has_fin",
                                "name": "财报股本与上市日数",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "expression",
                                                "text": "CAPITAL > 0 AND TOTALCAPITAL > 0 AND FINANCE(42) >= 0",
                                            },
                                            "comparison": {
                                                "operator": "eq",
                                                "threshold": {"kind": "constant", "value": 1, "unit": "number"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
                {
                    "node_id": "rt_ind",
                    "name": "",
                    "x": 320,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": True,
                        "unit_ids": [],
                        "rules": [
                            {
                                "port_id": "in_ind",
                                "name": "行业匹配",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "expression", "text": "INBLOCK('HY.白酒')"},
                                            "comparison": {
                                                "operator": "eq",
                                                "threshold": {"kind": "constant", "value": 1, "unit": "number"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "secs",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "data",
                    "source_node_id": "secs",
                    "source_port_id": "out",
                    "target_node_id": "rt_fin",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e3",
                    "kind": "data",
                    "source_node_id": "secs",
                    "source_port_id": "out",
                    "target_node_id": "rt_ind",
                    "target_port_id": "in",
                },
            ],
        }
        _, run_id = _save_and_run_workflow(s, "ETF缺失财报与行业路由不可计算", graph, expected_status="partial")

        fin_hit = s.call("GET", f"runs/{run_id}/nodes/rt_fin/ports/has_fin/members")["items"]
        fin_inc = s.call("GET", f"runs/{run_id}/nodes/rt_fin/ports/incomputable/members")["items"]
        assert [m["subject"]["code"] for m in fin_hit] == ["600519"]
        assert [m["subject"]["code"] for m in fin_inc] == ["510300"]
        assert fin_inc[0]["problem"]["code"] == "missing_input"

        ind_hit = s.call("GET", f"runs/{run_id}/nodes/rt_ind/ports/in_ind/members")["items"]
        ind_inc = s.call("GET", f"runs/{run_id}/nodes/rt_ind/ports/incomputable/members")["items"]
        assert [m["subject"]["code"] for m in ind_hit] == ["600519"]
        assert [m["subject"]["code"] for m in ind_inc] == ["510300"]
        assert ind_inc[0]["problem"]["code"] == "missing_input"


def test_iopv_and_premium_rate_realtime_classification_and_read_failed_honesty(tmp_path: Path) -> None:
    svc = cast(Any, None)
    assert _value_spec_is_realtime(FieldRefValue("market", "iopv"), {}, svc, frozenset()) is True
    assert _value_spec_is_realtime(FieldRefValue("market", "premium_rate"), {}, svc, frozenset()) is True
    assert _value_spec_is_realtime(FieldRefValue("market", "is_etf"), {}, svc, frozenset()) is False
    assert _value_spec_is_realtime(ExpressionValue("IOPV"), {}, svc, frozenset()) is True
    assert _value_spec_is_realtime(ExpressionValue("折溢价率"), {}, svc, frozenset()) is True
    assert _value_spec_is_realtime(ExpressionValue("是否场内ETF"), {}, svc, frozenset()) is False

    with _EtfFieldScene(tmp_path).open() as s:
        market = s.market_capability
        assert isinstance(market, _EtfFieldMarketCapability)
        sh_etf = Security("SH", "510300")
        market.last_prices[sh_etf] = Decimal("4.185")
        market.iopv[sh_etf] = None
        market.quote_problems[sh_etf] = (Problem("read_failed", "IOPV 接口超时", field="iopv"),)

        fault_graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "secs",
                    "name": "",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "510300"}]},
                },
                {
                    "node_id": "rt_fault",
                    "name": "",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": True,
                        "unit_ids": [],
                        "rules": [
                            {
                                "port_id": "r1",
                                "name": "折溢价检查",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "market",
                                                "field": "premium_rate",
                                                "unit_scope": "current",
                                            },
                                            "comparison": {
                                                "operator": "lt",
                                                "threshold": {"kind": "constant", "value": 0.015, "unit": "percent"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "secs",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "data",
                    "source_node_id": "secs",
                    "source_port_id": "out",
                    "target_node_id": "rt_fault",
                    "target_port_id": "in",
                },
            ],
        }
        _, run_id = _save_and_run_workflow(s, "IOPV读取故障诚实失败", fault_graph, expected_status="partial")
        results = {r["node_id"]: r for r in s.call("GET", f"runs/{run_id}/results")["items"]}
        assert results["rt_fault"]["status"] == "read_failed"
