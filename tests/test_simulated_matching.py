"""
通过工作台公开 HTTP 接口、可控时钟与内存替身验证实时模拟委托与五档买卖撮合（#260）。
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

from contracts.common import Security
from contracts.data import BookLevel, Quote, SecurityFacts, Stamp
from contracts.ledger import Reservation
from tests.test_mixed_workflows import _save_graph, buy_node, sell_node
from tests.test_trading_journeys import Scene, source

BEIJING = timezone(timedelta(hours=8))
STOCK = Security("SZ", "000001")


class MatchingScene(Scene):
    """
    扩展离线工作台场景：支持按证券定制实时五档盘口、可靠市场时间/序号、停牌状态与调度推进。
    """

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

        scene_ref = self

        def custom_quote(security: Security, deadline: datetime, *, stop: Any = None) -> Quote:
            scene_ref.quote_calls += 1
            if scene_ref.quote_override is not None:
                return scene_ref.quote_override(security, deadline)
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
            return Quote(
                security=security,
                stamp=stamp,
                last=last,
                open=Decimal("10.00"),
                previous_close=Decimal("10.00"),
                change_pct=(last / Decimal("10.00") - 1) * 100,
                upper_limit=scene_ref.upper_limit.get(security, Decimal("11.00")),
                lower_limit=scene_ref.lower_limit.get(security, Decimal("9.00")),
                bids=scene_ref.bids.get(security, (BookLevel(1, Decimal("9.99"), Decimal(1000)),)),
                asks=scene_ref.asks.get(security, (BookLevel(1, Decimal("10.05"), Decimal(1000)),)),
                book_stamp=stamp,
                high=max(last, Decimal("10.00")),
                volume_shares=vol,
                amount=last * vol,
                low=min(last, Decimal("10.00")),
                problems=(),
            )

        def custom_facts(
            security: Security, deadline: datetime, *, financial: bool = False, stop: Any = None
        ) -> SecurityFacts:
            now = scene_ref.clock.now()
            stamp = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), "offline_market")
            return SecurityFacts(
                security=replace(security, name="平安银行"),
                stamp=stamp,
                ordinary_a_share=True,
                st=False,
                suspended=scene_ref.suspended.get(security, False),
                circulating_shares=Decimal(1_000_000) if financial else None,
                total_shares=Decimal(2_000_000) if financial else None,
                finance_stamp=stamp if financial else None,
            )

        self.market_capability.quote = custom_quote  # type: ignore[method-assign]
        self.market_capability.facts = custom_facts  # type: ignore[method-assign]

    @contextmanager
    def open_sim(self, *, plugin_available: bool = False):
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
                    # 旧采集可能跨过模拟钟推进才提交，等待本次盘口及其撮合事务一起可见。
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


def _create_sim_unit(
    scene: MatchingScene,
    name: str,
    initial_cash: str = "100000",
    *,
    max_holdings: int = 1,
    allocation: str = "equal_batch",
    fee_rule: dict[str, str] | None = None,
) -> dict[str, Any]:
    unit = scene.call(
        "POST",
        "units",
        {
            "environment": "simulated",
            "name": name,
            "max_holdings": max_holdings,
            "allocation": allocation,
            "initial_cash": initial_cash,
        },
    )
    if fee_rule is not None:
        unit = scene.call("PUT", f"units/{unit['unit_id']}/fee-rule", fee_rule)
    return unit


def test_continuous_five_level_buy_matching_fees_and_traceability_without_terminal(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "buy_five_levels")
    with scene.open_sim(plugin_available=False) as s:
        # 5,000 股 * 10.03 元 = 50,150 元；给 50,500 元使规划正好买 5,000 股（单持仓名额全额预算）。
        fee_rule = {
            "commission_rate": "0.00025",
            "minimum_commission": "5",
            "transfer_fee_rate": "0.00001",
            "stamp_tax_rate": "0.0005",
        }
        unit = _create_sim_unit(s, "五档买入单元", initial_cash="50500", max_holdings=1, fee_rule=fee_rule)
        uid = unit["unit_id"]

        wf = s.call("POST", "workflows", {"name": "连续竞价买入"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("auction_long"),
                "buy": buy_node([uid], confirmation="manual", price="10.03"),
            },
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        assert plan["shares"] == 5000 and Decimal(plan["limit_price"]) == Decimal("10.03")
        # 待确认计划不预占资金。
        assert Decimal(s.call("GET", f"units/{uid}")["reserved_cash"]) == 0

        # 确认提交立即生效并冻结资金。
        submitted_at = s.clock.now()
        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        oid = order["order_id"]
        assert order["environment"] == "simulated"
        assert order["acceptance"] == "accepted" and order["termination"] == "open"
        assert order["remaining_shares"] == 5000
        assert datetime.fromisoformat(order["effective_at"]) == submitted_at
        assert order["waiting_reason"]
        assert Decimal(s.call("GET", f"units/{uid}")["reserved_cash"]) == Decimal(50150) + Decimal(
            plan["estimated_fee"]
        )

        # 提交前盘口（10.05）即使推送相同快照也不会触发成交；同时验证最新价触线与成交量增长不会生成成交。
        s.last_price[STOCK] = Decimal("10.00")
        s.volume_shares[STOCK] = Decimal(500000)
        s.tick_market()
        after_same = s.call("GET", f"orders/{oid}")
        assert after_same["filled_shares"] == 0 and after_same["remaining_shares"] == 5000

        # 新有效五档盘口：卖一至卖五为 10.00 至 10.04，各 1,000、1,500、500、800、2,000 股。
        s.asks[STOCK] = (
            BookLevel(1, Decimal("10.00"), Decimal(1000)),
            BookLevel(2, Decimal("10.01"), Decimal(1500)),
            BookLevel(3, Decimal("10.02"), Decimal(500)),
            BookLevel(4, Decimal("10.03"), Decimal(800)),
            BookLevel(5, Decimal("10.04"), Decimal(2000)),
        )
        s.tick_market()

        updated = s.call("GET", f"orders/{oid}")
        assert updated["filled_shares"] == 3800
        assert Decimal(updated["filled_amount"]) == Decimal("38049.00")
        # 累计费用：佣金 max(5, 38049*0.00025)=9.51 + 过户费 38049*0.00001=0.38 = 9.89（最低佣金仅计一次）。
        assert Decimal(updated["calculated_fee"]) == Decimal("9.89")
        assert updated["remaining_shares"] == 1200
        assert updated["termination"] == "open" and updated["reconciliation"] == "tracking"
        assert updated["waiting_reason"]

        # 成交明细逐档落账，绝不伪造券商外部编号或实盘证据。
        fills = s.call("GET", f"orders/{oid}/fills")["items"]
        assert [(f["shares"], Decimal(f["amount"]), f["external_order_id"], f["broker_fill_id"]) for f in fills] == [
            (1000, Decimal("10000.00"), "", ""),
            (1500, Decimal("15015.00"), "", ""),
            (500, Decimal("5010.00"), "", ""),
            (800, Decimal("8024.00"), "", ""),
        ]
        assert s.call("GET", f"orders/{oid}/evidence")["total"] == 0

        # 撮合依据接口可核对生效时间、行情时间、逐档价量、费用差额、剩余股数和等待原因。
        matches = s.call("GET", f"orders/{oid}/matches")["items"]
        fill_match = next(m for m in matches if m["outcome"] == "partial")
        assert datetime.fromisoformat(fill_match["effective_at"]) == submitted_at
        assert fill_match["quote_received_at"] is not None
        assert [
            (lv["rank"], Decimal(lv["price"]), lv["visible_shares"], lv["filled_shares"]) for lv in fill_match["levels"]
        ] == [
            (1, Decimal("10.00"), 1000, 1000),
            (2, Decimal("10.01"), 1500, 1500),
            (3, Decimal("10.02"), 500, 500),
            (4, Decimal("10.03"), 800, 800),
        ]
        assert Decimal(fill_match["fee_delta"]) == Decimal("9.89")
        assert fill_match["cumulative_filled_shares"] == 3800
        assert fill_match["remaining_shares"] == 1200
        assert fill_match["waiting_reason"]

        # 现金与持仓（含 T+1）：买入扣含费现金，当日可卖股数为 0。
        unit_now = s.call("GET", f"units/{uid}")
        assert Decimal(unit_now["cash"]) == Decimal(50500) - Decimal("38049.00") - Decimal("9.89")
        # 剩余 1,200 股按 10.03 元 + 累计费用差额预占。
        assert Decimal(unit_now["reserved_cash"]) == Decimal("12036.00") + (Decimal("13.02") - Decimal("9.89"))
        (pos,) = s.call("GET", f"positions?unit_id={uid}")["items"]
        assert pos["shares"] == 3800 and pos["sellable_shares"] == 0


def test_mirror_sell_partial_cancel_t_plus_one_next_day_sell_and_zero_terminal_calls(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "mirror_sell_t1")
    fee_rule = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
    }

    # 第一天（2026-11-20 周五）：无终端买入 5,000 股，先全成 5,000 股，当日尝试卖出因 T+1 被拒。
    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "T+1买卖单元", initial_cash="60000", max_holdings=2, fee_rule=fee_rule)
        uid = unit["unit_id"]

        wf_buy = s.call("POST", "workflows", {"name": "买入图"})
        buy_wid, buy_rev = wf_buy["workflow_id"], wf_buy["revision_id"]
        saved_buy = _save_graph(
            s,
            buy_wid,
            buy_rev,
            {"src": source("auction_long"), "buy": buy_node([uid], confirmation="manual", price="10.00")},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        buy_rev = saved_buy["revision_id"]
        s.call("POST", f"workflows/{buy_wid}/resume")
        s.call("POST", f"workflows/{buy_wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{buy_wid}/authorization", {"environment": "simulated", "authorized": True})

        # 规划买 5,000 股（initial_cash=60,000，max_holdings=2 + equal_batch -> 分配全部 60,000，先减资至 50,100 精确买 5,000 股）。
        s.call("POST", f"units/{uid}/adjustments", {"cycle_id": unit["cycle_id"], "amount": "-9900"})
        rid_buy = s.run(buy_wid, buy_rev)
        (batch_buy,) = s.call("GET", f"batches?run_id={rid_buy}")["items"]
        (plan_buy,) = s.call("GET", f"plans?batch_id={batch_buy['batch_id']}")["items"]
        assert plan_buy["shares"] == 5000

        buy_order = s.call("POST", f"plans/{plan_buy['plan_id']}/confirm")
        # 分两批盘口全成 5,000 股（3,000 @ 10.00 + 2,000 @ 10.00），验证两笔 FIFO 批次。
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(3000)),)
        s.tick_market()
        assert s.call("GET", f"orders/{buy_order['order_id']}")["filled_shares"] == 3000
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(2000)),)
        s.tick_market()
        done_buy = s.call("GET", f"orders/{buy_order['order_id']}")
        assert done_buy["filled_shares"] == 5000 and done_buy["remaining_shares"] == 0
        assert done_buy["termination"] == "filled" and done_buy["reconciliation"] == "reconciled"
        assert done_buy["waiting_reason"] is None

        # 需求结束后停止额外盘口采集。
        calls_after_fill = s.quote_calls
        s.tick_market(expect_update=False)
        assert s.quote_calls == calls_after_fill

        # 当日尝试卖出：持仓可卖量为 0（T+1 禁卖）。
        wf_sell = s.call("POST", "workflows", {"name": "卖出图"})
        sell_wid, sell_rev = wf_sell["workflow_id"], wf_sell["revision_id"]
        saved_sell = _save_graph(
            s,
            sell_wid,
            sell_rev,
            {
                "pos": {"kind": "positions", "unit_ids": [uid]},
                "sell": sell_node(confirmation="manual", price="9.97"),
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        sell_rev = saved_sell["revision_id"]
        s.call("POST", f"workflows/{sell_wid}/resume")
        s.call("POST", f"workflows/{sell_wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{sell_wid}/authorization", {"environment": "simulated", "authorized": True})

        rid_sell_day1 = s.run(sell_wid, sell_rev)
        (batch_day1,) = s.call("GET", f"batches?run_id={rid_sell_day1}")["items"]
        assert s.call("GET", f"plans?batch_id={batch_day1['batch_id']}")["total"] == 0
        skips_day1 = s.call("GET", f"batches/{batch_day1['batch_id']}/skips")["items"]
        assert skips_day1 and "无合法可申报数量" in skips_day1[0]["reason"]

    # 下一交易日（2026-11-23 周一）重开并装入真实终端替身，验证次日镜像五档卖出、部分撤单与零终端调用。
    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    scene.bids[STOCK] = (BookLevel(1, Decimal("9.95"), Decimal(1000)),)
    scene.asks[STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(1000)),)
    with scene.open_sim(plugin_available=True) as s:
        # 装入终端替身后以当前状态为基线，检查模拟卖出、查询和撤单零新增终端操作。
        s.window.commands.clear()
        (pos_day2,) = s.call("GET", f"positions?unit_id={uid}")["items"]
        assert pos_day2["shares"] == 5000 and pos_day2["sellable_shares"] == 5000

        # 重启后授权自动关闭，重新开启模拟授权（不开启实盘授权）。
        s.call("PUT", f"workflows/{sell_wid}/authorization", {"environment": "simulated", "authorized": True})
        rid_sell_day2 = s.run(sell_wid, sell_rev)
        (batch_day2,) = s.call("GET", f"batches?run_id={rid_sell_day2}")["items"]
        (plan_sell,) = s.call("GET", f"plans?batch_id={batch_day2['batch_id']}")["items"]
        assert plan_sell["shares"] == 5000 and Decimal(plan_sell["limit_price"]) == Decimal("9.97")
        # 待确认不预占股份。
        assert s.call("GET", f"positions?unit_id={uid}")["items"][0]["sellable_shares"] == 5000

        cash_before_sell = Decimal(s.call("GET", f"units/{uid}")["cash"])
        sell_order = s.call("POST", f"plans/{plan_sell['plan_id']}/confirm")
        soid = sell_order["order_id"]
        assert s.call("GET", f"positions?unit_id={uid}")["items"][0]["sellable_shares"] == 0

        # 镜像买一至买五：10.00 至 9.96，各有 1,000、1,500、500、800、2,000 股；限价 9.97 应成前四档 3,800 股，余 1,200 股。
        s.bids[STOCK] = (
            BookLevel(1, Decimal("10.00"), Decimal(1000)),
            BookLevel(2, Decimal("9.99"), Decimal(1500)),
            BookLevel(3, Decimal("9.98"), Decimal(500)),
            BookLevel(4, Decimal("9.97"), Decimal(800)),
            BookLevel(5, Decimal("9.96"), Decimal(2000)),
        )
        s.tick_market()

        partial_sell = s.call("GET", f"orders/{soid}")
        assert partial_sell["filled_shares"] == 3800 and partial_sell["remaining_shares"] == 1200
        assert Decimal(partial_sell["filled_amount"]) == Decimal("37951.00")
        # 卖出累计费用：佣金 max(5, 37951*0.00025)=9.49 + 过户费 0.38 + 印花税 37951*0.0005=18.98 = 28.85。
        assert Decimal(partial_sell["calculated_fee"]) == Decimal("28.85")
        assert partial_sell["termination"] == "open" and partial_sell["waiting_reason"]

        # 卖出净收入立刻计入现金，可供再投入。
        cash_after_partial = Decimal(s.call("GET", f"units/{uid}")["cash"])
        assert cash_after_partial == cash_before_sell + Decimal("37951.00") - Decimal("28.85")

        # 核对本地查询与部分撤单（同键重放幂等），撤余释放 1,200 股预占并保留已成 3,800 股。
        assert s.call("POST", f"orders/{soid}/query")["filled_shares"] == 3800
        cancel_headers = {"Idempotency-Key": "cancel-partial-sell-1"}
        cancelled = s.http.post(f"orders/{soid}/cancel", headers=cancel_headers).json()
        assert cancelled["termination"] == "remainder_cancelled" and cancelled["reconciliation"] == "reconciled"
        assert cancelled["filled_shares"] == 3800 and cancelled["remaining_shares"] == 0
        assert cancelled["waiting_reason"] is None
        assert s.http.post(f"orders/{soid}/cancel", headers=cancel_headers).json() == cancelled

        # 撤余后剩余 1,200 股恢复可卖，并核对周期已实现盈亏。
        (pos_after_cancel,) = s.call("GET", f"positions?unit_id={uid}")["items"]
        assert pos_after_cancel["shares"] == 1200 and pos_after_cancel["sellable_shares"] == 1200
        (cycle,) = s.call("GET", f"units/{uid}/cycles")["items"]
        # 买 5,000 @ 10.00 含费总成本 = 50,000 + (12.50 + 0.50) = 50,013.00；FIFO 售出 3,800 股含费成本为 38,009.88。
        assert Decimal(cycle["realized_pnl"]) == Decimal("37951.00") - Decimal("28.85") - Decimal("38009.88")

        # 终端零操作（不含因模拟发起的下单、撤单或查询）。
        assert s.window.commands == []


def test_cross_unit_independence_deduplication_reliable_sequence_and_invalid_events(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "market_identity")
    original_asks = (BookLevel(1, Decimal("10.00"), Decimal(1000)),)
    scene.asks[STOCK] = original_asks
    with scene.open_sim(plugin_available=False) as s:
        u1 = _create_sim_unit(s, "单元甲", initial_cash="60000", max_holdings=1)
        u2 = _create_sim_unit(s, "单元乙", initial_cash="60000", max_holdings=1)
        uid1, uid2 = u1["unit_id"], u2["unit_id"]

        wf = s.call("POST", "workflows", {"name": "双单元对比"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {"src": source("auction_long"), "buy": buy_node([uid1, uid2], confirmation="manual", price="10.01")},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]}
        o1 = s.call("POST", f"plans/{plans[uid1]['plan_id']}/confirm")["order_id"]
        o2 = s.call("POST", f"plans/{plans[uid2]['plan_id']}/confirm")["order_id"]

        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 0
        s.asks[STOCK] = (BookLevel(1, Decimal("10.02"), Decimal(1000)),)
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 0
        s.asks[STOCK] = original_asks
        s.tick_market()
        s.tick_market()
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 1000
        assert s.call("GET", f"orders/{o2}")["filled_shares"] == 1000

    # 重开后继续采集相同盘口，不得重复提供流动性。
    with scene.open_sim(plugin_available=False) as s:
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 1000
        assert s.call("GET", f"orders/{o2}")["filled_shares"] == 1000

        # 建立可靠序号基线（同价同量首次出现序号仍按重复盘口处理），随后递增序号可再次按同价同量成交。
        s.sequence[STOCK] = 10
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 1000
        assert s.call("GET", f"orders/{o2}")["filled_shares"] == 1000

        s.sequence[STOCK] = 11
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 2000
        assert s.call("GET", f"orders/{o2}")["filled_shares"] == 2000

        # 乱序序号、过期市场时间、错日盘口均被排除，不得新增成交。
        s.sequence[STOCK] = 10
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 2000
        assert "倒退" in (s.call("GET", f"orders/{o1}")["waiting_reason"] or "")

        s.source_time[STOCK] = s.clock.now() - timedelta(seconds=10)
        s.sequence[STOCK] = 12
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 2000
        assert "有效窗口" in (s.call("GET", f"orders/{o1}")["waiting_reason"] or "")

        def wrong_day_quote(security: Security, deadline: datetime) -> Quote:
            now = s.clock.now()
            bad_stamp = Stamp(uuid4().hex, now, None, date(2026, 11, 19), "offline_market", sequence=13)
            return Quote(
                security=security,
                stamp=bad_stamp,
                last=Decimal("10.00"),
                open=Decimal("10.00"),
                previous_close=Decimal("10.00"),
                change_pct=Decimal(0),
                upper_limit=Decimal("11.00"),
                lower_limit=Decimal("9.00"),
                bids=(BookLevel(1, Decimal("9.99"), Decimal(1000)),),
                asks=(BookLevel(1, Decimal("10.00"), Decimal(1000)),),
                book_stamp=bad_stamp,
                high=Decimal("10.00"),
                volume_shares=Decimal(100000),
                amount=Decimal(1000000),
                low=Decimal("10.00"),
                problems=(),
            )

        s.quote_override = wrong_day_quote
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 2000
        assert s.call("GET", f"orders/{o2}")["filled_shares"] == 2000


def test_same_unit_multiple_orders_share_visible_liquidity_while_other_unit_is_independent(tmp_path: Path) -> None:
    """
    同虚拟单元多笔开放委托共享同一市场行情更新的可见量，另一虚拟单元独立享有完整可见量。
    """
    from typing import cast

    from contracts.common import PositionKey
    from contracts.data import MarketUpdate
    from contracts.execution import Order, Plan
    from contracts.ledger import FeeRule
    from contracts.workflows import Pricing, TradeRule
    from execution_rules.service import WorkbenchExecution
    from portfolio.ledger import WorkbenchLedger

    scene = MatchingScene(tmp_path / "same_unit_shared")
    with scene.open_sim(plugin_available=False) as s:
        u1 = _create_sim_unit(s, "共享流动性单元", initial_cash="50000", max_holdings=3)
        u2 = _create_sim_unit(s, "独立对比单元", initial_cash="50000", max_holdings=3)
        execution = cast(WorkbenchExecution, s.http.app.state.execution)  # type: ignore[union-attr]
        ledger = cast(WorkbenchLedger, s.http.app.state.ledger)  # type: ignore[union-attr]
        fee_rule = FeeRule(Decimal("0.00025"), Decimal(5), Decimal("0.00001"), Decimal("0.0005"))
        now = s.clock.now()
        today = now.astimezone(BEIJING).date()

        def seed_open_buy(unit: dict[str, Any], shares: int, tag: str) -> str:
            plan = Plan(
                plan_id=f"plan-{tag}",
                batch_id=f"batch-{tag}",
                intent_ids=(f"intent-{tag}",),
                main_node_id="buy",
                position=PositionKey(unit["unit_id"], STOCK),
                side="buy",
                limit_price=Decimal("10.01"),
                shares=shares,
                estimated_fee=ledger.cumulative_fee(fee_rule, "buy", Decimal("10.01") * shares),
                fee_rule=fee_rule,
                rule=TradeRule(1, Pricing("fixed", price=Decimal("10.01"))),
                input_ids=(),
                generated_at=now,
                deadline=now + timedelta(seconds=60),
                status="submitted",
                reason=None,
                cycle_id=unit["cycle_id"],
                environment="simulated",
            )
            order = Order(
                f"order-{tag}",
                plan.plan_id,
                None,
                "not_sent",
                "accepted",
                "open",
                "none",
                0,
                Decimal(0),
                Decimal(0),
                "tracking",
                environment="simulated",
                effective_at=now,
                remaining_shares=shares,
                waiting_reason="等待生效后的新有效行情",
            )
            with execution.uow.write() as tx:
                execution.store.save_plan(tx, plan)
                ledger.store.create_reservation(
                    tx,
                    reservation=Reservation(
                        reservation_id=f"res-{tag}",
                        order_id=order.order_id,
                        position=plan.position,
                        cash=plan.limit_price * shares + plan.estimated_fee,
                        shares=0,
                        status="active",
                    ),
                    plan=plan,
                )
                execution.store.save_order(tx, order)
                execution.store.insert_origin(tx, order.order_id, today)
            return order.order_id

        o1a = seed_open_buy(u1, 600, "u1a")
        o1b = seed_open_buy(u1, 800, "u1b")
        o2a = seed_open_buy(u2, 1000, "u2a")

        observed = now + timedelta(seconds=1)
        stamp = Stamp("imp-1", observed, observed, today, "offline_market", sequence=1)
        update = MarketUpdate(
            security=STOCK,
            observed_at=observed,
            status="new",
            update_id="upd-shared-1",
            stamp=stamp,
            bids=(BookLevel(1, Decimal("9.99"), Decimal(1000)),),
            asks=(BookLevel(1, Decimal("10.00"), Decimal(1000)),),
        )
        with execution.uow.write() as tx:
            execution.consume_market_update(tx, update)

        # 单元一两笔委托共享卖一 1,000 股：第一笔成 600 股，第二笔只剩 400 股可成（合计 1,000 股）；单元二独立全成 1,000 股。
        assert s.call("GET", f"orders/{o1a}")["filled_shares"] == 600
        assert s.call("GET", f"orders/{o1a}")["termination"] == "filled"
        order_1b = s.call("GET", f"orders/{o1b}")
        assert order_1b["filled_shares"] == 400 and order_1b["remaining_shares"] == 400
        assert s.call("GET", f"orders/{o2a}")["filled_shares"] == 1000
        assert s.call("GET", f"orders/{o2a}")["termination"] == "filled"

        # 重复分发同一 update_id 不得再次消耗或入账。
        with execution.uow.write() as tx:
            execution.consume_market_update(tx, update)
        assert s.call("GET", f"orders/{o1b}")["filled_shares"] == 400


def test_limit_seals_suspension_minimum_commission_once_zero_fill_zero_fee_and_cancel_window(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "seals_suspension_fees")
    fee_rule = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
    }
    with scene.open_sim(plugin_available=False) as s:
        u_buy = _create_sim_unit(s, "涨停与停牌买入", initial_cash="5500", max_holdings=1, fee_rule=fee_rule)
        u_zero = _create_sim_unit(s, "零成交撤单", initial_cash="5500", max_holdings=1, fee_rule=fee_rule)
        uid_buy, uid_zero = u_buy["unit_id"], u_zero["unit_id"]

        wf = s.call("POST", "workflows", {"name": "封板停牌与最低佣金"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {"src": source("auction_long"), "buy": buy_node([uid_buy, uid_zero], confirmation="manual", price="11.00")},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]}
        assert plans[uid_buy]["shares"] == 400

        # 确认前若证券停牌，重验必须拒绝并失效计划，且不预占。
        s.suspended[STOCK] = True
        s.clock.at += timedelta(seconds=6)
        resp_susp = s.http.post(f"plans/{plans[uid_zero]['plan_id']}/confirm")
        assert resp_susp.is_error and "停牌" in resp_susp.json()["message"]
        assert Decimal(s.call("GET", f"units/{uid_zero}")["reserved_cash"]) == 0
        s.suspended[STOCK] = False
        s.clock.at += timedelta(seconds=6)

        # 恢复非停牌后确认 u_buy（以及新生成并确认 u_zero 用于零成交撤单测试）。
        o_buy = s.call("POST", f"plans/{plans[uid_buy]['plan_id']}/confirm")["order_id"]
        # 重复确认返回同一原单且不重复预占。
        assert s.call("POST", f"plans/{plans[uid_buy]['plan_id']}/confirm")["order_id"] == o_buy

        # 1. 涨停封板（卖盘为空、仅买一 11.00）：买单继续挂单等待。
        s.bids[STOCK] = (BookLevel(1, Decimal("11.00"), Decimal(50000)),)
        s.asks[STOCK] = ()
        s.tick_market()
        sealed_order = s.call("GET", f"orders/{o_buy}")
        assert sealed_order["filled_shares"] == 0 and sealed_order["remaining_shares"] == 400
        assert "卖盘无可见对手盘" in (sealed_order["waiting_reason"] or "")

        s.asks[STOCK] = (BookLevel(1, Decimal("11.00"), Decimal(0)),)
        s.tick_market()
        zero_volume = s.call("GET", f"orders/{o_buy}")
        assert zero_volume["filled_shares"] == 0 and "股数为零" in zero_volume["waiting_reason"]
        assert s.call("GET", f"orders/{o_buy}/matches")["items"][-1]["waiting_reason"] == zero_volume["waiting_reason"]

        # 2. 盘中停牌（即使盘口非空）：不撮合且记录停牌等待原因。
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(200)),)
        s.suspended[STOCK] = True
        s.tick_market(step_seconds=6)
        susp_order = s.call("GET", f"orders/{o_buy}")
        assert susp_order["filled_shares"] == 0
        assert "停牌" in (susp_order["waiting_reason"] or "")

        # 3. 复牌后分三笔小额成交共 400 股（100@10.00 + 100@10.00 + 200@10.00 = 4,000 元）：
        # 最低佣金 5 元整单只收一次，总费用 = 5.00 + 0.04 = 5.04（不是 3 * 5 = 15）。
        s.suspended[STOCK] = False
        s.sequence[STOCK] = 1
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(100)),)
        s.tick_market(step_seconds=6)
        assert s.call("GET", f"orders/{o_buy}")["filled_shares"] == 100
        assert Decimal(s.call("GET", f"orders/{o_buy}")["calculated_fee"]) == Decimal("5.01")

        s.sequence[STOCK] = 2
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(100)),)
        s.tick_market()
        assert s.call("GET", f"orders/{o_buy}")["filled_shares"] == 200
        assert Decimal(s.call("GET", f"orders/{o_buy}")["calculated_fee"]) == Decimal("5.02")

        s.sequence[STOCK] = 3
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(200)),)
        s.tick_market()
        done_order = s.call("GET", f"orders/{o_buy}")
        assert done_order["filled_shares"] == 400 and done_order["termination"] == "filled"
        assert Decimal(done_order["calculated_fee"]) == Decimal("5.04")

        # 4. 零成交撤单：验证非可撤时段（午休）拒撤、恢复可撤时段后立即撤单且零费用。
        rid2 = s.run(wid, rev)
        (batch2,) = s.call("GET", f"batches?run_id={rid2}")["items"]
        (plan_zero,) = [
            p
            for p in s.call("GET", f"plans?batch_id={batch2['batch_id']}")["items"]
            if p["position"]["unit_id"] == uid_zero
        ]
        o_zero = s.call("POST", f"plans/{plan_zero['plan_id']}/confirm")["order_id"]

        # 午休 11:35 禁撤。
        s.clock.at = s.clock.at.replace(hour=11, minute=35, second=0)
        deny = s.http.post(f"orders/{o_zero}/cancel", headers={"Idempotency-Key": "cancel-lunch"})
        assert deny.is_error and deny.json()["code"] == "blocked"
        assert s.call("GET", f"orders/{o_zero}")["termination"] == "open"

        # 下午 13:05 连续竞价可撤，立即撤单、释放全部预占，零成交零费用。
        s.clock.at = s.clock.at.replace(hour=13, minute=5, second=0)
        cancelled = s.call("POST", f"orders/{o_zero}/cancel")
        assert cancelled["termination"] == "remainder_cancelled" and Decimal(cancelled["calculated_fee"]) == 0
        u_zero_now = s.call("GET", f"units/{uid_zero}")
        assert Decimal(u_zero_now["cash"]) == Decimal(5500) and Decimal(u_zero_now["reserved_cash"]) == 0

    # 5. 次日跌停封板卖出：买盘为空（跌停封板）时卖单挂单等待；打开跌停出现买盘后成交。
    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    scene.bids[STOCK] = ()
    scene.asks[STOCK] = (BookLevel(1, Decimal("9.00"), Decimal(50000)),)
    with scene.open_sim(plugin_available=False) as s:
        wf_s = s.call("POST", "workflows", {"name": "跌停卖出"})
        swid, srev = wf_s["workflow_id"], wf_s["revision_id"]
        saved_s = _save_graph(
            s,
            swid,
            srev,
            {
                "pos": {"kind": "positions", "unit_ids": [uid_buy]},
                "sell": sell_node(confirmation="manual", price="9.00"),
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        srev = saved_s["revision_id"]
        s.call("POST", f"workflows/{swid}/resume")
        s.call("POST", f"workflows/{swid}/entries/entry/resume")
        s.call("PUT", f"workflows/{swid}/authorization", {"environment": "simulated", "authorized": True})

        rid_s = s.run(swid, srev)
        (batch_s,) = s.call("GET", f"batches?run_id={rid_s}")["items"]
        (plan_s,) = s.call("GET", f"plans?batch_id={batch_s['batch_id']}")["items"]
        o_sell = s.call("POST", f"plans/{plan_s['plan_id']}/confirm")["order_id"]

        s.sequence[STOCK] = 20
        s.tick_market()
        s.sequence[STOCK] = 21
        s.tick_market()
        waiting_sell = s.call("GET", f"orders/{o_sell}")
        assert waiting_sell["filled_shares"] == 0 and waiting_sell["remaining_shares"] == 400
        assert "买盘无可见对手盘" in (waiting_sell["waiting_reason"] or "")

        # 打开跌停出现买一 9.00 x 400 -> 立即全成。
        s.sequence[STOCK] = 22
        s.bids[STOCK] = (BookLevel(1, Decimal("9.00"), Decimal(400)),)
        s.tick_market()
        done_sell = s.call("GET", f"orders/{o_sell}")
        assert done_sell["filled_shares"] == 400 and done_sell["termination"] == "filled"


def test_plan_expiry_pause_revoke_and_reset_isolation_with_late_events(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "lifecycle_and_reset")
    with scene.open_sim(plugin_available=False) as s:
        u_keep = _create_sim_unit(s, "持续运行单元", initial_cash="20000", max_holdings=1)
        u_reset = _create_sim_unit(s, "待重置单元", initial_cash="20000", max_holdings=1)
        uid_keep, uid_reset = u_keep["unit_id"], u_reset["unit_id"]

        wf = s.call("POST", "workflows", {"name": "生命周期与重置隔离"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("auction_long"),
                "buy": buy_node([uid_keep, uid_reset], confirmation="manual", price="10.01"),
            },
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]}
        o_keep = s.call("POST", f"plans/{plans[uid_keep]['plan_id']}/confirm")["order_id"]
        o_reset = s.call("POST", f"plans/{plans[uid_reset]['plan_id']}/confirm")["order_id"]

        # 1. 让计划超期、暂停工作流入口并撤销模拟授权：已生效委托继续正常撮合！
        s.clock.at += timedelta(seconds=120)
        s.call("POST", f"workflows/{wid}/entries/entry/pause")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": False})

        # 2. 重置 u_reset：终止其活动委托并释放预占；随后恢复新周期。
        fresh_reset = s.call(
            "POST", f"units/{uid_reset}/reset", {"cycle_id": u_reset["cycle_id"], "initial_cash": "30000"}
        )
        assert s.call("GET", f"orders/{o_reset}")["termination"] == "remainder_cancelled"
        assert s.call("GET", f"orders/{o_reset}")["remaining_shares"] == 0
        s.call("POST", f"units/{uid_reset}/resume", {"cycle_id": fresh_reset["cycle_id"]})

        # 旧计划在重置后即使已恢复提交也不能再次确认。
        assert s.http.post(f"plans/{plans[uid_reset]['plan_id']}/confirm").is_success  # 幂等返回已终结旧单
        assert s.call("GET", f"orders/{o_reset}")["termination"] == "remainder_cancelled"

        # 3. 此时新行情到达：u_keep 的生效委托在计划到期/暂停/撤权后仍正常成交；u_reset 新周期零影响。
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(500)),)
        s.tick_market()
        assert s.call("GET", f"orders/{o_keep}")["filled_shares"] == 500
        assert s.call("GET", f"orders/{o_reset}")["filled_shares"] == 0
        assert Decimal(s.call("GET", f"units/{uid_reset}")["cash"]) == Decimal(30000)
        assert s.call("GET", f"positions?unit_id={uid_reset}")["total"] == 0


def test_atomic_rollback_and_replay_idempotency_on_commit_faults(tmp_path: Path) -> None:
    """
    注入提交前与提交后故障：验证成交身份、行情消耗、委托进度、费用、现金、持仓与预占共同提交或回滚，且重试不重复入账。
    """
    from sqlite3 import OperationalError
    from typing import cast

    import pytest

    from contracts.data import MarketUpdate
    from execution_rules.service import WorkbenchExecution
    from tests.test_execution_faults import FaultyDriver

    scene = MatchingScene(tmp_path / "fault_rollback")
    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "原子回滚单元", initial_cash="50500", max_holdings=1)
        uid = unit["unit_id"]

        wf = s.call("POST", "workflows", {"name": "原子故障验证"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {"src": source("auction_long"), "buy": buy_node([uid], confirmation="manual", price="10.03")},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        oid = order["order_id"]

        execution = cast(WorkbenchExecution, s.http.app.state.execution)  # type: ignore[union-attr]
        cash_before = Decimal(s.call("GET", f"units/{uid}")["cash"])
        reserved_before = Decimal(s.call("GET", f"units/{uid}")["reserved_cash"])

        observed = s.clock.now() + timedelta(seconds=1)
        stamp = Stamp(
            "fault-imp", observed, observed, observed.astimezone(BEIJING).date(), "offline_market", sequence=1
        )
        update = MarketUpdate(
            security=STOCK,
            observed_at=observed,
            status="new",
            update_id="upd-atomic-1",
            stamp=stamp,
            bids=(BookLevel(1, Decimal("9.99"), Decimal(1000)),),
            asks=(
                BookLevel(1, Decimal("10.00"), Decimal(1000)),
                BookLevel(2, Decimal("10.01"), Decimal(1500)),
            ),
        )

        # 1. 提交前异常：整笔撮合全部回滚，委托、成交、消耗、现金、持仓、预占均未变动。
        faulty_before = FaultyDriver(execution.uow, "before")
        with pytest.raises(OperationalError, match="提交前中断"), faulty_before.write() as tx:
            execution.consume_market_update(tx, update)

        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 0
        assert s.call("GET", f"orders/{oid}/fills")["total"] == 0
        assert s.call("GET", f"orders/{oid}/matches")["total"] == 0
        assert s.call("GET", f"positions?unit_id={uid}")["total"] == 0
        unit_after_rollback = s.call("GET", f"units/{uid}")
        assert Decimal(unit_after_rollback["cash"]) == cash_before
        assert Decimal(unit_after_rollback["reserved_cash"]) == reserved_before

        # 2. 提交后回执丢失：事务已提交；重放同一事件不得重复入账。
        faulty_after = FaultyDriver(execution.uow, "after")
        with pytest.raises(OperationalError, match="回执丢失"), faulty_after.write() as tx:
            execution.consume_market_update(tx, update)

        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 2500
        assert s.call("GET", f"orders/{oid}/fills")["total"] == 2
        cash_after_commit = Decimal(s.call("GET", f"units/{uid}")["cash"])

        # 再次重放相同 update_id：完全幂等，零重复入账。
        with execution.uow.write() as tx:
            execution.consume_market_update(tx, update)
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 2500
        assert s.call("GET", f"orders/{oid}/fills")["total"] == 2
        assert Decimal(s.call("GET", f"units/{uid}")["cash"]) == cash_after_commit


def test_auto_submit_odd_lot_sell_clearing_and_confirm_revalidation(tmp_path: Path) -> None:
    """
    验证自动提交模拟单立即生效并撮合、确认时重验定价依据、以及零股持仓清仓卖出的共用规则。
    """
    scene = MatchingScene(tmp_path / "auto_odd_lot")
    scene.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(1000)),)
    with scene.open_sim(plugin_available=False) as s:
        u_auto = _create_sim_unit(s, "自动提交单元", initial_cash="5000", max_holdings=1)
        u_recheck = _create_sim_unit(s, "重验定价单元", initial_cash="5000", max_holdings=1)
        uid_auto, uid_recheck = u_auto["unit_id"], u_recheck["unit_id"]

        wf = s.call("POST", "workflows", {"name": "自动提交与定价重验"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("auction_long"),
                "buy_auto": buy_node([uid_auto], confirmation="auto", priority=1, price="10.01"),
                "buy_ask1": {
                    "kind": "buy",
                    "unit_ids": [uid_recheck],
                    "rule": {
                        "priority": 2,
                        "pricing": {"mode": "ask", "rank": 1},
                        "confirmation": "manual",
                        "opening_auction": False,
                        "closing_auction": False,
                        "pre_submit": False,
                    },
                },
            },
            [("src", "buy_auto"), ("src", "buy_ask1")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]}

        # 等待自动提交模拟计划在本地生效。
        end = monotonic() + 5.0
        auto_order = None
        while monotonic() < end:
            items = s.call("GET", f"orders?plan_id={plans[uid_auto]['plan_id']}")["items"]
            if items:
                auto_order = items[0]
                break
            sleep(0.02)
        assert auto_order is not None and auto_order["acceptance"] == "accepted" and auto_order["termination"] == "open"
        auto_oid = auto_order["order_id"]

        # 确认前卖一价从 10.00 变为 10.02：重验固定限价必须拒绝并失效该待确认计划。
        s.asks[STOCK] = (BookLevel(1, Decimal("10.02"), Decimal(1000)),)
        s.clock.at += timedelta(seconds=6)
        rejected = s.http.post(f"plans/{plans[uid_recheck]['plan_id']}/confirm")
        assert rejected.is_error and "定价依据已变更" in rejected.json()["message"]
        assert Decimal(s.call("GET", f"units/{uid_recheck}")["reserved_cash"]) == 0

        # 给自动提交买单提供 150 股零股可见卖盘 -> 逐档部分成交 150 股（不要求成交量按 100 股步长），随后撤余留下 150 股零股持仓。
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(150)),)
        s.tick_market()
        part = s.call("GET", f"orders/{auto_oid}")
        assert part["filled_shares"] == 150 and part["remaining_shares"] == plans[uid_auto]["shares"] - 150
        s.call("POST", f"orders/{auto_oid}/cancel")

    # 次交易日：卖出全部 150 股零股（满足零股清仓例外），并在买一 10.05 x 150 成交清仓。
    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    scene.bids[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(100)),)
    scene.asks[STOCK] = (BookLevel(1, Decimal("10.06"), Decimal(100)),)
    with scene.open_sim(plugin_available=False) as s:
        wf_s = s.call("POST", "workflows", {"name": "零股清仓卖出"})
        swid, srev = wf_s["workflow_id"], wf_s["revision_id"]
        saved_s = _save_graph(
            s,
            swid,
            srev,
            {
                "pos": {"kind": "positions", "unit_ids": [uid_auto]},
                "sell": sell_node(confirmation="manual", price="10.05"),
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        srev = saved_s["revision_id"]
        s.call("POST", f"workflows/{swid}/resume")
        s.call("POST", f"workflows/{swid}/entries/entry/resume")
        s.call("PUT", f"workflows/{swid}/authorization", {"environment": "simulated", "authorized": True})

        rid_s = s.run(swid, srev)
        (batch_s,) = s.call("GET", f"batches?run_id={rid_s}")["items"]
        (plan_s,) = s.call("GET", f"plans?batch_id={batch_s['batch_id']}")["items"]
        assert plan_s["shares"] == 150
        soid = s.call("POST", f"plans/{plan_s['plan_id']}/confirm")["order_id"]

        s.bids[STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(150)),)
        s.tick_market()
        done = s.call("GET", f"orders/{soid}")
        assert done["filled_shares"] == 150 and done["termination"] == "filled"
        assert s.call("GET", f"positions?unit_id={uid_auto}")["total"] == 0
