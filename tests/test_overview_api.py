"""
通过工作台公开 HTTP 接口、可控时钟与内存替身验证总览默认首页聚合接口（#263）。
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
from tests.terminal_fake import position_fact
from tests.test_mixed_workflows import _save_graph, buy_node, sell_node
from tests.test_simulated_matching import STOCK, MatchingScene, _create_sim_unit
from tests.test_trading_journeys import source

BEIJING = timezone(timedelta(hours=8))
OVERNIGHT_STOCK = Security("SH", "600001")


def _d(value: str | int | Decimal) -> Decimal:
    return Decimal(str(value))


def _authorize(scene: MatchingScene, wid: str, environment: str, authorized: bool) -> None:
    scene.call("PUT", f"workflows/{wid}/authorization", {"environment": environment, "authorized": authorized})


def test_overview_empty_and_disconnected_returns_unknown_live_metrics_and_zero_counts(tmp_path: Path) -> None:
    """
    空数据且无终端插件时，实盘四项指标均为空并附明确原因（绝不返回 0），四项统计均为 0，且不触发外部终端调用。
    """
    scene = MatchingScene(tmp_path / "overview_empty")
    with scene.open_sim(plugin_available=False) as s:
        overview = s.call("GET", "overview")

        live = overview["live_account"]
        assert live["connected"] is False
        assert live["terminal_state"] == "limited"
        assert live["status_reason"]
        assert live["total_asset"] is None
        assert live["available_cash"] is None
        assert live["market_value"] is None
        assert live["daily_pnl"] is None
        assert live["total_asset_reason"]
        assert live["available_cash_reason"]
        assert live["market_value_reason"]
        assert live["daily_pnl_reason"]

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
        assert overview["units"] == []
        assert overview["units_total"] == 0
        assert overview["recent_fills"] == []
        assert overview["fills_total"] == 0
        assert overview["environment"] is None
        assert s.window.commands == []


def test_overview_pure_simulated_tracks_pnl_excluding_adjustments_without_terminal(tmp_path: Path) -> None:
    """
    无终端插件时，纯模拟交易单元的总资产、可用资金、持仓数、排除资金调整的交易盈亏与最近模拟成交均正常展示，
    且实盘四项指标始终保持未连接/未知，绝不混入虚拟资产。
    """
    scene = MatchingScene(tmp_path / "overview_pure_sim")
    fee_rule = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
    }
    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "模拟策略一号", initial_cash="100000", max_holdings=2, fee_rule=fee_rule)
        uid = unit["unit_id"]
        cid = unit["cycle_id"]

        # 追加 50,000 再减少 20,000（净调整 +30,000），不得计入交易盈亏。
        s.call("POST", f"units/{uid}/adjustments", {"cycle_id": cid, "amount": "50000.00"})
        s.call("POST", f"units/{uid}/adjustments", {"cycle_id": cid, "amount": "-20000.00"})

        # 买入 1,000 股 SZ000001 @ 10.00（由连续竞价卖一撮合）。
        wf = s.call("POST", "workflows", {"name": "纯模拟买入"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("auction_long"),
                "buy": buy_node([uid], confirmation="manual", price="10.00"),
            },
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        _authorize(s, wid, "simulated", True)

        # 单持股名额全额买入太大会买超过 1000 股，先准备卖一 1000 股让其部分成交 1000 股再撤余量。
        s.last_price[STOCK] = Decimal("10.00")
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(1000)),)
        s.sequence[STOCK] = 1

        run_id = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={run_id}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")

        s.sequence[STOCK] = 2
        s.tick_market(STOCK)
        s.call("POST", f"orders/{order['order_id']}/cancel")

        # 价格涨至 10.50，验证未实现盈亏与总资产（排除净追加 30,000）。
        s.last_price[STOCK] = Decimal("10.50")
        s.clock.at += timedelta(seconds=10)

        overview = s.call("GET", "overview")
        live = overview["live_account"]
        assert live["connected"] is False
        assert live["total_asset"] is None
        assert live["available_cash"] is None
        assert live["market_value"] is None
        assert live["daily_pnl"] is None

        # 核对单元估值与 GET /units、GET /positions、GET /units/{id}/cycles 一致。
        (u_view,) = overview["units"]
        unit_api = s.call("GET", f"units/{uid}")
        pos_api = s.call("GET", f"positions?unit_id={uid}")
        cycle_api = s.call("GET", f"units/{uid}/cycles")["items"][0]

        assert u_view["unit_id"] == uid
        assert u_view["name"] == "模拟策略一号"
        assert u_view["environment"] == "simulated"
        assert _d(u_view["cash"]) == _d(unit_api["cash"])
        assert _d(u_view["available_cash"]) == _d(unit_api["cash"]) - _d(unit_api["reserved_cash"])
        assert u_view["position_count"] == pos_api["total"] == 1
        assert _d(u_view["market_value"]) == Decimal("10500.00")
        assert _d(u_view["total_asset"]) == _d(unit_api["cash"]) + Decimal("10500.00")
        # 买入 10,000 元，费用 5.00(最低佣金) + 0.10(过户费) = 5.10，成本 10,005.10，市值 10,500 -> 盈亏 +494.90。
        assert _d(u_view["realized_pnl"]) == _d(cycle_api["realized_pnl"]) == Decimal(0)
        assert _d(u_view["unrealized_pnl"]) == Decimal("494.90")
        assert _d(u_view["pnl"]) == Decimal("494.90")
        # 恒等式校验：总资产 - 初始资金 - 净资金调整 == 交易盈亏。
        assert _d(u_view["total_asset"]) - Decimal(100000) - Decimal(30000) == _d(u_view["pnl"])

        # 最近成交返回模拟成交，带单元名与类型标识。
        assert overview["fills_total"] == 1
        (fill_view,) = overview["recent_fills"]
        for item in (batch["intents"][0], plan, pos_api["items"][0], s.call("GET", "fills")["items"][0]):
            assert item["position"]["security"]["name"] == "样本"
        assert fill_view["security"] == cycle_api["trades"][0]["security"]
        assert fill_view["unit_id"] == uid
        assert fill_view["unit_name"] == "模拟策略一号"
        assert fill_view["environment"] == "simulated"
        assert fill_view["security"] == {"market": "SZ", "code": "000001", "name": "样本"}
        assert fill_view["side"] == "buy"
        assert _d(fill_view["price"]) == Decimal("10.00")
        assert fill_view["shares"] == 1000

        # 下一交易日卖出全部 1,000 股 @ 11.00，验证已实现盈亏并验证重置后新周期盈亏归零。
        s.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
        s.last_price[STOCK] = Decimal("11.00")
        s.bids[STOCK] = (BookLevel(1, Decimal("11.00"), Decimal(1000)),)
        s.sequence[STOCK] = 3

        wf_sell = s.call("POST", "workflows", {"name": "纯模拟卖出"})
        swid, srev = wf_sell["workflow_id"], wf_sell["revision_id"]
        saved_sell = _save_graph(
            s,
            swid,
            srev,
            {
                "pos": {"kind": "positions", "unit_ids": [uid]},
                "sell": sell_node(confirmation="manual", price="11.00"),
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        srev = saved_sell["revision_id"]
        s.call("POST", f"workflows/{swid}/resume")
        s.call("POST", f"workflows/{swid}/entries/entry/resume")
        _authorize(s, swid, "simulated", True)
        sell_run = s.run(swid, srev)
        (sell_batch,) = s.call("GET", f"batches?run_id={sell_run}")["items"]
        (sell_plan,) = s.call("GET", f"plans?batch_id={sell_batch['batch_id']}")["items"]
        s.call("POST", f"plans/{sell_plan['plan_id']}/confirm")
        s.sequence[STOCK] = 4
        s.tick_market(STOCK)

        after_sell = s.call("GET", "overview")
        (u_after,) = after_sell["units"]
        cycle_after = s.call("GET", f"units/{uid}/cycles")["items"][0]
        assert u_after["position_count"] == 0
        assert _d(u_after["market_value"]) == Decimal(0)
        assert _d(u_after["realized_pnl"]) == _d(cycle_after["realized_pnl"])
        assert _d(u_after["pnl"]) == _d(cycle_after["realized_pnl"])
        assert _d(u_after["total_asset"]) - Decimal(100000) - Decimal(30000) == _d(u_after["pnl"])
        assert after_sell["fills_total"] == 2
        assert after_sell["recent_fills"][0]["side"] == "sell"

        # 重置虚拟单元：新周期盈亏归零、持仓归零，与历史周期隔离。
        s.call("POST", f"units/{uid}/reset", {"cycle_id": cid, "initial_cash": "80000.00"})
        after_reset = s.call("GET", "overview")
        (u_reset,) = after_reset["units"]
        assert _d(u_reset["total_asset"]) == Decimal("80000.00")
        assert _d(u_reset["available_cash"]) == Decimal("80000.00")
        assert u_reset["position_count"] == 0
        assert _d(u_reset["pnl"]) == Decimal(0)
        assert u_reset["submission_paused"] is True


def test_overview_mixed_live_and_simulated_metrics_filters_counts_missing_quotes_and_disconnect(
    tmp_path: Path,
) -> None:
    """
    混合实盘与模拟场景下验证：
    1. 实盘四指标严格只算真实账户（老仓涨跌 + 当日实盘成交，完全排除虚拟单元）；
    2. 缺失有效行情时，受影响的总资产/市值/盈亏返回 None 与原因，绝不返回 0；
    3. 四项工作状态统计按完整范围精确计数并与目标页接口一致；
    4. 单元表环境筛选与 GET /units 活跃单元一致，且不改变实盘指标与全范围计数；
    5. 终端断开后实盘四指标明确返回未连接/空值，虚拟单元与模拟成交仍可正常查看。
    """
    scene = MatchingScene(tmp_path / "overview_mixed")
    scene.window.available_cash = Decimal("100000.00")
    scene.window.holdings = (position_fact("600001", "SH", 1000, 1000),)

    # 为两只证券设置明确现价与昨收：SH600001 昨收 10.00 现价 10.50；SZ000001 昨收 10.00 现价 10.40。
    scene.last_price[OVERNIGHT_STOCK] = Decimal("10.50")
    scene.last_price[STOCK] = Decimal("10.40")
    scene.asks[STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(1000)),)

    with scene.open(plugin_available=True) as s:
        # 1. 建立实盘单元（归属 60,000 现金 + 1,000 股昨日买入 SH600001，未分配现金剩余 40,000），扩大名额上限至 3。
        live_uid = s.setup_unit(
            "实盘主仓",
            "60000.00",
            lots=[
                {
                    "security": {"market": "SH", "code": "600001"},
                    "bought": "2026-11-19",
                    "shares": 1000,
                    "amount": "10000.00",
                    "fee": "5.00",
                }
            ],
        )
        s.call(
            "PUT",
            f"units/{live_uid}",
            {"name": "实盘主仓", "max_holdings": 3, "allocation": "remaining_holding_quota"},
        )
        # 新建 1 个已归档实盘单元，验证总览单元表与单元管理页默认视图一致（不展示已归档单元）。
        archived_live = s.call(
            "POST",
            "units",
            {"environment": "live", "name": "已归档实盘", "max_holdings": 1, "allocation": "equal_batch"},
        )
        s.call("POST", f"units/{archived_live['unit_id']}/archive")

        # 2. 建立虚拟单元（100,000 现金，必须被严格排除在实盘四指标之外）。
        sim_fee = {
            "commission_rate": "0.00025",
            "minimum_commission": "5",
            "transfer_fee_rate": "0.00001",
            "stamp_tax_rate": "0.0005",
        }
        sim_unit = _create_sim_unit(
            s,
            "模拟策略A",
            initial_cash="100000.00",
            max_holdings=2,
            allocation="remaining_holding_quota",
            fee_rule=sim_fee,
        )
        sim_uid = sim_unit["unit_id"]

        # 3. 创建 4 个工作流：2 个运行中（混合执行图 + 待确认图），1 个暂停，1 个已归档 -> running=2, active=3。
        wf1 = s.call("POST", "workflows", {"name": "混合执行图"})
        w1, rev1 = wf1["workflow_id"], wf1["revision_id"]
        saved1 = _save_graph(
            s,
            w1,
            rev1,
            {
                "src": source("auction_long"),
                "buy": buy_node([live_uid, sim_uid], confirmation="manual", price="10.00"),
            },
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev1 = saved1["revision_id"]
        s.call("POST", f"workflows/{w1}/resume")
        s.call("POST", f"workflows/{w1}/entries/entry/resume")
        _authorize(s, w1, "live", True)
        _authorize(s, w1, "simulated", True)

        wf2 = s.call("POST", "workflows", {"name": "备用运行图"})
        w2, rev2 = wf2["workflow_id"], wf2["revision_id"]
        saved2 = _save_graph(
            s,
            w2,
            rev2,
            {
                "src": source("morning_star"),
                "buy": buy_node([live_uid, sim_uid], confirmation="manual", price="10.00"),
            },
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev2 = saved2["revision_id"]
        s.call("POST", f"workflows/{w2}/resume")
        s.call("POST", f"workflows/{w2}/entries/entry/resume")
        _authorize(s, w2, "live", True)
        _authorize(s, w2, "simulated", True)

        wf_paused = s.call("POST", "workflows", {"name": "暂停工作流"})
        assert wf_paused["paused"] is True
        wf_archived = s.call("POST", "workflows", {"name": "归档工作流"})
        s.call("POST", f"workflows/{wf_archived['workflow_id']}/archive")

        # 4. 触发混合轮次，产生 1 张实盘计划 + 1 张模拟计划；确认实盘并补录成交 500 股 @ 10.00（费 5.00），
        #    模拟保持待确认（产生 1 笔待确认计划），另生成一笔模拟开放委托与一笔实盘需补证据原单。
        run1 = s.run(w1, rev1)
        (batch1,) = s.call("GET", f"batches?run_id={run1}")["items"]
        plans1 = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch1['batch_id']}")["items"]}

        # 确认实盘计划并补录部分成交 500 股后余量撤单（已核清，成为今日实盘买入成交）。
        live_plan = plans1[live_uid]
        live_order = s.call("POST", f"plans/{live_plan['plan_id']}/confirm")
        live_ext = live_order["external_order_id"] or "LIVE-EXT-1"
        s.call(
            "POST",
            f"orders/{live_order['order_id']}/evidence",
            {
                "evidence_id": "ev-live-1",
                "order_id": live_order["order_id"],
                "external_order_id": live_ext,
                "observed_at": s.clock.now().isoformat(),
                "trading_date": "2026-11-20",
                "source_reference": "交割单",
                "fact": "remainder_cancelled",
                "cumulative_shares": 500,
                "cumulative_amount": "5000.00",
                "cancelled_shares": live_plan["shares"] - 500,
                "fills": [
                    {
                        "fill_id": "BF-1",
                        "order_id": live_order["order_id"],
                        "external_order_id": live_ext,
                        "trading_date": "2026-11-20",
                        "shares": 500,
                        "amount": "5000.00",
                    }
                ],
            },
        )

        # 确认模拟计划，让模拟委托处于跟踪中（未完成委托 = 1）并成交 500 股（产生模拟成交）。
        sim_order = s.call("POST", f"plans/{plans1[sim_uid]['plan_id']}/confirm")
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(500)),)
        s.source_time[STOCK] = s.clock.now() + timedelta(seconds=1)
        s.sequence[STOCK] = 10
        s.tick_market(STOCK)
        sim_after = s.call("GET", f"orders/{sim_order['order_id']}")
        assert sim_after["reconciliation"] == "tracking"
        assert sim_after["filled_shares"] == 500

        # 运行备用运行图（morning_star -> SZ000002），保留 2 笔待确认计划供全范围统计验证。
        stock2 = Security("SZ", "000002")
        s.last_price[stock2] = Decimal("10.00")
        s.clock.at += timedelta(seconds=10)
        run2 = s.run(w2, rev2)
        (batch2,) = s.call("GET", f"batches?run_id={run2}")["items"]
        plans2 = s.call("GET", f"plans?batch_id={batch2['batch_id']}")["items"]
        assert len(plans2) == 2  # 1 实盘待确认 + 1 模拟待确认

        # 校验总览响应。
        overview = s.call("GET", "overview")
        live = overview["live_account"]
        acc_res = s.call("GET", "account/resources")
        assert live["connected"] is True
        assert live["terminal_state"] == "available"
        # 可用资金严格等于真实账户推算可用现金：100,000 - (5,000 + 5) = 94,995.00（完全不含模拟 100,000）。
        assert _d(live["available_cash"]) == _d(acc_res["available_cash"]) == Decimal("94995.00")
        # 实盘持仓市值 = SH600001(1000 * 10.50) + SZ000001(500 * 10.40) = 10,500 + 5,200 = 15,700.00。
        assert _d(live["market_value"]) == Decimal("15700.00")
        # 实盘总资产 = 94,995.00 + 15,700.00 = 110,695.00。
        assert _d(live["total_asset"]) == Decimal("110695.00")
        # 实盘当日盈亏 = SH600001 老仓 (10.50 - 10.00) * 1000 (= +500) + SZ000001 当日买入 (10.40 * 500 - 5005) (= +195) = +695.00。
        assert _d(live["daily_pnl"]) == Decimal("695.00")

        # 核对四项全范围统计与各自目标接口完全一致。
        pending_plans_api = s.call("GET", "plans?status=pending&limit=1")
        open_orders_api = s.call("GET", "orders?open_only=true&limit=1")
        pending_api = s.call("GET", "pending")
        counts = overview["counts"]
        assert counts["running_workflows"] == 2
        assert counts["active_workflows"] == 3
        assert counts["pending_plans"] == pending_plans_api["total"] == 2
        assert counts["open_orders"] == open_orders_api["total"] == 1
        assert counts["anomalies"] == (
            pending_api["counts"]["unknown_orders"]
            + pending_api["counts"]["evidence_orders"]
            + pending_api["counts"]["failed_runs"]
            + pending_api["counts"]["timed_out_runs"]
        )

        # 核对单元表筛选（全部 / 实盘 / 模拟）与 GET /units 活跃单元一致。
        assert overview["units_total"] == 2  # 已归档实盘被排除，与单元管理页默认视图一致
        live_only = s.call("GET", "overview?environment=live")
        sim_only = s.call("GET", "overview?environment=simulated")
        assert live_only["environment"] == "live"
        assert live_only["units_total"] == 1 and live_only["units"][0]["unit_id"] == live_uid
        assert sim_only["environment"] == "simulated"
        assert sim_only["units_total"] == 1 and sim_only["units"][0]["unit_id"] == sim_uid
        # 筛选单元表不改变实盘四指标与全范围计数。
        assert live_only["live_account"]["total_asset"] == overview["live_account"]["total_asset"]
        assert sim_only["counts"] == overview["counts"]

        # 核对实盘单元自身持仓数（2 只：SH600001 + SZ000001）与 GET /positions 一致。
        live_unit_view = live_only["units"][0]
        live_positions = s.call("GET", f"positions?unit_id={live_uid}")
        assert live_unit_view["position_count"] == live_positions["total"] == 2
        assert _d(live_unit_view["market_value"]) == Decimal("15700.00")
        assert _d(live_unit_view["total_asset"]) == _d(live_unit_view["cash"]) + Decimal("15700.00")
        # 实盘单元浮动盈亏：(10500 - 10005) + (5200 - 5005) = 495 + 195 = 690.00。
        assert _d(live_unit_view["pnl"]) == Decimal("690.00")

        # 最近成交含实盘与模拟两类，倒序排列。
        assert overview["fills_total"] == 2
        envs_in_fills = {item["environment"] for item in overview["recent_fills"]}
        assert envs_in_fills == {"live", "simulated"}

        # 5. 注入 SZ000001 缺失现价（last=None）：受影响市值、总资产、盈亏必须为 None 且说明原因，绝不显示 0。
        s.clock.at += timedelta(seconds=10)

        def missing_last_quote(sec: Security, deadline: datetime) -> Quote:
            now = s.clock.now()
            st = Stamp(uuid4().hex, now, None, date(2026, 11, 20), "offline_market")
            last = None if sec == STOCK else Decimal("10.50")
            return Quote(
                security=sec,
                stamp=st,
                last=last,
                open=Decimal("10.00"),
                previous_close=Decimal("10.00"),
                change_pct=None,
                upper_limit=Decimal("11.00"),
                lower_limit=Decimal("9.00"),
                bids=(),
                asks=(),
                book_stamp=st,
                high=last,
                volume_shares=Decimal(1000),
                amount=Decimal(10000),
                low=last,
                problems=(),
            )

        s.quote_override = missing_last_quote
        missing_ov = s.call("GET", "overview")
        assert _d(missing_ov["live_account"]["available_cash"]) == Decimal("94995.00")
        assert missing_ov["live_account"]["market_value"] is None
        assert missing_ov["live_account"]["market_value_reason"]
        assert missing_ov["live_account"]["total_asset"] is None
        assert missing_ov["live_account"]["total_asset_reason"]
        assert missing_ov["live_account"]["daily_pnl"] is None
        assert missing_ov["live_account"]["daily_pnl_reason"]
        for u in missing_ov["units"]:
            assert u["market_value"] is None
            assert u["total_asset"] is None
            assert u["pnl"] is None
            assert u["valuation_reason"]

        # 6. 恢复行情并模拟终端断开：实盘四指标全部置空并标注未连接，虚拟单元与模拟成交仍正常可用。
        s.quote_override = None
        s.clock.at += timedelta(seconds=10)
        s.window.account_id = "disconnected-account"
        refresh_resp = s.http.post("account/refresh", headers={"Idempotency-Key": uuid4().hex})
        assert refresh_resp.status_code >= 400 or not refresh_resp.json().get("complete", False)

        disconnected = s.call("GET", "overview")
        assert disconnected["live_account"]["connected"] is False
        assert disconnected["live_account"]["total_asset"] is None
        assert disconnected["live_account"]["available_cash"] is None
        assert disconnected["live_account"]["market_value"] is None
        assert disconnected["live_account"]["daily_pnl"] is None
        # 虚拟单元与模拟成交仍正常可查。
        sim_view = next(u for u in disconnected["units"] if u["unit_id"] == sim_uid)
        assert sim_view["total_asset"] is not None
        assert sim_view["position_count"] == 1
        assert any(f["environment"] == "simulated" for f in disconnected["recent_fills"])


def test_overview_before_connect_makes_zero_terminal_calls_and_counts_anomalies(tmp_path: Path) -> None:
    """
    已安装终端插件但尚未连接/核对时，总览读取绝不发起终端调用，实盘四指标全部为空；
    同时当日失败轮次计入异常事项并与 GET /pending 计数保持一致。
    """
    scene = MatchingScene(tmp_path / "overview_anomalies")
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
            assert initial["live_account"]["connected"] is False
            assert initial["live_account"]["terminal_state"] == "unknown"
            assert initial["live_account"]["total_asset"] is None
            assert initial["live_account"]["available_cash"] is None
            assert initial["live_account"]["market_value"] is None
            assert initial["live_account"]["daily_pnl"] is None
            assert s.window.commands == []
            checks.assert_called_once()
        finally:
            release.set()

        # 触发一次源读取失败的工作流轮次，确认异常事项统计完整对齐 GET /pending。
        wf = s.call("POST", "workflows", {"name": "失败轮次图"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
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
        expected_anomalies = (
            pending["counts"]["unknown_orders"]
            + pending["counts"]["evidence_orders"]
            + pending["counts"]["failed_runs"]
            + pending["counts"]["timed_out_runs"]
        )
        assert overview["counts"]["failed_runs"] == 1
        assert overview["counts"]["anomalies"] == expected_anomalies == 1
