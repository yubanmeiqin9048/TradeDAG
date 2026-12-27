from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from tradedag_sdk import StopSignal
from tradedag_sdk.data import InputSpec, Quote
from tradedag_sdk.market import MarketCapability

from tests.support.scenes import OfflineMarketCapability, Scene
from tests.unit._helpers import _edge, _manual_trigger
from tests.unit.test_market_service import _quote
from tests.unit.test_strategy_catalog import STOCK, Clock
from tradedag.formula.engine import evaluate, evaluate_expression
from tradedag.formula.models import (
    Definition,
    ExpressionValue,
    FieldRefValue,
    FormulaInputs,
    FormulaSnapshot,
    FormulaUse,
    Output,
)
from tradedag.formula.validation import compile_expression
from tradedag.http.openapi import field_catalog_contract
from tradedag.kernel.types import BEIJING, Problem, Rejected, Security
from tradedag.market.service import MarketService
from tradedag.workflow.nodes.common import value_spec_is_realtime


class _AuctionUnmatchedCapability(MarketCapability):
    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self.calls: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []
        self.unmatched_shares: dict[Security, Decimal | None] = {}
        self.unmatched_ratio: dict[Security, Decimal | None] = {}
        self.auction_price: dict[Security, Decimal | None] = {}
        self.auction_amount: dict[Security, Decimal | None] = {}
        self.field_problems: dict[Security, tuple[Problem, ...]] = {}

    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        return _quote(self._clock, security, with_book=True)

    def quote_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        self.calls.append((securities, fields))
        field_set = set(fields)
        out: dict[Security, Quote | Problem] = {}
        for sec in securities:
            base = _quote(self._clock, sec, with_book=False)
            problems = tuple(p for p in self.field_problems.get(sec, ()) if p.field in field_set)
            out[sec] = replace(
                base,
                auction_price=self.auction_price.get(sec) if "auction_price" in field_set else None,
                auction_amount=self.auction_amount.get(sec) if "auction_amount" in field_set else None,
                auction_unmatched_shares=(
                    self.unmatched_shares.get(sec) if "auction_unmatched_shares" in field_set else None
                ),
                auction_unmatched_ratio=(
                    self.unmatched_ratio.get(sec) if "auction_unmatched_ratio" in field_set else None
                ),
                problems=problems,
            )
        return out

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False, stop: StopSignal | None = None):
        raise NotImplementedError

    def facts_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ):
        raise NotImplementedError

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ):
        raise NotImplementedError

    def intraday_bars(
        self, security: Security, trading_date: date, deadline: datetime, *, stop: StopSignal | None = None
    ):
        raise NotImplementedError

    def daily_bars_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ):
        raise NotImplementedError

    def capital_changes(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None):
        raise NotImplementedError


def test_market_cache_merges_auction_unmatched_orthogonally_without_false_hits() -> None:
    clock = Clock()
    clock.at = datetime(2026, 11, 20, 9, 26, 0, tzinfo=BEIJING)
    cap = _AuctionUnmatchedCapability(clock)
    cap.auction_price[STOCK] = Decimal("8.08")
    cap.auction_amount[STOCK] = Decimal(1234560)
    cap.unmatched_shares[STOCK] = Decimal(-35000)
    cap.unmatched_ratio[STOCK] = Decimal("-0.035")
    service = MarketService(clock, cap, source="mem")

    first = service.quote_many((STOCK,), clock.now() + timedelta(seconds=10), fields=("last", "auction_price"))
    q1 = first[STOCK]
    assert isinstance(q1, Quote)
    assert q1.auction_price == Decimal("8.08")
    assert q1.auction_unmatched_ratio is None
    assert len(cap.calls) == 1

    second = service.quote_many((STOCK,), clock.now() + timedelta(seconds=10), fields=("auction_unmatched_shares",))
    q2 = second[STOCK]
    assert isinstance(q2, Quote)
    assert q2.auction_unmatched_shares == Decimal(-35000)
    assert len(cap.calls) == 2

    clock.at += timedelta(seconds=2)
    third = service.quote_many((STOCK,), clock.now() + timedelta(seconds=10), fields=("auction_unmatched_ratio",))
    q3 = third[STOCK]
    assert isinstance(q3, Quote)
    assert q3.auction_unmatched_ratio == Decimal("-0.035")
    assert len(cap.calls) == 3

    fourth = service.quote_many(
        (STOCK,),
        clock.now() + timedelta(seconds=10),
        fields=("last", "auction_price", "auction_unmatched_shares", "auction_unmatched_ratio"),
    )
    q4 = fourth[STOCK]
    assert isinstance(q4, Quote)
    assert q4.last == Decimal("8.4")
    assert q4.auction_price == Decimal("8.08")
    assert q4.auction_unmatched_shares == Decimal(-35000)
    assert q4.auction_unmatched_ratio == Decimal("-0.035")
    assert len(cap.calls) == 3

    book_quote = service.quote(STOCK, clock.now() + timedelta(seconds=10))
    assert book_quote.book_stamp is not None
    fifth = service.quote_many(
        (STOCK,),
        clock.now() + timedelta(seconds=10),
        fields=("last", "auction_unmatched_shares", "auction_unmatched_ratio"),
    )
    q5 = fifth[STOCK]
    assert isinstance(q5, Quote)
    assert q5.auction_unmatched_shares == Decimal(-35000)
    assert q5.auction_unmatched_ratio == Decimal("-0.035")
    assert len(cap.calls) == 3

    clock.at += timedelta(seconds=4)
    expired_merged = service.quote_many(
        (STOCK,), clock.now() + timedelta(seconds=10), fields=("auction_unmatched_shares",)
    )
    assert isinstance(expired_merged[STOCK], Quote)
    assert len(cap.calls) == 4


