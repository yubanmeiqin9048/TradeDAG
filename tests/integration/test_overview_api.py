from __future__ import annotations

from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from tradedag_sdk import BookLevel, Quote, Security, SecurityFacts, Stamp, is_etf_security, is_ordinary_stock

import tradedag.trading.analytics.valuation as valuation_mod
from tests.support.scenes import OfflineMarketCapability, Scene, source

BEIJING = timezone(timedelta(hours=8))
STOCK = Security("SZ", "000001")
STOCK2 = Security("SH", "600001")
STOCK3 = Security("SZ", "300001")


class _MatchingMarketCapability(OfflineMarketCapability):
    def __init__(self, scene: _MatchingScene) -> None:
        super().__init__(scene.clock)
        self._scene = scene

    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: Any = None,
    ) -> dict[Security, Quote | Any]:
        del stop
        scene_ref = self._scene
        want_book = "book" in fields
        out: dict[Security, Quote | Any] = {}
        for security in securities:
            scene_ref.quote_calls += 1
            if scene_ref.quote_override is not None:
                out[security] = scene_ref.quote_override(security, deadline)
                continue
            now = scene_ref.clock.now()
            day = now.astimezone(BEIJING).date()
            stamp = Stamp(
                uuid4().hex,
                now,
                scene_ref.source_time.get(security),
                day,
                "offline_market",
                sequence=scene_ref.sequence.get(security),
            )
            last = scene_ref.last_price.get(security, Decimal("10.00"))
            vol = scene_ref.volume_shares.get(security, Decimal(100000))
            out[security] = Quote(
                security=security,
                stamp=stamp,
                last=last,
                open=Decimal("10.00"),
                previous_close=Decimal("10.00"),
                change_rate=last / Decimal("10.00") - 1,
                bids=scene_ref.bids.get(security, (BookLevel(1, Decimal("9.99"), Decimal(1000)),)) if want_book else (),
                asks=scene_ref.asks.get(security, (BookLevel(1, Decimal("10.05"), Decimal(1000)),))
                if want_book
                else (),
                book_stamp=stamp if want_book else None,
                high=max(last, Decimal("10.00")),
                volume_shares=vol,
                amount=last * vol,
                low=min(last, Decimal("10.00")),
                problems=(),
                iopv=self.iopv.get(security),
            )
        return out

    def facts(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: Any = None,
    ) -> dict[Security, SecurityFacts | Any]:
        del deadline, stop
        scene_ref = self._scene
        financial = bool(set(fields) & {"circulating_shares", "total_shares"})
        want_st = "st" in fields
        want_suspended = "suspended" in fields
        out: dict[Security, SecurityFacts | Any] = {}
        for security in securities:
            now = scene_ref.clock.now()
            stamp = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), "offline_market")
            etf = is_etf_security(security)
            stock = is_ordinary_stock(security)
            out[security] = SecurityFacts(
                security=replace(security, name="场内ETF" if etf else "平安银行"),
                stamp=stamp,
                ordinary_a_share=stock,
                st=False if want_st else None,
                suspended=scene_ref.suspended.get(security, False) if want_suspended else None,
                circulating_shares=Decimal(1_000_000) if financial and stock else None,
                total_shares=Decimal(2_000_000) if financial and stock else None,
                finance_stamp=stamp if financial and stock else None,
                exchange_traded_etf=etf,
                t_plus_zero=self.t_plus_zero.get(security, False if stock else None),
                upper_limit=scene_ref.upper_limit.get(security, Decimal("11.00")) if "upper_limit" in fields else None,
                lower_limit=scene_ref.lower_limit.get(security, Decimal("9.00")) if "lower_limit" in fields else None,
            )
        return out


class _MatchingScene(Scene):
    def _create_market_capability(self) -> _MatchingMarketCapability:
        return _MatchingMarketCapability(self)

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.auction_codes = ["000001"]
        self.bids: dict[Security, tuple[BookLevel, ...]] = {
            STOCK: (BookLevel(1, Decimal("9.99"), Decimal(1000)),),
        }
        self.asks: dict[Security, tuple[BookLevel, ...]] = {
            STOCK: (BookLevel(1, Decimal("10.05"), Decimal(1000)),),
        }
        self.last_price: dict[Security, Decimal] = {STOCK: Decimal("10.00")}
        self.volume_shares: dict[Security, Decimal] = {STOCK: Decimal(100000)}
        self.upper_limit: dict[Security, Decimal] = {STOCK: Decimal("11.00")}
        self.lower_limit: dict[Security, Decimal] = {STOCK: Decimal("9.00")}
        self.source_time: dict[Security, datetime | None] = {}
        self.sequence: dict[Security, int | None] = {}
        self.suspended: dict[Security, bool] = {}
        self.quote_override: Callable[[Security, datetime], Quote] | None = None
        self.quote_calls = 0

    @contextmanager
    def open_sim(self, *, plugin_available: bool = False) -> Generator[_MatchingScene]:
        with self.open(plugin_available=plugin_available):
            yield self

    def tick_market(
        self, security: Security = STOCK, *, step_seconds: int = 1, expect_update: bool = True
    ) -> dict[str, Any] | None:
        self.clock.at += timedelta(seconds=step_seconds)
        target = self.clock.now()
        self.wake_scheduler()
        end = monotonic() + 5.0
        latest = None
        while monotonic() < end:
            status = next(item for item in self.call("GET", "status") if item["service"] == "scheduler")
            assert status["state"] != "failed", status
            if status["checked_at"] and datetime.fromisoformat(status["checked_at"]) == target:
                latest = self.call("GET", f"market/updates/{security.market}/{security.code}")
                if not expect_update:
                    return latest
                if latest and datetime.fromisoformat(latest["observed_at"]) == target:
                    stamp = latest["stamp"]
                    if self.quote_override is not None or (
                        stamp is not None
                        and datetime.fromisoformat(stamp["received_at"]) == target
                        and stamp["sequence"] == self.sequence.get(security)
                    ):
                        return latest
            self.wake_scheduler()
            sleep(0.01)
        raise AssertionError(f"等待行情调度完成超时: {target.isoformat()}，最后更新为 {latest}")


