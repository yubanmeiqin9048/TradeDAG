"""
通过工作台公开 HTTP 接口验证实盘与模拟交易记录视图筛选、统计、全局成交、历史周期、竞价缺失与无终端边界（#262）。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from contracts.common import Problem, Security
from contracts.data import AuctionResult, BookLevel, Stamp
from tests.terminal_fake import fill_fact, order_fact, position_fact
from tests.test_mixed_workflows import _save_graph, buy_node
from tests.test_simulated_auctions_and_recovery import MORNING_STOCK, AuctionScene, _at
from tests.test_simulated_matching import STOCK, MatchingScene, _create_sim_unit
from tests.test_trading_journeys import source

BEIJING = timezone(timedelta(hours=8))
STOCK2 = Security("SZ", "000002")


def _authorize(s: MatchingScene, wid: str, environment: str, authorized: bool) -> None:
    s.call("PUT", f"workflows/{wid}/authorization", {"environment": environment, "authorized": authorized})


def _live_and_sim_mixed_setup(s: MatchingScene) -> dict[str, Any]:
    """
    在同一工作台内建立实盘与虚拟单元，并完成同股不同单元的委托与成交，返回相关身份。
    """
    live_uid = s.setup_unit("实盘主仓", 60000)
    sim_fee = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
    }
    sim_a = _create_sim_unit(s, "模拟策略A", initial_cash="60000", max_holdings=2, fee_rule=sim_fee)
    sim_b = _create_sim_unit(s, "模拟策略B", initial_cash="60000", max_holdings=2, fee_rule=sim_fee)
    sim_a_uid = sim_a["unit_id"]
    sim_b_uid = sim_b["unit_id"]

    # 工作流同时向实盘和模拟单元下买单（同股 SZ000001）。
    wf = s.call("POST", "workflows", {"name": "实盘模拟混合买入"})
    wid, rev = wf["workflow_id"], wf["revision_id"]
    saved = _save_graph(
        s,
        wid,
        rev,
        {
            "src": source("auction_long"),
            "buy": buy_node([live_uid, sim_a_uid, sim_b_uid], confirmation="manual", price="10.03"),
        },
        [("src", "buy")],
        {"entry": ["src"]},
    )
    rev = saved["revision_id"]
    s.call("POST", f"workflows/{wid}/resume")
    s.call("POST", f"workflows/{wid}/entries/entry/resume")
    _authorize(s, wid, "live", True)
    _authorize(s, wid, "simulated", True)
    run_id = s.run(wid, rev)
    (batch,) = s.call("GET", f"batches?run_id={run_id}")["items"]
    plans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]}
    return {
        "live_uid": live_uid,
        "sim_a_uid": sim_a_uid,
        "sim_b_uid": sim_b_uid,
        "sim_a_cycle": sim_a["cycle_id"],
        "sim_b_cycle": sim_b["cycle_id"],
        "wid": wid,
        "rev": rev,
        "run_id": run_id,
        "batch_id": batch["batch_id"],
        "plans": plans,
    }


def test_mixed_environment_filters_and_full_scope_totals_across_units_positions_orders_and_summary(
    tmp_path: Path,
) -> None:
    """
    验证交易单元、持仓、批次、预占、委托列表及委托统计摘要均支持按实盘/模拟筛选并返回完整筛选范围计数。
    """
    scene = MatchingScene(tmp_path / "mixed_filters")
    with scene.open(plugin_available=True) as s:
        ctx = _live_and_sim_mixed_setup(scene)
        live_uid = ctx["live_uid"]
        sim_a_uid = ctx["sim_a_uid"]
        sim_b_uid = ctx["sim_b_uid"]
        plans = ctx["plans"]

        # 1. GET /units 按 environment 筛选，且 total 反映筛选后完整范围（即使 limit=1）。
        all_units = s.call("GET", "units?limit=1")
        live_units = s.call("GET", "units?environment=live&limit=1")
        sim_units = s.call("GET", "units?environment=simulated&limit=1")
        assert all_units["total"] == 3 and len(all_units["items"]) == 1
        assert live_units["total"] == 1 and live_units["items"][0]["unit_id"] == live_uid
        assert sim_units["total"] == 2
        assert all(u["environment"] == "simulated" for u in s.call("GET", "units?environment=simulated")["items"])

        # 2. 确认三张计划：1 笔实盘（补录成交证据核清），2 笔模拟（A、B 按五档盘口部分成交）。
        live_order = s.call("POST", f"plans/{plans[live_uid]['plan_id']}/confirm")
        sim_a_order = s.call("POST", f"plans/{plans[sim_a_uid]['plan_id']}/confirm")
        sim_b_order = s.call("POST", f"plans/{plans[sim_b_uid]['plan_id']}/confirm")

        # 实盘手动补录证据：全部成交并核对完成（验证实盘核对与补证能力仍可用）。
        live_plan = plans[live_uid]
        live_shares = live_plan["shares"]
        live_amount = Decimal(live_plan["limit_price"]) * live_shares
        live_ext = live_order["external_order_id"] or "LIVE-001"
        live_ev = {
            "evidence_id": "live-ev-1",
            "order_id": live_order["order_id"],
            "external_order_id": live_ext,
            "observed_at": s.clock.now().isoformat(),
            "trading_date": "2026-11-20",
            "source_reference": "交割单",
            "fact": "filled",
            "cumulative_shares": live_shares,
            "cumulative_amount": str(live_amount),
            "cancelled_shares": None,
            "fills": [
                {
                    "fill_id": "BFILL-001",
                    "order_id": live_order["order_id"],
                    "external_order_id": live_ext,
                    "trading_date": "2026-11-20",
                    "shares": live_shares,
                    "amount": str(live_amount),
                }
            ],
        }
        reconciled_live = s.call("POST", f"orders/{live_order['order_id']}/evidence", live_ev)
        assert reconciled_live["reconciliation"] == "reconciled"
        assert reconciled_live["filled_shares"] == live_shares

        # 模拟委托按五档盘口撮合（部分成交 1,000 股，保留余量挂单）。
        scene.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(1000)),)
        scene.source_time[STOCK] = s.clock.now() + timedelta(seconds=1)
        scene.sequence[STOCK] = 10
        scene.tick_market(STOCK)

        # 验证 GET /positions、/lots、/reservations 支持 environment 筛选。
        all_pos = s.call("GET", "positions?limit=1")
        live_pos = s.call("GET", "positions?environment=live")
        sim_pos = s.call("GET", "positions?environment=simulated")
        assert all_pos["total"] == 3
        assert live_pos["total"] == 1 and live_pos["items"][0]["position"]["unit_id"] == live_uid
        assert sim_pos["total"] == 2 and {p["position"]["unit_id"] for p in sim_pos["items"]} == {sim_a_uid, sim_b_uid}

        assert s.call("GET", "lots?environment=live")["total"] == 1
        assert s.call("GET", "lots?environment=simulated")["total"] == 2
        assert s.call("GET", "reservations?environment=live")["total"] == 1
        assert s.call("GET", "reservations?environment=simulated")["total"] == 2

        # 3. 验证 GET /orders/summary 与 GET /orders 支持 environment、cycle_id、open_only 筛选且计数与列表一致。
        summary_all = s.call("GET", "orders/summary")
        summary_live = s.call("GET", "orders/summary?environment=live")
        summary_sim = s.call("GET", "orders/summary?environment=simulated")
        summary_cycle_a = s.call("GET", f"orders/summary?cycle_id={ctx['sim_a_cycle']}")

        assert summary_all["total"] == 3 and summary_all["reconciled"] == 1 and summary_all["tracking"] == 2
        assert summary_live["total"] == 1 and summary_live["reconciled"] == 1 and summary_live["tracking"] == 0
        assert summary_sim["total"] == 2 and summary_sim["reconciled"] == 0 and summary_sim["tracking"] == 2
        assert summary_cycle_a["total"] == 1 and summary_cycle_a["tracking"] == 1

        open_orders = s.call("GET", "orders?open_only=true")
        assert open_orders["total"] == 2
        assert {o["order_id"] for o in open_orders["items"]} == {sim_a_order["order_id"], sim_b_order["order_id"]}

        cycle_a_orders = s.call("GET", f"orders?cycle_id={ctx['sim_a_cycle']}")
        assert cycle_a_orders["total"] == 1 and cycle_a_orders["items"][0]["order_id"] == sim_a_order["order_id"]

        cycle_a_plans = s.call("GET", f"plans?cycle_id={ctx['sim_a_cycle']}")
        assert cycle_a_plans["total"] == 1 and cycle_a_plans["items"][0]["plan_id"] == plans[sim_a_uid]["plan_id"]

        # 4. 模拟委托绝对拒绝实盘补证（无论是否带幂等键，包括服务层调用）。
        bad_ev = s.http.post(
            f"orders/{sim_a_order['order_id']}/evidence",
            headers={"Idempotency-Key": "sim-ev-reject"},
            json={
                "evidence_id": "sim-bad-1",
                "order_id": sim_a_order["order_id"],
                "external_order_id": "9999",
                "observed_at": s.clock.now().isoformat(),
                "trading_date": "2026-11-20",
                "source_reference": "人工",
                "fact": "accepted",
                "cumulative_shares": 0,
                "cancelled_shares": None,
                "fills": [],
            },
        )
        assert bad_ev.status_code == 409 and bad_ev.json()["code"] == "blocked"
        # 验证实盘查询原单仍可用（含发送回报证据与人工补录证据）。
        live_ev_list = s.call("GET", f"orders/{live_order['order_id']}/evidence")
        assert live_ev_list["total"] == 2
        assert any(ev["evidence_id"] == "live-ev-1" for ev in live_ev_list["items"])
        assert s.call("GET", f"orders/{sim_a_order['order_id']}/evidence")["total"] == 0


def test_global_fills_filtering_pagination_traceability_and_external_trade_isolation(tmp_path: Path) -> None:
    """
    验证全局成交查询 GET /fills 支持按环境、单元、原单、周期筛选与分页计数，带全链路溯源与费用，且不混入外部人工成交。
    """
    scene = MatchingScene(tmp_path / "global_fills")
    scene.window.available_cash = Decimal(80000)
    with scene.open(plugin_available=True) as s:
        ctx = _live_and_sim_mixed_setup(scene)
        live_uid = ctx["live_uid"]
        sim_a_uid = ctx["sim_a_uid"]
        sim_b_uid = ctx["sim_b_uid"]
        plans = ctx["plans"]

        # 确认 1 笔实盘 + 2 笔模拟。
        live_order = s.call("POST", f"plans/{plans[live_uid]['plan_id']}/confirm")
        sim_a_order = s.call("POST", f"plans/{plans[sim_a_uid]['plan_id']}/confirm")
        sim_b_order = s.call("POST", f"plans/{plans[sim_b_uid]['plan_id']}/confirm")

        # 实盘补录成交并核清。
        live_plan = plans[live_uid]
        live_shares = live_plan["shares"]
        live_amount = Decimal(live_plan["limit_price"]) * live_shares
        live_ext = live_order["external_order_id"] or "LIVE-002"
        ev_time = s.clock.now().isoformat()
        s.call(
            "POST",
            f"orders/{live_order['order_id']}/evidence",
            {
                "evidence_id": "live-fill-ev-1",
                "order_id": live_order["order_id"],
                "external_order_id": live_ext,
                "observed_at": ev_time,
                "trading_date": "2026-11-20",
                "source_reference": "交割单",
                "fact": "filled",
                "cumulative_shares": live_shares,
                "cumulative_amount": str(live_amount),
                "cancelled_shares": None,
                "fills": [
                    {
                        "fill_id": "000881",
                        "order_id": live_order["order_id"],
                        "external_order_id": live_ext,
                        "trading_date": "2026-11-20",
                        "shares": live_shares,
                        "amount": str(live_amount),
                    }
                ],
            },
        )

        # 模拟委托按两档撮合（每单元生成 2 笔成交，共 4 笔模拟成交）。
        scene.asks[STOCK] = (
            BookLevel(1, Decimal("10.00"), Decimal(500)),
            BookLevel(2, Decimal("10.02"), Decimal(500)),
        )
        scene.source_time[STOCK] = s.clock.now() + timedelta(seconds=1)
        scene.sequence[STOCK] = 21
        scene.tick_market(STOCK)

        # 注入一笔实盘外部人工成交并刷新账户，验证仅归属外部人工成交而不混入 /fills。
        s.window.orders = (
            *s.window.orders,
            order_fact(
                "000001",
                "SZ",
                "买入",
                live_ext,
                "20261120",
                quantity=live_shares,
                filled=live_shares,
                price=live_plan["limit_price"],
                status="已成",
                cancelled=0,
                amount=str(live_amount),
            ),
            order_fact(
                "000001",
                "SZ",
                "买入",
                "EXT-MAN-1",
                "20261120",
                quantity=100,
                filled=100,
                price="10.00",
                status="已成",
                cancelled=0,
                amount="1000.00",
            ),
        )
        s.window.fills = (
            *s.window.fills,
            replace(
                fill_fact(
                    "000001",
                    "SZ",
                    "买入",
                    live_ext,
                    "20261120",
                    filled_day="20261120",
                    identity="000881",
                    quantity=live_shares,
                    amount=str(live_amount),
                ),
                occurred_at=s.clock.now(),
            ),
            replace(
                fill_fact(
                    "000001",
                    "SZ",
                    "买入",
                    "EXT-MAN-1",
                    "20261120",
                    filled_day="20261120",
                    identity="EXT-F-1",
                    quantity=100,
                    amount="1000.00",
                ),
                occurred_at=s.clock.now(),
            ),
        )
        s.window.holdings = (position_fact("000001", "SZ", live_shares + 100, 0),)
        live_fee = Decimal(s.call("GET", f"orders/{live_order['order_id']}")["calculated_fee"])
        # Scene 默认账户费率最低佣金 5 元、其余为 0，外部买入 1,000 元费用为 5 元。
        s.window.available_cash = Decimal(80000) - live_amount - live_fee - Decimal(1005)
        s.clock.at += timedelta(seconds=1)
        refreshed = s.call("POST", "account/refresh")
        assert refreshed["complete"], refreshed
        assert s.call("GET", "account/external-trades")["total"] == 1

        # 清空终端命令记录，验证后续查询模拟记录与全局成交不触发终端访问。
        s.window.commands.clear()

        all_fills = s.call("GET", "fills?limit=2")
        assert all_fills["total"] == 5 and len(all_fills["items"]) == 2
        assert all(item["broker_fill_id"] != "EXT-F-1" for item in s.call("GET", "fills")["items"])

        live_fills = s.call("GET", "fills?environment=live")
        assert live_fills["total"] == 1
        lf = live_fills["items"][0]
        assert lf["environment"] == "live"
        assert lf["broker_fill_id"] == "000881"
        assert lf["position"]["unit_id"] == live_uid
        assert lf["position"]["security"] == {"market": "SZ", "code": "000001", "name": "样本"}
        assert lf["side"] == "buy"
        assert lf["shares"] == live_shares
        assert Decimal(lf["price"]) == Decimal(live_plan["limit_price"])
        assert Decimal(lf["amount"]) == live_amount
        assert Decimal(lf["fee"]) > 0
        assert lf["filled_at"] == ev_time
        assert lf["workflow_id"] == ctx["wid"]
        assert lf["run_id"] == ctx["run_id"]
        assert lf["batch_id"] == ctx["batch_id"]
        assert lf["plan_id"] == live_plan["plan_id"]
        assert lf["main_node_id"] == "buy"
        assert lf["cycle_id"] is None

        sim_fills = s.call("GET", "fills?environment=simulated")
        assert sim_fills["total"] == 4
        assert all(item["environment"] == "simulated" for item in sim_fills["items"])
        assert all(item["filled_at"] is not None for item in sim_fills["items"])
        assert {item["position"]["unit_id"] for item in sim_fills["items"]} == {sim_a_uid, sim_b_uid}

        sim_a_fills = s.call("GET", f"fills?cycle_id={ctx['sim_a_cycle']}")
        assert sim_a_fills["total"] == 2
        assert all(item["position"]["unit_id"] == sim_a_uid for item in sim_a_fills["items"])
        assert {Decimal(item["price"]) for item in sim_a_fills["items"]} == {Decimal("10.00"), Decimal("10.02")}
        # 累计费用：首笔 5,000 元佣金 5 + 过户 0.05 = 5.05；次笔累计 10,010 元佣金 5 + 过户 0.10 -> 增量 0.05。
        assert sum(Decimal(item["fee"]) for item in sim_a_fills["items"]) == Decimal("5.10")

        order_filtered = s.call("GET", f"fills?order_id={sim_b_order['order_id']}")
        assert order_filtered["total"] == 2
        assert all(item["order_id"] == sim_b_order["order_id"] for item in order_filtered["items"])

        # 查询全局成交与模拟依据零终端调用。
        assert s.call("GET", f"orders/{sim_a_order['order_id']}/matches")["total"] >= 1
        assert s.window.commands == []


def test_simulated_partial_fill_cancel_missing_auction_and_historical_cycle_without_terminal(tmp_path: Path) -> None:
    """
    无终端插件下验证：缺失开盘竞价数据记录跳过依据、连续竞价部分成交与撤单、重置周期后按历史周期查委托/成交/撮合依据。
    """
    day1 = date(2026, 11, 20)
    scene = AuctionScene(tmp_path / "no_terminal_cycles", start=_at(day1, 9, 18))
    # 明确配置开盘竞价无可靠市场时间与数据缺失。
    scene.auctions[(MORNING_STOCK, "open")] = lambda sec, d, sess, dl: AuctionResult(
        sec,
        Stamp(uuid4().hex, scene.clock.now(), None, d, "offline_market"),
        sess,
        None,
        None,
        Problem("missing_input", "开盘竞价最终价量缺失", subject=sec),
    )

    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "无终端模拟仓", initial_cash="50500", max_holdings=1)
        uid = unit["unit_id"]
        cycle1 = unit["cycle_id"]

        wf = s.call("POST", "workflows", {"name": "无终端竞价与连续策略"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        buy_cfg = buy_node([uid], confirmation="manual", price="10.03")
        buy_cfg["rule"]["opening_auction"] = True
        saved = _save_graph(
            s,
            wid,
            rev,
            {"src": source("morning_star"), "buy": buy_cfg},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        _authorize(s, wid, "simulated", True)

        # 周期 1：09:18 确认提交，09:25 开盘竞价数据缺失被跳过。
        run1 = s.run(wid, rev)
        (batch1,) = s.call("GET", f"batches?run_id={run1}")["items"]
        (plan1,) = s.call("GET", f"plans?batch_id={batch1['batch_id']}")["items"]
        order1 = s.call("POST", f"plans/{plan1['plan_id']}/confirm")
        oid1 = order1["order_id"]

        # 推进至 09:25:05 触发开盘竞价撮合（竞价数据缺失 -> skipped）。
        scene.clock.at = _at(day1, 9, 25, 4)
        scene.tick_market(MORNING_STOCK, step_seconds=1, expect_update=False)
        matches_after_open = s.call("GET", f"orders/{oid1}/matches")["items"]
        open_skip = next(m for m in matches_after_open if m["mode"] == "open_auction")
        assert open_skip["outcome"] == "skipped"
        assert open_skip["auction_price"] is None and open_skip["auction_shares"] is None
        assert open_skip["quote_source_time"] is None
        assert open_skip["waiting_reason"] and "跳过" in open_skip["waiting_reason"]

        # 推进至 09:31:00 连续竞价两档部分成交（1,000 + 800 = 1,800 股，余量挂单）。
        scene.clock.at = _at(day1, 9, 31, 0)
        scene.asks[MORNING_STOCK] = (
            BookLevel(1, Decimal("10.00"), Decimal(1000)),
            BookLevel(2, Decimal("10.02"), Decimal(800)),
            BookLevel(3, Decimal("10.05"), Decimal(2000)),
        )
        scene.source_time[MORNING_STOCK] = _at(day1, 9, 31, 1)
        scene.sequence[MORNING_STOCK] = 50
        scene.tick_market(MORNING_STOCK)

        partial_order = s.call("GET", f"orders/{oid1}")
        assert partial_order["filled_shares"] == 1800
        assert partial_order["remaining_shares"] == plan1["shares"] - 1800
        assert partial_order["termination"] == "open"
        assert partial_order["waiting_reason"]

        # 连续竞价时段内无终端手动撤余。
        cancelled = s.call("POST", f"orders/{oid1}/cancel")
        assert cancelled["termination"] == "remainder_cancelled"
        assert cancelled["cancel_state"] == "confirmed"
        assert cancelled["reconciliation"] == "reconciled"
        assert cancelled["remaining_shares"] == 0
        assert Decimal(s.call("GET", f"units/{uid}")["reserved_cash"]) == 0

        # 重置虚拟单元进入周期 2，恢复提交并执行一笔新委托与成交。
        reset_unit = s.call("POST", f"units/{uid}/reset", {"cycle_id": cycle1, "initial_cash": "30000"})
        cycle2 = reset_unit["cycle_id"]
        assert cycle2 != cycle1
        s.call("POST", f"units/{uid}/resume", {"cycle_id": cycle2})

        scene.clock.at = _at(day1, 10, 0, 0)
        run2 = s.run(wid, rev)
        (batch2,) = s.call("GET", f"batches?run_id={run2}")["items"]
        (plan2,) = s.call("GET", f"plans?batch_id={batch2['batch_id']}")["items"]
        assert plan2["cycle_id"] == cycle2
        order2 = s.call("POST", f"plans/{plan2['plan_id']}/confirm")
        oid2 = order2["order_id"]

        scene.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(5000)),)
        scene.source_time[MORNING_STOCK] = _at(day1, 10, 0, 1)
        scene.sequence[MORNING_STOCK] = 60
        scene.tick_market(MORNING_STOCK)

        # 按历史周期 cycle1 与当前周期 cycle2 分别查询委托、成交与撮合依据，严格隔离且完整可溯源。
        c1_orders = s.call("GET", f"orders?unit_id={uid}&cycle_id={cycle1}")
        c2_orders = s.call("GET", f"orders?unit_id={uid}&cycle_id={cycle2}")
        assert c1_orders["total"] == 1 and c1_orders["items"][0]["order_id"] == oid1
        assert c2_orders["total"] == 1 and c2_orders["items"][0]["order_id"] == oid2

        c1_fills = s.call("GET", f"fills?unit_id={uid}&cycle_id={cycle1}")
        c2_fills = s.call("GET", f"fills?unit_id={uid}&cycle_id={cycle2}")
        assert c1_fills["total"] == 2
        assert sum(f["shares"] for f in c1_fills["items"]) == 1800
        assert all(f["cycle_id"] == cycle1 and f["run_id"] == run1 for f in c1_fills["items"])
        assert c2_fills["total"] == 1
        assert all(f["cycle_id"] == cycle2 and f["run_id"] == run2 for f in c2_fills["items"])

        # 历史周期委托的撮合依据（含开盘竞价跳过 + 连续两档明细）仍完整保留。
        c1_matches = s.call("GET", f"orders/{oid1}/matches")["items"]
        assert any(m["mode"] == "open_auction" and m["outcome"] == "skipped" for m in c1_matches)
        cont_match = next(m for m in c1_matches if m["mode"] == "continuous" and m["outcome"] == "partial")
        assert len(cont_match["levels"]) == 2
        assert cont_match["levels"][0]["rank"] == 1 and cont_match["levels"][0]["filled_shares"] == 1000
        assert cont_match["levels"][1]["rank"] == 2 and cont_match["levels"][1]["filled_shares"] == 800
        assert cont_match["quote_sequence"] == 50


def test_pending_overview_environment_filter_and_full_scope_counts_beyond_slice_limits(tmp_path: Path) -> None:
    """
    验证 GET /pending 支持按交易环境筛选并返回不受单次快照截断上限影响的完整范围统计计数，且活跃现金不混算实盘与模拟。
    """
    from api.pending import INVALID_LIMIT

    scene = MatchingScene(tmp_path / "pending_env_counts")
    with scene.open(plugin_available=True) as s:
        live_uid = s.setup_unit("实盘待办仓", 50000)
        sim_uid = _create_sim_unit(s, "模拟待办仓", initial_cash="120000", max_holdings=2)["unit_id"]

        # 建立实盘专用、模拟专用、混合三条工作流。
        wf_live = s.call("POST", "workflows", {"name": "实盘专用图"})
        w_live, r_live = wf_live["workflow_id"], wf_live["revision_id"]
        r_live = _save_graph(
            s,
            w_live,
            r_live,
            {"src": source("auction_long"), "buy": buy_node([live_uid], confirmation="manual", price="10.03")},
            [("src", "buy")],
            {"entry": ["src"]},
        )["revision_id"]
        s.call("POST", f"workflows/{w_live}/resume")
        s.call("POST", f"workflows/{w_live}/entries/entry/resume")
        _authorize(s, w_live, "live", True)

        wf_sim = s.call("POST", "workflows", {"name": "模拟专用图"})
        w_sim, r_sim = wf_sim["workflow_id"], wf_sim["revision_id"]
        r_sim = _save_graph(
            s,
            w_sim,
            r_sim,
            {"src": source("auction_long"), "buy": buy_node([sim_uid], confirmation="manual", price="10.03")},
            [("src", "buy")],
            {"entry": ["src"]},
        )["revision_id"]
        s.call("POST", f"workflows/{w_sim}/resume")
        s.call("POST", f"workflows/{w_sim}/entries/entry/resume")
        _authorize(s, w_sim, "simulated", True)

        # 生成 7 条模拟失效计划（> INVALID_LIMIT=6）与 2 条实盘失效计划。
        for _ in range(INVALID_LIMIT + 1):
            s.clock.at += timedelta(seconds=2)
            s.run(w_sim, r_sim)
            (p,) = s.call("GET", f"plans?unit_id={sim_uid}&status=pending")["items"]
            s.call("POST", f"plans/{p['plan_id']}/cancel")
        for _ in range(2):
            s.clock.at += timedelta(seconds=2)
            s.run(w_live, r_live)
            (p,) = s.call("GET", f"plans?unit_id={live_uid}&status=pending")["items"]
            s.call("POST", f"plans/{p['plan_id']}/cancel")

        # 再生成 1 条实盘待确认计划 + 1 条模拟待确认计划。
        s.clock.at += timedelta(seconds=2)
        s.run(w_live, r_live)
        s.clock.at += timedelta(seconds=2)
        s.run(w_sim, r_sim)

        all_ov = s.call("GET", "pending")
        live_ov = s.call("GET", "pending?environment=live")
        sim_ov = s.call("GET", "pending?environment=simulated")

        # 完整范围计数不受 INVALID_LIMIT=6 截断。
        assert len(all_ov["invalid_plans"]) == INVALID_LIMIT
        assert all_ov["counts"]["invalid_plans"] == INVALID_LIMIT + 3
        assert len(sim_ov["invalid_plans"]) == INVALID_LIMIT
        assert sim_ov["counts"]["invalid_plans"] == INVALID_LIMIT + 1
        assert len(live_ov["invalid_plans"]) == 2
        assert live_ov["counts"]["invalid_plans"] == 2

        assert all_ov["counts"]["pending_plans"] == 2 and len(all_ov["pending_plans"]) == 2
        assert live_ov["counts"]["pending_plans"] == 1
        assert all(p["environment"] == "live" for p in live_ov["pending_plans"])
        assert sim_ov["counts"]["pending_plans"] == 1
        assert all(p["environment"] == "simulated" for p in sim_ov["pending_plans"])

        # 单元与活跃单元现金严格隔离（全部/实盘仅计实盘现金，模拟仅计模拟现金）。
        assert all_ov["counts"]["units"] == 2
        assert live_ov["counts"]["units"] == 1
        assert sim_ov["counts"]["units"] == 1
        assert Decimal(all_ov["counts"]["active_unit_cash"]) == Decimal(50000)
        assert Decimal(live_ov["counts"]["active_unit_cash"]) == Decimal(50000)
        assert Decimal(sim_ov["counts"]["active_unit_cash"]) == Decimal(120000)