def test_market_cache_preserves_field_read_failed_for_auction_unmatched() -> None:
    clock = Clock()
    clock.at = datetime(2026, 11, 20, 9, 26, 0, tzinfo=BEIJING)
    cap = _AuctionUnmatchedCapability(clock)
    cap.field_problems[STOCK] = (
        Problem("read_failed", "开盘集合竞价未匹配数据读取失败。", subject=STOCK, field="auction_unmatched_ratio"),
    )
    service = MarketService(clock, cap, source="mem")

    res1 = service.quote_many((STOCK,), clock.now() + timedelta(seconds=10), fields=("last", "auction_unmatched_ratio"))
    q1 = res1[STOCK]
    assert isinstance(q1, Quote)
    assert any(p.code == "read_failed" and p.field == "auction_unmatched_ratio" for p in q1.problems)

    res2 = service.quote_many((STOCK,), clock.now() + timedelta(seconds=10), fields=("auction_unmatched_ratio",))
    q2 = res2[STOCK]
    assert isinstance(q2, Quote)
    assert any(p.code == "read_failed" and p.field == "auction_unmatched_ratio" for p in q2.problems)
    assert len(cap.calls) == 1


def test_field_catalog_and_formula_evaluation_for_auction_unmatched() -> None:
    catalog = field_catalog_contract()
    market_fields = {item["field"]: item for item in catalog["fields"]["market"]}
    assert market_fields["auction_unmatched_shares"]["label"] == "竞价未匹配量"
    assert market_fields["auction_unmatched_shares"]["unit"] == "shares"
    assert market_fields["auction_unmatched_shares"]["expression_token"] == "竞价未匹配量"
    assert market_fields["auction_unmatched_ratio"]["label"] == "竞价未匹配比"
    assert market_fields["auction_unmatched_ratio"]["unit"] == "percent"
    assert market_fields["auction_unmatched_ratio"]["expression_token"] == "竞价未匹配比"
    assert "竞价未匹配量" in catalog["language"]["current_symbols"]
    assert "竞价未匹配比" in catalog["language"]["current_symbols"]

    formulas = cast(Any, None)
    assert (
        value_spec_is_realtime(FieldRefValue("market", "auction_unmatched_shares"), {}, formulas, frozenset()) is False
    )
    assert (
        value_spec_is_realtime(FieldRefValue("market", "auction_unmatched_ratio"), {}, formulas, frozenset()) is False
    )
    assert value_spec_is_realtime(ExpressionValue("竞价未匹配比 < -3%"), {}, formulas, frozenset()) is False

    spec = InputSpec("day", "none", False, 1)
    clock = Clock()
    q_sell = replace(
        _quote(clock, STOCK, with_book=False),
        auction_unmatched_shares=Decimal(-35000),
        auction_unmatched_ratio=Decimal("-0.035"),
    )
    q_zero = replace(
        _quote(clock, STOCK, with_book=False),
        auction_unmatched_shares=Decimal(0),
        auction_unmatched_ratio=Decimal(0),
    )
    q_buy = replace(
        _quote(clock, STOCK, with_book=False),
        auction_unmatched_shares=Decimal(20000),
        auction_unmatched_ratio=Decimal("0.04"),
    )
    q_missing = _quote(clock, STOCK, with_book=False)
    q_failed = replace(
        q_missing,
        problems=(Problem("read_failed", "竞价未匹配读取失败", subject=STOCK, field="auction_unmatched_ratio"),),
    )

    expr_ratio = compile_expression("竞价未匹配比 < -3%", spec)
    assert expr_ratio.deps.current_fields == ("auction_unmatched_ratio",)
    assert evaluate_expression(expr_ratio, spec, FormulaInputs(STOCK, None, q_sell, None)) == 1.0
    assert evaluate_expression(expr_ratio, spec, FormulaInputs(STOCK, None, q_zero, None)) == 0.0
    assert evaluate_expression(expr_ratio, spec, FormulaInputs(STOCK, None, q_buy, None)) == 0.0

    expr_shares = compile_expression("竞价未匹配量", spec)
    assert evaluate_expression(expr_shares, spec, FormulaInputs(STOCK, None, q_sell, None)) == pytest.approx(-35000.0)
    assert evaluate_expression(expr_shares, spec, FormulaInputs(STOCK, None, q_zero, None)) == pytest.approx(0.0)
    assert evaluate_expression(expr_shares, spec, FormulaInputs(STOCK, None, q_buy, None)) == pytest.approx(20000.0)

    expr_coalesce = compile_expression("COALESCE(竞价未匹配比, 0)", spec)
    assert evaluate_expression(expr_coalesce, spec, FormulaInputs(STOCK, None, q_missing, None)) == pytest.approx(0.0)
    with pytest.raises(Rejected) as failed:
        evaluate_expression(expr_coalesce, spec, FormulaInputs(STOCK, None, q_failed, None))
    assert failed.value.problem.code == "read_failed"
    assert failed.value.problem.field == "auction_unmatched_ratio"

    definition = Definition(
        "f-auction-imbalance",
        "竞价卖压判断",
        "卖压:竞价未匹配比 < -3%;\n未匹配量:竞价未匹配量;",
        (),
        (Output("卖压", "signal"), Output("未匹配量", "number")),
    )
    use = FormulaUse("f-auction-imbalance", ("卖压", "未匹配量"), {}, spec)
    snap = FormulaSnapshot("snap-1", "r1", definition, use)
    res = evaluate(snap, FormulaInputs(STOCK, None, q_sell, None))
    assert res["卖压"] == 1.0
    assert res["未匹配量"] == pytest.approx(-35000.0)