def _buy_node(
    unit_ids: list[str], *, confirmation: str = "manual", priority: int = 1, price: str = "10", shares: int = 10000
) -> dict[str, Any]:
    return {
        "kind": "trade",
        "action": "buy",
        "unit_scope": "fixed",
        "unit_ids": unit_ids,
        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": shares, "unit": "shares"}},
        "rule": {
            "priority": priority,
            "pricing": {"mode": "value", "value": {"kind": "constant", "value": float(price), "unit": "yuan"}},
            "confirmation": confirmation,
        },
    }


def _sell_node(*, confirmation: str = "manual", priority: int = 1, price: str = "10") -> dict[str, Any]:
    return {
        "kind": "trade",
        "action": "sell",
        "unit_scope": "inherit",
        "unit_ids": [],
        "sizing": {"mode": "all", "value": None},
        "rule": {
            "priority": priority,
            "pricing": {"mode": "value", "value": {"kind": "constant", "value": float(price), "unit": "yuan"}},
            "confirmation": confirmation,
        },
    }


def _save_graph(
    scene: Scene,
    wid: str,
    rev: str,
    nodes: dict[str, Any],
    edges: list[tuple[str, str]],
    entries: dict[str, list[str]],
) -> dict[str, Any]:
    triggers = {eid: {"kind": "trigger", "name": eid, "schedule": {"mode": "manual"}} for eid in entries}
    all_nodes = {**triggers, **nodes}
    payload = {
        "nodes": [{"node_id": nid, "x": 0, "y": 0, "enabled": True, "config": cfg} for nid, cfg in all_nodes.items()],
        "edges": [
            {
                "edge_id": f"{eid}-{root}",
                "source_node_id": eid,
                "source_port_id": "start",
                "target_node_id": root,
                "target_port_id": "start",
                "kind": "start",
            }
            for eid, roots in entries.items()
            for root in roots
        ]
        + [
            {
                "edge_id": f"{src}-{dst}-{idx}",
                "source_node_id": src,
                "source_port_id": "out",
                "target_node_id": dst,
                "target_port_id": "in",
                "kind": "data",
            }
            for idx, (src, dst) in enumerate(edges, 1)
        ],
    }
    return scene.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev, "graph": payload})


def _create_sim_unit(
    scene: Scene,
    name: str,
    initial_cash: str = "100000",
    *,
    max_holdings: int = 1,
    fee_rule: dict[str, str] | None = None,
) -> dict[str, Any]:
    unit = scene.call(
        "POST",
        "units",
        {
            "environment": "simulated",
            "name": name,
            "max_holdings": max_holdings,
            "initial_cash": initial_cash,
        },
    )
    if fee_rule is not None:
        unit = scene.call("PUT", f"units/{unit['unit_id']}/fee-rule", fee_rule)
    return unit


def _d(value: str | int | Decimal) -> Decimal:
    return Decimal(str(value))


def _authorize(scene: Scene, wid: str, environment: str, authorized: bool) -> None:
    scene.call("PUT", f"workflows/{wid}/authorization", {"environment": environment, "authorized": authorized})


def _make_buy_workflow(scene: Scene, name: str, unit_ids: list[str], *, price: str) -> tuple[str, str]:
    wf = scene.call("POST", "workflows", {"name": name})
    saved = _save_graph(
        scene,
        wf["workflow_id"],
        wf["revision_id"],
        {
            "src": source("auction_long"),
            "buy": _buy_node(unit_ids, price=price, confirmation="manual"),
        },
        [("src", "buy")],
        {"entry": ["src"]},
    )
    wid = wf["workflow_id"]
    scene.call("POST", f"workflows/{wid}/resume")
    scene.call("POST", f"workflows/{wid}/entries/entry/resume")
    return wid, saved["revision_id"]


def _make_sell_workflow(scene: Scene, name: str, unit_ids: list[str], *, price: str) -> tuple[str, str]:
    wf = scene.call("POST", "workflows", {"name": name})
    saved = _save_graph(
        scene,
        wf["workflow_id"],
        wf["revision_id"],
        {
            "pos": {"kind": "positions", "unit_ids": unit_ids},
            "sell": _sell_node(price=price, confirmation="manual"),
        },
        [("pos", "sell")],
        {"entry": ["pos"]},
    )
    wid = wf["workflow_id"]
    scene.call("POST", f"workflows/{wid}/resume")
    scene.call("POST", f"workflows/{wid}/entries/entry/resume")
    return wid, saved["revision_id"]


def _match_sim_order(
    scene: _MatchingScene,
    security: Security,
    *,
    asks: tuple[BookLevel, ...] = (),
    bids: tuple[BookLevel, ...] = (),
) -> None:
    if asks:
        scene.asks[security] = asks
    if bids:
        scene.bids[security] = bids
    prev_seq = scene.sequence.get(security)
    scene.sequence[security] = (prev_seq if prev_seq is not None else 1) + 1
    scene.tick_market(security)


