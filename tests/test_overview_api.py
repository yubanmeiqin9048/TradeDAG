"""
通过工作台公开 HTTP 接口、可控时钟与内存替身验证总览交易数据分析看板接口：
绩效 KPI、收益曲线与回撤、每笔平仓收益、历史买入归因收益、环境/时间范围筛选、行情缺失未知语义与零终端调用。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from contracts.common import Security
from contracts.data import BookLevel, Quote, Stamp
from tests.test_mixed_workflows import _save_graph, buy_node, sell_node
from tests.test_simulated_matching import STOCK, MatchingScene, _create_sim_unit
from tests.test_trading_journeys import source

BEIJING = timezone(timedelta(hours=8))
STOCK2 = Security("SH", "600001")


def _d(value: str | int | Decimal) -> Decimal:
    return Decimal(str(value))


def _authorize(scene: MatchingScene, wid: str, environment: str, authorized: bool) -> None:
    scene.call("PUT", f"workflows/{wid}/authorization", {"environment": environment, "authorized": authorized})


def _make_buy_workflow(scene: MatchingScene, name: str, unit_ids: list[str], *, price: str) -> tuple[str, str]:
    wf = scene.call("POST", "workflows", {"name": name})
    saved = _save_graph(
        scene,
        wf["workflow_id"],
        wf["revision_id"],
        {
            "src": source("auction_long"),
            "buy": buy_node(unit_ids, price=price, confirmation="manual"),
        },
        [("src", "buy")],
        {"entry": ["src"]},
    )
    wid = wf["workflow_id"]
    scene.call("POST", f"workflows/{wid}/resume")
    scene.call("POST", f"workflows/{wid}/entries/entry/resume")
    return wid, saved["revision_id"]


def _make_sell_workflow(scene: MatchingScene, name: str, unit_ids: list[str], *, price: str) -> tuple[str, str]:
    wf = scene.call("POST", "workflows", {"name": name})
    saved = _save_graph(
        scene,
        wf["workflow_id"],
        wf["revision_id"],
        {
            "pos": {"kind": "positions", "unit_ids": unit_ids},
            "sell": sell_node(price=price, confirmation="manual"),
        },
        [("pos", "sell")],
        {"entry": ["pos"]},
    )
    wid = wf["workflow_id"]
    scene.call("POST", f"workflows/{wid}/resume")
    scene.call("POST", f"workflows/{wid}/entries/entry/resume")
    return wid, saved["revision_id"]


def _match_sim_order(
    scene: MatchingScene,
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
    """
    空数据时，工作脉搏统计与成交笔数均为 0，无平仓样本的胜率/每笔均收益/盈亏比为空，且零终端调用。
    """
    scene = MatchingScene(tmp_path / "overview_empty")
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
        assert _d(summary["total_fees"]) == Decimal(0)
        assert summary["buy_count"] == 0
        assert summary["sell_count"] == 0
        assert summary["trade_count"] == 0
        assert summary["win_rate_pct"] is None
        assert summary["avg_trade_pnl"] is None
        assert summary["profit_factor"] is None
        assert summary["best_trade_pnl"] is None
        assert summary["worst_trade_pnl"] is None
        assert _d(summary["max_drawdown"]) == Decimal(0)
        assert summary["open_holding_count"] == 0
        assert overview["equity_curve"] == []
        assert overview["closed_trades"] == []
        assert overview["buy_records"] == []
        assert overview["unit_stats"] == []
        assert overview["security_stats"] == []
        assert overview["environment"] is None
        assert overview["range"] == "all"


def test_overview_tracks_closed_trades_buy_attribution_equity_curve_drawdown_and_reset(tmp_path: Path) -> None:
    """
    两笔完整闭环交易（1 笔盈利平仓 + 1 笔亏损平仓）后重置模拟周期：
    验证每笔平仓收益、胜率 50%、盈亏比、每笔均收益、最大回撤、历史买入归因收益、单元/标的归因及资金调整排除。
    """
    scene = MatchingScene(tmp_path / "overview_analytics_sim")
    fee_rule = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
    }
    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "模拟分析仓", initial_cash="10000", max_holdings=2, fee_rule=fee_rule)
        uid = unit["unit_id"]

        w_buy, rev_buy = _make_buy_workflow(s, "买入流程", [uid], price="10.00")
        w_sell_win, rev_sell_win = _make_sell_workflow(s, "止盈流程", [uid], price="11.00")
        w_sell_loss, rev_sell_loss = _make_sell_workflow(s, "止损流程", [uid], price="9.20")
        for wid in (w_buy, w_sell_win, w_sell_loss):
            _authorize(s, wid, "simulated", True)

        # 1. 第 1 日（11-20）买入 SZ000001 @ 10.00（记录实际成交股数与含费成本）。
        s.auction_codes = ["000001"]
        s.last_price[STOCK] = Decimal("10.00")
        run_b1 = s.run(w_buy, rev_buy)
        (batch_b1,) = s.call("GET", f"batches?run_id={run_b1}")["items"]
        (plan_b1,) = s.call("GET", f"plans?batch_id={batch_b1['batch_id']}")["items"]
        b1_shares = int(plan_b1["shares"])
        buy_o1 = s.call("POST", f"plans/{plan_b1['plan_id']}/confirm")
        _match_sim_order(s, STOCK, asks=(BookLevel(1, Decimal("10.00"), Decimal(10000)),))
        buy_o1_done = s.call("GET", f"orders/{buy_o1['order_id']}")
        assert buy_o1_done["reconciliation"] == "reconciled"
        b1_cost = _d(buy_o1_done["filled_amount"]) + _d(buy_o1_done["calculated_fee"])

        # 追加 50,000 元资金，绝不计入交易收益。
        unit_now = s.call("GET", "units")["items"][0]
        s.call("POST", f"units/{uid}/adjustments", {"cycle_id": unit_now["cycle_id"], "amount": "50000.00"})

        # 持仓中实时估值（推进时钟以读取 10.60 新报价）。
        s.clock.at += timedelta(seconds=10)
        s.last_price[STOCK] = Decimal("10.60")
        expected_open_unreal = Decimal("10.60") * b1_shares - b1_cost
        open_ov = s.call("GET", "overview")
        assert open_ov["summary"]["buy_count"] == 1
        assert open_ov["summary"]["sell_count"] == 0
        assert open_ov["summary"]["win_rate_pct"] is None
        assert _d(open_ov["summary"]["unrealized_pnl"]) == expected_open_unreal
        assert len(open_ov["buy_records"]) == 1
        assert open_ov["buy_records"][0]["status"] == "open"
        assert _d(open_ov["buy_records"][0]["total_pnl"]) == expected_open_unreal

        # 2. 次日（11-23）盈利清仓 SZ000001 @ 11.00。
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

        # 同日（11-23）买入第二只股票 SH600001 @ 10.00，准备次日止损卖出。
        s.clock.at += timedelta(seconds=10)
        s.auction_codes = ["600001"]
        s.last_price[STOCK2] = Decimal("10.00")
        run_b2 = s.run(w_buy, rev_buy)
        (batch_b2,) = s.call("GET", f"batches?run_id={run_b2}")["items"]
        (plan_b2,) = s.call("GET", f"plans?batch_id={batch_b2['batch_id']}")["items"]
        buy_o2 = s.call("POST", f"plans/{plan_b2['plan_id']}/confirm")
        _match_sim_order(s, STOCK2, asks=(BookLevel(1, Decimal("10.00"), Decimal(10000)),))
        assert s.call("GET", f"orders/{buy_o2['order_id']}")["reconciliation"] == "reconciled"

        # 3. 第 3 日（11-24）止损清仓 SH600001 @ 9.20（产生确定亏损与曲线回撤）。
        s.clock.at = datetime(2026, 11, 24, 10, 0, tzinfo=BEIJING)
        s.last_price[STOCK2] = Decimal("9.20")
        run_s2 = s.run(w_sell_loss, rev_sell_loss)
        (batch_s2,) = s.call("GET", f"batches?run_id={run_s2}")["items"]
        (plan_s2,) = s.call("GET", f"plans?batch_id={batch_s2['batch_id']}")["items"]
        sell_o2 = s.call("POST", f"plans/{plan_s2['plan_id']}/confirm")
        _match_sim_order(s, STOCK2, bids=(BookLevel(1, Decimal("9.20"), Decimal(10000)),))
        assert s.call("GET", f"orders/{sell_o2['order_id']}")["reconciliation"] == "reconciled"

        final_ov = s.call("GET", "overview")
        summary = final_ov["summary"]
        assert summary["buy_count"] == 2
        assert summary["sell_count"] == 2
        assert summary["trade_count"] == 4
        assert summary["win_count"] == 1
        assert summary["loss_count"] == 1
        assert _d(summary["win_rate_pct"]) == Decimal("50.00")
        assert _d(summary["best_trade_pnl"]) == win_pnl
        assert _d(summary["worst_trade_pnl"]) < Decimal(0)
        assert _d(summary["profit_factor"]) > Decimal(0)
        assert _d(summary["max_drawdown"]) == abs(_d(summary["worst_trade_pnl"]))
        assert _d(summary["avg_holding_days"]) == Decimal("2.0")
        assert _d(summary["unrealized_pnl"]) == Decimal(0)
        assert _d(summary["total_pnl"]) == _d(summary["realized_pnl"])

        # 收益曲线 3 个交易日按日期升序，末日体现回撤。
        curve = final_ov["equity_curve"]
        assert [c["trading_date"] for c in curve] == ["2026-11-20", "2026-11-23", "2026-11-24"]
        assert _d(curve[1]["cumulative_pnl"]) == win_pnl
        assert _d(curve[2]["cumulative_pnl"]) == _d(summary["realized_pnl"])
        assert _d(curve[2]["drawdown"]) == _d(summary["max_drawdown"])

        # 历史买入 2 笔均已清仓，每笔归因总收益与对应平仓收益完全吻合。
        assert len(final_ov["buy_records"]) == 2
        assert all(b["status"] == "closed" for b in final_ov["buy_records"])
        buy_by_code = {b["security"]["code"]: b for b in final_ov["buy_records"]}
        assert _d(buy_by_code["000001"]["total_pnl"]) == win_pnl
        assert buy_by_code["000001"]["holding_days"] == 3
        assert _d(buy_by_code["600001"]["total_pnl"]) == _d(summary["worst_trade_pnl"])
        assert buy_by_code["600001"]["holding_days"] == 1

        # 单元与标的归因准确。
        assert len(final_ov["closed_trades"]) == 2
        assert len(final_ov["unit_stats"]) == 1
        assert _d(final_ov["unit_stats"][0]["win_rate_pct"]) == Decimal("50.00")
        assert len(final_ov["security_stats"]) == 2

        # 4. 重置模拟周期后，当前周期分析归零。
        s.call("POST", f"units/{uid}/reset", {"cycle_id": unit_now["cycle_id"], "initial_cash": "10000.00"})
        reset_ov = s.call("GET", "overview")
        assert reset_ov["summary"]["trade_count"] == 0
        assert _d(reset_ov["summary"]["realized_pnl"]) == Decimal(0)
        assert reset_ov["closed_trades"] == []
        assert reset_ov["buy_records"] == []


def test_overview_range_environment_filters_and_missing_quotes_honest_unknown(tmp_path: Path) -> None:
    """
    同时验证 environment 筛选、range（7d / 30d / all）时间范围过滤，以及缺失现价时诚实返回空值与中文原因。
    """
    scene = MatchingScene(tmp_path / "overview_filters_and_unknown")
    with scene.open(plugin_available=True) as s:
        sim_uid = _create_sim_unit(s, "模拟过滤仓", initial_cash="10000", max_holdings=2)["unit_id"]
        live_uid = s.call(
            "POST",
            "units",
            {"environment": "live", "name": "实盘过滤仓", "max_holdings": 3, "allocation": "equal_batch"},
        )["unit_id"]

        w_sim, rev_sim = _make_buy_workflow(s, "模拟买入", [sim_uid], price="10.00")
        _authorize(s, w_sim, "simulated", True)
        s.auction_codes = ["000001"]
        s.last_price[STOCK] = Decimal("10.00")
        run_id = s.run(w_sim, rev_sim)
        (batch,) = s.call("GET", f"batches?run_id={run_id}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        _match_sim_order(s, STOCK, asks=(BookLevel(1, Decimal("10.00"), Decimal(1000)),))
        assert s.call("GET", f"orders/{order['order_id']}")["reconciliation"] == "reconciled"

        # 推进时钟至 20 天后（12-10）：range=7d 排除 11-20 买入，range=30d 包含 11-20 买入。
        s.clock.at = datetime(2026, 12, 10, 10, 0, tzinfo=BEIJING)
        s.last_price[STOCK] = Decimal("10.80")
        ov_7d = s.call("GET", "overview?range=7d")
        ov_30d = s.call("GET", "overview?range=30d")
        ov_live = s.call("GET", "overview?environment=live")
        ov_sim = s.call("GET", "overview?environment=simulated")

        assert ov_7d["range"] == "7d"
        assert ov_7d["summary"]["buy_count"] == 0
        assert ov_7d["buy_records"] == []
        assert ov_7d["summary"]["open_holding_count"] == 1
        assert _d(ov_7d["summary"]["unrealized_pnl"]) > Decimal(0)

        assert ov_30d["summary"]["buy_count"] == 1
        assert len(ov_30d["buy_records"]) == 1
        assert ov_live["environment"] == "live"
        assert len(ov_live["unit_stats"]) == 1 and ov_live["unit_stats"][0]["unit_id"] == live_uid
        assert ov_live["summary"]["buy_count"] == 0
        assert ov_sim["environment"] == "simulated"
        assert len(ov_sim["unit_stats"]) == 1 and ov_sim["unit_stats"][0]["unit_id"] == sim_uid

        # 注入缺失现价（last=None）：浮盈亏与总收益必须为 None 并附原因，绝不补 0。
        def missing_last(sec: Security, deadline: datetime) -> Quote:
            now = s.clock.now()
            st = Stamp(uuid4().hex, now, None, date(2026, 12, 10), "offline_market")
            return Quote(
                security=sec,
                stamp=st,
                last=None,
                open=Decimal("10.00"),
                previous_close=Decimal("10.00"),
                change_pct=None,
                upper_limit=Decimal("11.00"),
                lower_limit=Decimal("9.00"),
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
        s.quote_override = missing_last
        missing_ov = s.call("GET", "overview")
        assert missing_ov["summary"]["unrealized_pnl"] is None
        assert missing_ov["summary"]["total_pnl"] is None
        assert missing_ov["summary"]["open_market_value"] is None
        assert missing_ov["summary"]["valuation_reason"]
        assert missing_ov["buy_records"][0]["unrealized_pnl"] is None
        assert missing_ov["buy_records"][0]["total_pnl"] is None
        assert missing_ov["buy_records"][0]["valuation_reason"]


def test_overview_makes_zero_terminal_calls_and_counts_anomalies(tmp_path: Path) -> None:
    """
    总览接口读取绝不发起任何终端调用，且当日失败轮次准确计入异常脉搏并与 GET /pending 一致。
    """
    scene = MatchingScene(tmp_path / "overview_zero_terminal")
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
            raise RuntimeError("来源接口故障")

        s.source = fail_source  # type: ignore[method-assign]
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