class _WorkflowAuctionMarketCapability(OfflineMarketCapability):
    def __init__(self, clock) -> None:
        super().__init__(clock)
        self.unmatched_shares: dict[Security, Decimal | None] = {}
        self.unmatched_ratio: dict[Security, Decimal | None] = {}
        self.quote_problems: dict[Security, tuple[Problem, ...]] = {}

    def quote_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        raw = super().quote_many(securities, deadline, fields=fields, stop=stop)
        field_set = set(fields)
        out: dict[Security, Quote | Problem] = {}
        for sec, entry in raw.items():
            if not isinstance(entry, Quote):
                out[sec] = entry
                continue
            probs = tuple(p for p in self.quote_problems.get(sec, ()) if p.field in field_set)
            out[sec] = replace(
                entry,
                auction_unmatched_shares=(
                    self.unmatched_shares.get(sec) if "auction_unmatched_shares" in field_set else None
                ),
                auction_unmatched_ratio=(
                    self.unmatched_ratio.get(sec) if "auction_unmatched_ratio" in field_set else None
                ),
                problems=entry.problems + probs,
            )
        return out


class _WorkflowAuctionScene(Scene):
    def _create_market_capability(self) -> OfflineMarketCapability:
        return _WorkflowAuctionMarketCapability(self.clock)