def test_overview_empty_returns_zero_counts_and_null_trade_ratios(tmp_path: Path) -> None:
    scene = _MatchingScene(tmp_path / "overview_empty")
    with scene.open_sim(plugin_available=False) as s:
        overview = s.call("GET", "overview")

        assert overview["counts"] == {
            "running_workflows": 0,
            "active_workflows": 0,
            "pending_plans": 0,
            "open_orders": 0,
            "anomalies": 0,
            "unknown_orders": 0,
            "evidence_orders": 0,
            "failed_runs": 0,
            "timed_out_runs": 0,
        }
        summary = overview["summary"]
        assert _d(summary["realized_pnl"]) == Decimal(0)
        assert _d(summary["unrealized_pnl"]) == Decimal(0)
        assert _d(summary["total_pnl"]) == Decimal(0)
        assert _d(summary["today_pnl"]) == Decimal(0)
        assert _d(summary["total_fees"]) == Decimal(0)
        assert summary["buy_count"] == 0
        assert summary["sell_count"] == 0
        assert summary["trade_count"] == 0
        assert summary["trade_win_rate"] is None
        assert summary["avg_trade_pnl"] is None
        assert summary["profit_factor"] is None
        assert summary["profit_loss_ratio"] is None
        assert summary["best_trade_pnl"] is None
        assert summary["worst_trade_pnl"] is None
        assert _d(summary["max_drawdown_amount"]) == Decimal(0)
        assert summary["max_drawdown"] is None
        assert summary["unrealized_return"] is None
        assert summary["position_ratio"] is None
        assert summary["total_return"] is None
        assert summary["fee_drag_ratio"] is None
        assert summary["max_win_streak"] == 0
        assert summary["max_loss_streak"] == 0
        assert summary["order_stats"]["count"] == 0
        assert summary["order_stats"]["win_rate"] is None
        assert summary["min_commission_ratio"] is None
        assert summary["open_holding_count"] == 0
        assert overview["equity_curve"] == []
        assert overview["distributions"]["monthly_pnl"] == []
        assert overview["execution_funnel"]["plan_count"] == 0
        assert overview["execution_funnel"]["any_filled_order_count"] == 0
        assert overview["execution_funnel"]["fill_rate"] is None
        assert overview["execution_funnel"]["order_fill_rate"] is None
        assert overview["detail_totals"] == {
            "open_positions": 0,
            "buy_records": 0,
            "closed_trades": 0,
            "units": 0,
            "workflows": 0,
            "nodes": 0,
            "securities": 0,
            "boards": 0,
        }
        assert overview["environment"] is None
        assert overview["range"] == "all"

        for sub in ("overview/positions", "overview/buys", "overview/closed-trades", "overview/attributions"):
            page = s.call("GET", sub)
            assert page["items"] == []
            assert page["total"] == 0


def test_overview_phase1_phase2_analytics_attributions_funnel_and_pagination(tmp_path: Path) -> None:
    scene = _MatchingScene(tmp_path / "overview_analytics_sim")
    fee_rule = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
        "etf_commission_rate": "0.00025",
        "etf_minimum_commission": "5",
    }
    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "模拟分析仓", initial_cash="10000", max_holdings=3, fee_rule=fee_rule)
        uid = unit["unit_id"]

        w_buy, rev_buy = _make_buy_workflow(s, "买入流程", [uid], price="10.00")
        w_sell_win, rev_sell_win = _make_sell_workflow(s, "止盈流程", [uid], price="11.00")
        w_sell_loss, rev_sell_loss = _make_sell_workflow(s, "止损流程", [uid], price="9.20")
        for wid in (w_buy, w_sell_win, w_sell_loss):
            _authorize(s, wid, "simulated", True)

        s.auction_codes = ["000001"]
        s.last_price[STOCK] = Decimal("10.00")
        run_b1 = s.run(w_buy, rev_buy)
        (batch_b1,) = s.call("GET", f"batches?run_id={run_b1}")["items"]
        (plan_b1,) = s.call("GET", f"plans?batch_id={batch_b1['batch_id']}")["items"]
        b1_shares = int(plan_b1["shares"])
        buy_o1 = s.call("POST", f"plans/{plan_b1['plan_id']}/confirm")
        _match_sim_order(s, STOCK, asks=(BookLevel(1, Decimal("9.98"), Decimal(10000)),))
        buy_o1_done = s.call("GET", f"orders/{buy_o1['order_id']}")
        assert buy_o1_done["reconciliation"] == "reconciled"
        b1_cost = _d(buy_o1_done["filled_amount"]) + _d(buy_o1_done["calculated_fee"])

        unit_now = s.call("GET", "units")["items"][0]
        s.call("POST", f"units/{uid}/adjustments", {"cycle_id": unit_now["cycle_id"], "amount": "50000.00"})

        s.clock.at += timedelta(seconds=10)
        s.last_price[STOCK] = Decimal("10.60")
        expected_open_unreal = Decimal("10.60") * b1_shares - b1_cost
        open_ov = s.call("GET", "overview")
        assert open_ov["summary"]["buy_count"] == 1
        assert open_ov["summary"]["sell_count"] == 0
        assert open_ov["summary"]["trade_win_rate"] is None
        assert _d(open_ov["summary"]["unrealized_pnl"]) == expected_open_unreal
        assert Decimal(0) < _d(open_ov["summary"]["unrealized_return"]) < Decimal(1)
        assert _d(open_ov["summary"]["today_pnl"]) == expected_open_unreal
        assert Decimal(0) < _d(open_ov["summary"]["position_ratio"]) <= Decimal(1)
        assert open_ov["summary"]["occupied_holding_quota"] == 1
        assert open_ov["summary"]["max_holding_quota"] == 3
        assert _d(open_ov["summary"]["quota_utilization"]) == Decimal("0.3333")
        assert _d(open_ov["summary"]["top3_concentration"]) == Decimal("1.0000")
        assert open_ov["summary"]["total_return"] is not None
        assert Decimal(0) < _d(open_ov["summary"]["total_return"]) < Decimal(1)
        assert open_ov["detail_totals"]["open_positions"] == 1
        assert open_ov["detail_totals"]["buy_records"] == 1

        pos_page = s.call("GET", "overview/positions?offset=0&limit=10")
        assert pos_page["total"] == 1
        assert pos_page["items"][0]["security"]["code"] == "000001"
        assert pos_page["items"][0]["board"] == "深市主板"
        assert _d(pos_page["items"][0]["change_rate"]) == Decimal("0.0600")
        assert _d(pos_page["items"][0]["position_weight"]) == Decimal("1.0000")
        assert Decimal(0) < _d(pos_page["items"][0]["unrealized_return"]) < Decimal(1)
        assert _d(pos_page["items"][0]["today_pnl"]) == expected_open_unreal
        assert pos_page["items"][0]["workflow_id"] == w_buy

        buys_page = s.call("GET", "overview/buys?offset=0&limit=10")
        assert buys_page["total"] == 1
        assert buys_page["items"][0]["status"] == "open"
        assert _d(buys_page["items"][0]["total_pnl"]) == expected_open_unreal
        assert Decimal(0) < _d(buys_page["items"][0]["return_rate"]) < Decimal(1)

        s.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
        s.last_price[STOCK] = Decimal("11.00")
        run_s1 = s.run(w_sell_win, rev_sell_win)
        (batch_s1,) = s.call("GET", f"batches?run_id={run_s1}")["items"]
        (plan_s1,) = s.call("GET", f"plans?batch_id={batch_s1['batch_id']}")["items"]
        sell_o1 = s.call("POST", f"plans/{plan_s1['plan_id']}/confirm")
        _match_sim_order(s, STOCK, bids=(BookLevel(1, Decimal("11.00"), Decimal(10000)),))
        sell_o1_done = s.call("GET", f"orders/{sell_o1['order_id']}")
        assert sell_o1_done["reconciliation"] == "reconciled"
        win_pnl = _d(sell_o1_done["filled_amount"]) - _d(sell_o1_done["calculated_fee"]) - b1_cost
        assert win_pnl > Decimal(0)

        s.clock.at += timedelta(seconds=10)
        s.auction_codes = ["600001"]
        s.last_price[STOCK2] = Decimal("10.00")
        run_b2 = s.run(w_buy, rev_buy)
        (batch_b2,) = s.call("GET", f"batches?run_id={run_b2}")["items"]
        (plan_b2,) = s.call("GET", f"plans?batch_id={batch_b2['batch_id']}")["items"]
        buy_o2 = s.call("POST", f"plans/{plan_b2['plan_id']}/confirm")
        _match_sim_order(s, STOCK2, asks=(BookLevel(1, Decimal("10.00"), Decimal(10000)),))
        assert s.call("GET", f"orders/{buy_o2['order_id']}")["reconciliation"] == "reconciled"

        s.clock.at = datetime(2026, 11, 24, 10, 0, tzinfo=BEIJING)
        s.last_price[STOCK2] = Decimal("9.20")
        run_s2 = s.run(w_sell_loss, rev_sell_loss)
        (batch_s2,) = s.call("GET", f"batches?run_id={run_s2}")["items"]
        (plan_s2,) = s.call("GET", f"plans?batch_id={batch_s2['batch_id']}")["items"]
        sell_o2 = s.call("POST", f"plans/{plan_s2['plan_id']}/confirm")
        _match_sim_order(s, STOCK2, bids=(BookLevel(1, Decimal("9.20"), Decimal(10000)),))
        assert s.call("GET", f"orders/{sell_o2['order_id']}")["reconciliation"] == "reconciled"

        s.clock.at += timedelta(seconds=10)
        s.auction_codes = ["300001"]
        s.last_price[STOCK3] = Decimal("10.00")
        run_b3 = s.run(w_buy, rev_buy)
        (batch_b3,) = s.call("GET", f"batches?run_id={run_b3}")["items"]
        (plan_b3,) = s.call("GET", f"plans?batch_id={batch_b3['batch_id']}")["items"]
        s.call("POST", f"plans/{plan_b3['plan_id']}/cancel")

        final_ov = s.call("GET", "overview")
        summary = final_ov["summary"]
        assert summary["buy_count"] == 2
        assert summary["sell_count"] == 2
        assert summary["trade_count"] == 4
        assert summary["win_count"] == 1
        assert summary["loss_count"] == 1
        assert _d(summary["trade_win_rate"]) == Decimal("0.5000")
        assert _d(summary["best_trade_pnl"]) == win_pnl
        assert _d(summary["worst_trade_pnl"]) < Decimal(0)
        assert _d(summary["profit_factor"]) > Decimal(0)
        assert _d(summary["profit_loss_ratio"]) > Decimal(0)
        assert Decimal(0) < _d(summary["avg_win_return"]) < Decimal(1)
        assert Decimal(-1) < _d(summary["avg_loss_return"]) < Decimal(0)
        assert _d(summary["max_drawdown_amount"]) == abs(_d(summary["worst_trade_pnl"]))
        assert summary["max_drawdown"] is not None
        assert Decimal(0) < _d(summary["max_drawdown"]) < Decimal(1)
        assert summary["max_drawdown_days"] == 1
        assert summary["max_win_streak"] == 1
        assert summary["max_loss_streak"] == 1
        assert summary["current_streak"] == -1
        assert _d(summary["avg_holding_days"]) == Decimal("2.0")
        assert _d(summary["avg_holding_trading_days"]) == Decimal("1.0")
        assert _d(summary["unrealized_pnl"]) == Decimal(0)
        assert _d(summary["total_pnl"]) == _d(summary["realized_pnl"])
        assert summary["fee_drag_ratio"] is not None
        assert Decimal(0) < _d(summary["fee_drag_ratio"]) < Decimal(1)
        assert Decimal(0) < _d(summary["min_commission_ratio"]) <= Decimal(1)
        assert summary["fee_turnover_bps"] is not None

        curve = final_ov["equity_curve"]
        assert [c["trading_date"] for c in curve] == ["2026-11-20", "2026-11-23", "2026-11-24"]
        assert _d(curve[1]["cumulative_pnl"]) == win_pnl
        assert Decimal(0) < _d(curve[1]["cumulative_return"]) < Decimal(1)
        assert _d(curve[2]["cumulative_pnl"]) == _d(summary["realized_pnl"])
        assert _d(curve[2]["drawdown_amount"]) == _d(summary["max_drawdown_amount"])
        assert curve[2]["drawdown_ratio"] is not None
        assert Decimal(0) < _d(curve[2]["drawdown_ratio"]) < Decimal(1)

        dists = final_ov["distributions"]
        assert sum(b["count"] for b in dists["return_buckets"]) == 2
        assert sum(b["count"] for b in dists["holding_days_buckets"]) == 2
        assert sum(b["count"] for b in dists["session_buckets"]) == 2
        assert sum(b["count"] for b in dists["weekday_buckets"]) == 2
        assert all(
            Decimal(0) <= _d(b["win_rate"]) <= Decimal(1) for b in dists["return_buckets"] if b["win_rate"] is not None
        )
        assert len(dists["monthly_pnl"]) == 1
        assert dists["monthly_pnl"][0]["month"] == "2026-11"
        assert _d(dists["monthly_pnl"][0]["win_rate"]) == Decimal("0.5000")

        funnel = final_ov["execution_funnel"]
        assert funnel["intent_count"] == 5
        assert funnel["plan_count"] == 5
        assert funnel["cancelled_plan_count"] == 1
        assert funnel["submitted_order_count"] == 4
        assert funnel["filled_order_count"] == 4
        assert _d(funnel["fill_rate"]) == Decimal("1.0000")
        assert funnel["slippage_sample_count"] == 4
        assert _d(funnel["buy_slippage_bps"]) < Decimal(0)
        assert any(
            c["mode"] == "manual" and c["plan_count"] == 5 and _d(c["win_rate"]) == Decimal("0.5000")
            for c in funnel["confirmation_stats"]
        )

        buys_p1 = s.call("GET", "overview/buys?offset=0&limit=1")
        buys_p2 = s.call("GET", "overview/buys?offset=1&limit=1")
        assert buys_p1["total"] == 2 and len(buys_p1["items"]) == 1
        assert buys_p2["total"] == 2 and len(buys_p2["items"]) == 1
        assert buys_p1["items"][0]["fill_id"] != buys_p2["items"][0]["fill_id"]

        closed_best = s.call("GET", "overview/closed-trades?sort=realized_pnl&order=desc&offset=0&limit=1")
        closed_worst = s.call("GET", "overview/closed-trades?sort=realized_pnl&order=asc&offset=0&limit=1")
        assert closed_best["total"] == 2
        assert _d(closed_best["items"][0]["realized_pnl"]) == win_pnl
        assert Decimal(0) < _d(closed_best["items"][0]["return_rate"]) < Decimal(1)
        assert closed_best["items"][0]["buy_workflow_id"] == w_buy
        assert closed_best["items"][0]["sell_workflow_id"] == w_sell_win
        assert _d(closed_worst["items"][0]["realized_pnl"]) == _d(summary["worst_trade_pnl"])
        assert Decimal(-1) < _d(closed_worst["items"][0]["return_rate"]) < Decimal(0)
        assert s.http.get("overview/closed-trades?sort=best").status_code == 422
        assert s.http.get("overview/closed-trades?sort=worst").status_code == 422

        closed_search = s.call("GET", "overview/closed-trades?search=600001")
        assert closed_search["total"] == 1
        assert closed_search["items"][0]["security"]["code"] == "600001"

        attr_units = s.call("GET", "overview/attributions?dimension=unit")
        assert attr_units["total"] == 1
        assert _d(attr_units["items"][0]["win_rate"]) == Decimal("0.5000")
        assert Decimal(-1) < _d(attr_units["items"][0]["avg_return"]) < Decimal(1)

        attr_wf = s.call("GET", "overview/attributions?dimension=workflow")
        assert attr_wf["total"] == 3
        wf_by_id = {r["workflow_id"]: r for r in attr_wf["items"]}
        assert _d(wf_by_id[w_sell_win]["realized_pnl"]) == win_pnl
        assert _d(wf_by_id[w_sell_loss]["realized_pnl"]) < Decimal(0)

        attr_nodes = s.call("GET", "overview/attributions?dimension=node")
        assert attr_nodes["total"] == 3

        attr_boards = s.call("GET", "overview/attributions?dimension=board")
        assert attr_boards["total"] == 2
        board_labels = {r["label"] for r in attr_boards["items"]}
        assert board_labels == {"沪市主板", "深市主板"}

        attr_sec = s.call("GET", "overview/attributions?dimension=security&offset=0&limit=1")
        assert attr_sec["total"] == 2 and len(attr_sec["items"]) == 1

        wf_filtered = s.call("GET", f"overview?workflow_id={w_sell_win}")
        assert wf_filtered["summary"]["sell_count"] == 1
        assert _d(wf_filtered["summary"]["realized_pnl"]) == win_pnl

        day_filtered = s.call("GET", "overview?trading_date=2026-11-23")
        assert day_filtered["summary"]["sell_count"] == 1
        assert _d(day_filtered["summary"]["realized_pnl"]) == win_pnl

        s.call("POST", f"units/{uid}/reset", {"cycle_id": unit_now["cycle_id"], "initial_cash": "10000.00"})
        reset_ov = s.call("GET", "overview")
        assert reset_ov["summary"]["trade_count"] == 0
        assert reset_ov["summary"]["order_stats"]["count"] == 0
        assert reset_ov["summary"]["min_commission_ratio"] is None
        assert reset_ov["execution_funnel"]["order_fill_rate"] is None
        assert _d(reset_ov["summary"]["realized_pnl"]) == Decimal(0)
        assert reset_ov["detail_totals"]["closed_trades"] == 0
        assert reset_ov["detail_totals"]["buy_records"] == 0
        assert s.call("GET", "overview/closed-trades")["total"] == 0
        assert s.call("GET", "overview/buys")["total"] == 0