def test_workflow_route_and_trial_batch_with_auction_unmatched(tmp_path: Path) -> None:
    with _WorkflowAuctionScene(tmp_path).open() as s:
        market = s.market_capability
        assert isinstance(market, _WorkflowAuctionMarketCapability)

        s_sell = Security("SH", "600519")
        s_zero = Security("SZ", "000001")
        s_buy = Security("SZ", "000002")

        market.unmatched_shares[s_sell] = Decimal(-45000)
        market.unmatched_ratio[s_sell] = Decimal("-0.045")
        market.unmatched_shares[s_zero] = Decimal(0)
        market.unmatched_ratio[s_zero] = Decimal(0)
        market.unmatched_shares[s_buy] = Decimal(15000)
        market.unmatched_ratio[s_buy] = Decimal("0.02")

        trial = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "collection",
                "securities": [
                    {"market": "SH", "code": "600519"},
                    {"market": "SZ", "code": "000001"},
                    {"market": "SZ", "code": "000002"},
                    {"market": "SH", "code": "000300"},
                ],
                "definition": {
                    "formula_id": "f-unmatched",
                    "name": "竞价卖压",
                    "text": "比值:竞价未匹配比;\n净量:竞价未匹配量;\n卖压:竞价未匹配比 < -3%;",
                    "parameters": [],
                    "outputs": [
                        {"name": "比值", "kind": "number"},
                        {"name": "净量", "kind": "number"},
                        {"name": "卖压", "kind": "signal"},
                    ],
                },
                "use": {
                    "formula_id": "f-unmatched",
                    "outputs": ["比值", "净量", "卖压"],
                    "parameters": {},
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 1},
                },
            },
        )
        items = {f"{item['subject']['market']}.{item['subject']['code']}": item for item in trial["items"]}
        assert items["SH.600519"]["status"] == "ok"
        assert items["SH.600519"]["outputs"]["比值"] == pytest.approx(-0.045)
        assert items["SH.600519"]["outputs"]["净量"] == pytest.approx(-45000.0)
        assert items["SH.600519"]["outputs"]["卖压"] == 1.0
        assert items["SH.600519"]["inputs"]["竞价未匹配比"] == pytest.approx(-0.045)
        assert items["SH.600519"]["inputs"]["竞价未匹配量"] == pytest.approx(-45000.0)
        assert items["SZ.000001"]["status"] == "ok"
        assert items["SZ.000001"]["outputs"]["卖压"] == 0.0
        assert items["SZ.000002"]["status"] == "ok"
        assert items["SZ.000002"]["outputs"]["卖压"] == 0.0
        assert items["SH.000300"]["status"] == "not_computable"
        assert items["SH.000300"]["problem"]["code"] == "missing_input"

        graph = {
            "nodes": [
                _manual_trigger("trg", "手动"),
                {
                    "node_id": "secs",
                    "name": "候选池",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SZ", "code": "000001"},
                            {"market": "SZ", "code": "000002"},
                            {"market": "SH", "code": "600000"},
                        ],
                    },
                },
                {
                    "node_id": "rt",
                    "name": "竞价卖压分流",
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
                                "port_id": "sell_pressure",
                                "name": "竞价卖压",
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
                                                "field": "auction_unmatched_ratio",
                                                "unit_scope": "current",
                                            },
                                            "comparison": {
                                                "operator": "lt",
                                                "threshold": {"kind": "constant", "value": -0.03, "unit": "percent"},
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
                _edge("e1", "trg", "start", "secs", "start", "start"),
                _edge("e2", "secs", "out", "rt", "in", "data"),
            ],
        }
        wf = s.call("POST", "workflows", {"name": "竞价卖压路由"})
        wid = wf["workflow_id"]
        inspected = s.call("POST", f"workflows/{wid}/inspect", graph)
        assert inspected["valid"] is True, inspected
        rev = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph})
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/trg/resume")
        run = s.call("POST", f"workflows/{wid}/entries/trg/runs", {"revision_id": rev["revision_id"]})
        s.wait_run(run["run_id"], expected_status="partial")

        sell_members = s.call("GET", f"runs/{run['run_id']}/nodes/rt/ports/sell_pressure/members")["items"]
        other_members = s.call("GET", f"runs/{run['run_id']}/nodes/rt/ports/other/members")["items"]
        incomp_members = s.call("GET", f"runs/{run['run_id']}/nodes/rt/ports/incomputable/members")["items"]
        assert {f"{m['subject']['market']}.{m['subject']['code']}" for m in sell_members} == {"SH.600519"}
        assert {f"{m['subject']['market']}.{m['subject']['code']}" for m in other_members} == {
            "SZ.000001",
            "SZ.000002",
        }
        assert {f"{m['subject']['market']}.{m['subject']['code']}" for m in incomp_members} == {"SH.600000"}

        s.advance(s.clock.now() + timedelta(seconds=6))
        market.quote_problems[s_sell] = (
            Problem("read_failed", "开盘竞价未匹配上游读取失败", subject=s_sell, field="auction_unmatched_ratio"),
        )
        run_fail = s.call("POST", f"workflows/{wid}/entries/trg/runs", {"revision_id": rev["revision_id"]})
        s.wait_run(run_fail["run_id"], expected_status="partial")
        fail_results = s.call("GET", f"runs/{run_fail['run_id']}/results")["items"]
        rt_result = next(item for item in fail_results if item["node_id"] == "rt")
        assert rt_result["status"] == "read_failed"
        assert rt_result["problem"]["code"] == "read_failed"
        assert s.call("GET", f"runs/{run_fail['run_id']}/nodes/rt/ports/incomputable/members")["items"] == []