def test_overview_keeps_partial_fills_and_aggregates_order_pnl_fees_and_execution(tmp_path: Path) -> None:
    scene = _MatchingScene(tmp_path / "overview_partial_fills")
    with scene.open_sim() as s:
        unit = _create_sim_unit(s, "分笔成交", initial_cash="30010")
        buy = _make_buy_workflow(s, "买入", [unit["unit_id"]], price="10.00")
        sell = _make_sell_workflow(s, "分笔卖出", [unit["unit_id"]], price="9.20")

        def submit(workflow: tuple[str, str]) -> str:
            _authorize(s, workflow[0], "simulated", True)
            run_id = s.run(*workflow)
            (batch,) = s.call("GET", f"batches?run_id={run_id}")["items"]
            (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
            assert plan["shares"] == 3000
            return s.call("POST", f"plans/{plan['plan_id']}/confirm")["order_id"]

        buy_id = submit(buy)
        _match_sim_order(s, STOCK, asks=(BookLevel(1, Decimal("10.00"), Decimal(3000)),))
        assert s.call("GET", f"orders/{buy_id}")["filled_shares"] == 3000

        s.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
        s.bids[STOCK] = (BookLevel(1, Decimal("9.00"), Decimal(3000)),)
        sell_id = submit(sell)
        unfilled = s.call("GET", "overview")["execution_funnel"]
        assert unfilled["submitted_order_count"] == 2
        assert unfilled["any_filled_order_count"] == 1
        assert unfilled["unfilled_count"] == 1
        assert _d(unfilled["order_fill_rate"]) == Decimal("0.5000")

        _match_sim_order(s, STOCK, bids=(BookLevel(1, Decimal("11.00"), Decimal(1000)),))
        assert s.call("GET", f"orders/{sell_id}")["filled_shares"] == 1000
        partial = s.call("GET", "overview")
        funnel = partial["execution_funnel"]
        assert funnel["filled_order_count"] == 1
        assert funnel["any_filled_order_count"] == 2
        assert funnel["partial_count"] == funnel["fully_filled_count"] == 1
        assert funnel["unfilled_count"] == 0
        assert _d(funnel["mean_completion_rate"]) == Decimal("0.6667")
        assert _d(funnel["fill_rate"]) == Decimal("0.6667")
        assert _d(funnel["order_fill_rate"]) == Decimal("1.0000")
        assert _d(partial["summary"]["min_commission_ratio"]) == Decimal("0.5000")

        _match_sim_order(s, STOCK, bids=(BookLevel(1, Decimal("9.20"), Decimal(2000)),))
        assert s.call("GET", f"orders/{sell_id}")["filled_shares"] == 3000
        overview = s.call("GET", "overview")
        summary = overview["summary"]
        assert summary["sell_count"] == 2
        assert summary["win_count"] == summary["loss_count"] == 1
        assert _d(summary["trade_win_rate"]) == Decimal("0.5000")
        assert _d(summary["min_commission_ratio"]) == Decimal("0.0000")
        assert _d(summary["total_turnover"]) == Decimal("59400.00")
        orders = summary["order_stats"]
        assert orders["count"] == orders["loss_count"] == orders["max_loss_streak"] == 1
        assert orders["win_count"] == orders["max_win_streak"] == 0
        assert _d(orders["win_rate"]) == Decimal("0.0000")
        assert _d(orders["realized_pnl"]) == _d(summary["realized_pnl"]) == _d(orders["avg_pnl"]) < 0
        assert sum(bucket["count"] for bucket in overview["distributions"]["return_buckets"]) == 2
        (month,) = overview["distributions"]["monthly_pnl"]
        assert month["sell_count"] == 2
        assert _d(month["realized_pnl"]) == _d(summary["realized_pnl"])
        trades = s.call("GET", "overview/closed-trades")["items"]
        assert [trade["order_id"] for trade in trades] == [sell_id, sell_id]
        assert sum(_d(trade["cost"]) for trade in trades) == Decimal("30007.80")


def test_overview_range_environment_filters_and_missing_quotes_honest_unknown(tmp_path: Path) -> None:
    scene = _MatchingScene(tmp_path / "overview_filters_and_unknown")
    with scene.open(plugin_available=True) as s:
        sim_uid = _create_sim_unit(s, "模拟过滤仓", initial_cash="10000", max_holdings=2)["unit_id"]
        live_uid = s.call(
            "POST",
            "units",
            {"environment": "live", "name": "实盘过滤仓", "max_holdings": 3},
        )["unit_id"]

        w_sim, rev_sim = _make_buy_workflow(s, "模拟买入", [sim_uid], price="10.00")
        _authorize(s, w_sim, "simulated", True)
        scene.auction_codes = ["000001"]
        scene.last_price[STOCK] = Decimal("10.00")
        run_id = s.run(w_sim, rev_sim)
        (batch,) = s.call("GET", f"batches?run_id={run_id}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        _match_sim_order(scene, STOCK, asks=(BookLevel(1, Decimal("10.00"), Decimal(1000)),))
        assert s.call("GET", f"orders/{order['order_id']}")["reconciliation"] == "reconciled"

        s.clock.at = datetime(2026, 12, 10, 10, 0, tzinfo=BEIJING)
        scene.last_price[STOCK] = Decimal("10.80")
        ov_7d = s.call("GET", "overview?range=7d")
        ov_30d = s.call("GET", "overview?range=30d")
        ov_live = s.call("GET", "overview?environment=live")
        ov_sim = s.call("GET", "overview?environment=simulated")

        assert ov_7d["range"] == "7d"
        assert ov_7d["summary"]["buy_count"] == 0
        assert ov_7d["detail_totals"]["buy_records"] == 0
        assert ov_7d["summary"]["open_holding_count"] == 1
        assert _d(ov_7d["summary"]["unrealized_pnl"]) > Decimal(0)

        assert ov_30d["summary"]["buy_count"] == 1
        assert ov_30d["detail_totals"]["buy_records"] == 1
        assert ov_live["environment"] == "live"
        assert ov_live["detail_totals"]["units"] == 1
        live_units = s.call("GET", "overview/attributions?dimension=unit&environment=live")
        assert live_units["total"] == 1 and live_units["items"][0]["unit_id"] == live_uid
        assert ov_live["summary"]["buy_count"] == 0
        assert ov_sim["environment"] == "simulated"
        sim_units = s.call("GET", "overview/attributions?dimension=unit&environment=simulated")
        assert sim_units["total"] == 1 and sim_units["items"][0]["unit_id"] == sim_uid

        def missing_prev_close(sec: Security, deadline: datetime) -> Quote:
            del deadline
            now = s.clock.now()
            st = Stamp(uuid4().hex, now, None, date(2026, 12, 11), "offline_market")
            return Quote(
                security=sec,
                stamp=st,
                last=Decimal("10.80"),
                open=Decimal("10.50"),
                previous_close=None,
                change_rate=None,
                bids=(),
                asks=(),
                book_stamp=st,
                high=None,
                volume_shares=Decimal(1000),
                amount=Decimal(10000),
                low=None,
                problems=(),
            )

        s.clock.at = datetime(2026, 12, 11, 10, 0, tzinfo=BEIJING)
        scene.quote_override = missing_prev_close
        no_prev_ov = s.call("GET", "overview")
        assert no_prev_ov["summary"]["unrealized_pnl"] is not None
        assert no_prev_ov["summary"]["today_pnl"] is None
        assert no_prev_ov["summary"]["today_pnl_reason"]

        def missing_last(sec: Security, deadline: datetime) -> Quote:
            del deadline
            now = s.clock.now()
            st = Stamp(uuid4().hex, now, None, date(2026, 12, 11), "offline_market")
            return Quote(
                security=sec,
                stamp=st,
                last=None,
                open=Decimal("10.00"),
                previous_close=Decimal("10.00"),
                change_rate=None,
                bids=(),
                asks=(),
                book_stamp=st,
                high=None,
                volume_shares=Decimal(1000),
                amount=Decimal(10000),
                low=None,
                problems=(),
            )

        s.clock.at += timedelta(seconds=10)
        scene.quote_override = missing_last
        missing_ov = s.call("GET", "overview")
        assert missing_ov["summary"]["unrealized_pnl"] is None
        assert missing_ov["summary"]["total_pnl"] is None
        assert missing_ov["summary"]["today_pnl"] is None
        assert missing_ov["summary"]["open_market_value"] is None
        assert missing_ov["summary"]["total_equity"] is None
        assert missing_ov["summary"]["valuation_reason"]
        missing_buys = s.call("GET", "overview/buys")
        assert missing_buys["items"][0]["unrealized_pnl"] is None
        assert missing_buys["items"][0]["total_pnl"] is None
        assert missing_buys["items"][0]["valuation_reason"]


def test_overview_makes_zero_terminal_calls_and_counts_anomalies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = _MatchingScene(tmp_path / "overview_zero_terminal")
    checking = Event()
    release = Event()
    identity = scene.window.identity

    def wait_for_overview() -> str:
        checking.set()
        assert release.wait(timeout=10)
        return identity()

    with (
        patch.object(scene.window, "identity", side_effect=wait_for_overview) as checks,
        scene.open(plugin_available=True) as s,
    ):
        try:
            assert checking.wait(timeout=5)
            initial = s.call("GET", "overview")
            assert initial["counts"]["anomalies"] == 0
            assert checks.call_count == 1
        finally:
            release.set()

        wf = s.call("POST", "workflows", {"name": "失败轮次验证"})
        wid = wf["workflow_id"]
        saved = _save_graph(
            s,
            wid,
            wf["revision_id"],
            {"src": source("auction_long")},
            [],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")

        def fail_source(*args: object, **kwargs: object) -> object:
            del args, kwargs
            raise RuntimeError("来源接口故障")

        monkeypatch.setattr(s, "source", fail_source)
        rid = s.call("POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        s.wait_run(rid, expected_status="failed")

        overview = s.call("GET", "overview")
        pending = s.call("GET", "pending")
        assert overview["counts"]["failed_runs"] == pending["counts"]["failed_runs"] >= 1
        assert overview["counts"]["anomalies"] == (
            pending["counts"]["unknown_orders"]
            + pending["counts"]["evidence_orders"]
            + pending["counts"]["failed_runs"]
            + pending["counts"]["timed_out_runs"]
        )


def test_overview_snapshot_cache_shares_base_fifo_replay_and_coalesces_concurrent_requests(tmp_path: Path) -> None:
    cache = valuation_mod.OverviewSnapshotCache(base_capacity=4, view_capacity=8)
    started = Event()
    release = Event()
    unit_loads = 0
    key: valuation_mod.OverviewBaseKey = ((("account", 1), ("orders", 0), ("workflows", 0)), None, None)

    def load_once() -> tuple[valuation_mod.OverviewFifoBase, valuation_mod.OverviewBaseKey]:
        nonlocal unit_loads
        unit_loads += 1
        started.set()
        assert release.wait(timeout=5)
        base = valuation_mod.build_fifo_base(
            units=(),
            postings=(),
            active_lots=(),
            sell_reserved_by_pos={},
            cycle_baselines={},
            batch_workflows={},
            workflow_names={},
            node_names={},
            sim_times={},
            live_times={},
            held_days_fn=None,
        )
        return base, key

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(cache.get_or_load_base, key, load_once)
        assert started.wait(timeout=5)
        f2 = pool.submit(cache.get_or_load_base, key, load_once)
        release.set()
        assert f1.result(timeout=5) is f2.result(timeout=5)
    assert unit_loads == 1

    scene = _MatchingScene(tmp_path / "overview_cache_reuse")
    with scene.open_sim(plugin_available=False) as s:
        s.advance(s.clock.now())
        _create_sim_unit(s, "缓存共享单元", initial_cash="100000")

        replay_calls = 0
        original_replay = valuation_mod._replay_fifo

        def counting_replay(*args: Any, **kwargs: Any) -> Any:
            nonlocal replay_calls
            replay_calls += 1
            return original_replay(*args, **kwargs)

        with patch.object(valuation_mod, "_replay_fifo", side_effect=counting_replay):
            ov = s.call("GET", "overview?range=30d")
            pos = s.call("GET", "overview/positions")
            assert ov["range"] == "30d"
            assert pos["total"] == 0
            assert replay_calls == 1

            s.call("GET", "overview?range=7d")
            s.call("GET", "overview/buys?range=90d")
            s.call("GET", "overview/closed-trades?range=all")
            s.call("GET", "overview/attributions?range=30d")
            assert replay_calls == 1

            _create_sim_unit(s, "新单元触发版本变更", initial_cash="50000")
            s.call("GET", "overview?range=30d")
            assert replay_calls == 2


def test_overview_board_attribution_separates_exchange_traded_etfs_from_stock_boards(tmp_path: Path) -> None:
    sh_etf = Security("SH", "510300")
    star_etf_588 = Security("SH", "588000")
    star_etf_589 = Security("SH", "589000")
    sz_etf_159 = Security("SZ", "159915")
    sz_etf_158 = Security("SZ", "158000")
    star_stock = Security("SH", "688001")

    etfs = (sh_etf, star_etf_588, star_etf_589, sz_etf_159, sz_etf_158)
    stocks = (STOCK, STOCK2, STOCK3, star_stock)

    scene = _MatchingScene(tmp_path / "overview_etf_boards")
    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "混排归因仓", initial_cash="100000", max_holdings=10)
        uid = unit["unit_id"]

        for sec in etfs:
            s.last_price[sec] = Decimal("10.230")
            s.upper_limit[sec] = Decimal("11.000")
            s.lower_limit[sec] = Decimal("9.000")
            s.bids[sec] = (BookLevel(1, Decimal("10.229"), Decimal(10000)),)
            s.asks[sec] = (BookLevel(1, Decimal("10.300"), Decimal(10000)),)
            s.sequence[sec] = 1
        for sec in stocks:
            s.last_price[sec] = Decimal("10.00")
            s.upper_limit[sec] = Decimal("11.00")
            s.lower_limit[sec] = Decimal("9.00")
            s.asks[sec] = (BookLevel(1, Decimal("10.05"), Decimal(10000)),)
            s.sequence[sec] = 1

        for wf_name, secs, price in (
            ("买入ETF流程", etfs, "10.230"),
            ("买入股票流程", stocks, "10.00"),
        ):
            wf = s.call("POST", "workflows", {"name": wf_name})
            saved = _save_graph(
                s,
                wf["workflow_id"],
                wf["revision_id"],
                {
                    "sec": {
                        "kind": "securities",
                        "securities": [{"market": sec.market, "code": sec.code} for sec in secs],
                    },
                    "buy": _buy_node([uid], price=price, shares=200, confirmation="manual"),
                },
                [("sec", "buy")],
                {"entry": ["sec"]},
            )
            wid = wf["workflow_id"]
            s.call("POST", f"workflows/{wid}/resume")
            s.call("POST", f"workflows/{wid}/entries/entry/resume")
            _authorize(s, wid, "simulated", True)

            run_id = s.run(wid, saved["revision_id"])
            (batch,) = s.call("GET", f"batches?run_id={run_id}")["items"]
            plans = s.call("GET", f"plans?batch_id={batch['batch_id']}&limit=20")["items"]
            assert len(plans) == len(secs)
            for plan in plans:
                sec_info = plan["position"]["security"]
                sec = Security(sec_info["market"], sec_info["code"])
                order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
                _match_sim_order(s, sec, asks=(BookLevel(1, Decimal(price), Decimal(10000)),))
                order_state = s.call("GET", f"orders/{order['order_id']}")
                assert order_state["reconciliation"] == "reconciled", order_state

        overview = s.call("GET", "overview")
        assert overview["detail_totals"]["boards"] == 7

        positions = s.call("GET", "overview/positions?offset=0&limit=20")
        assert positions["total"] == 9
        pos_board = {item["security"]["code"]: item["board"] for item in positions["items"]}
        assert pos_board == {
            "510300": "沪市 ETF",
            "588000": "科创 ETF",
            "589000": "科创 ETF",
            "159915": "深市 ETF",
            "158000": "深市 ETF",
            "000001": "深市主板",
            "600001": "沪市主板",
            "300001": "创业板",
            "688001": "科创板",
        }

        buys = s.call("GET", "overview/buys?offset=0&limit=20")
        buy_board = {item["security"]["code"]: item["board"] for item in buys["items"]}
        assert buy_board == pos_board

        attr_boards = s.call("GET", "overview/attributions?dimension=board&offset=0&limit=20")
        assert attr_boards["total"] == 7
        board_rows = {
            row["key"]: (row["label"], row["sublabel"], row["open_positions"]) for row in attr_boards["items"]
        }
        assert board_rows == {
            "sh_etf": ("沪市 ETF", "±10% 涨跌幅", 1),
            "star_etf": ("科创 ETF", "±20% 涨跌幅", 2),
            "sz_etf": ("深市 ETF", "±10%/±20% 涨跌幅", 2),
            "sh_main": ("沪市主板", "±10% 涨跌幅", 1),
            "sz_main": ("深市主板", "±10% 涨跌幅", 1),
            "chinext": ("创业板", "±20% 涨跌幅", 1),
            "star": ("科创板", "±20% 涨跌幅", 1),
        }

        attr_sec = s.call("GET", "overview/attributions?dimension=security&offset=0&limit=20")
        sec_sublabels = {row["security"]["code"]: row["sublabel"] for row in attr_sec["items"]}
        assert sec_sublabels == pos_board


def test_overview_quote_fetch_provides_cold_start_budget() -> None:
    from unittest.mock import create_autospec

    from tradedag.http.routes.overview import _fetch_quotes
    from tradedag.market.models import MarketData

    now = datetime(2026, 11, 20, 14, 57, 30, tzinfo=BEIJING)
    etf = Security("SH", "511360")
    recorded: list[datetime] = []
    market = create_autospec(MarketData, instance=True)

    def quote_many(
        securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote]:
        assert securities == (etf,)
        assert fields == ("last", "previous_close", "change_rate")
        recorded.append(deadline)
        stamp = Stamp("s1", now, None, now.date(), "offline_market")
        return {
            etf: Quote(
                security=etf,
                stamp=stamp,
                last=Decimal("100.123"),
                open=Decimal("100.100"),
                previous_close=Decimal("100.100"),
                change_rate=Decimal("0.00023"),
                bids=(),
                asks=(),
                book_stamp=None,
                high=Decimal("100.150"),
                low=Decimal("100.050"),
                volume_shares=Decimal(1000),
                amount=Decimal(100123),
                problems=(),
            )
        }

    market.quote_many.side_effect = quote_many
    quotes, error = _fetch_quotes(market, (etf,), now)
    assert error is None
    assert etf in quotes
    assert len(recorded) == 1
    assert recorded[0] - now >= timedelta(seconds=10)
