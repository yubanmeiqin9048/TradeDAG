"""
通过工作台公开 HTTP 接口、可控时钟、主动唤醒调度与持久化重开验证集合竞价、交易时段与模拟委托恢复（#261）。
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient

from app.host import open_workbench
from app.plugin_api import Plugin
from contracts.common import Problem, Security
from contracts.data import AuctionResult, AuctionSession, BookLevel, Stamp, auction_at
from tests.test_mixed_workflows import _save_graph
from tests.test_simulated_matching import MatchingScene, _create_sim_unit
from tests.test_trading_journeys import BASE, source

BEIJING = timezone(timedelta(hours=8))
DAY1 = date(2026, 11, 20)  # 周五（交易日）
DAY2 = date(2026, 11, 23)  # 周一（次交易日）
MORNING_STOCK = Security("SZ", "000002")  # Scene 中 morning_star 来源固定返回 000002


def _at(day: date, hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=BEIJING)


def _buy_node(
    unit_ids: list[str],
    *,
    price: str,
    confirmation: str = "manual",
    priority: int = 1,
    opening_auction: bool = False,
    closing_auction: bool = False,
    pre_submit: bool = False,
) -> dict[str, Any]:
    return {
        "kind": "buy",
        "unit_ids": unit_ids,
        "rule": {
            "priority": priority,
            "pricing": {"mode": "fixed", "price": price},
            "confirmation": confirmation,
            "opening_auction": opening_auction,
            "closing_auction": closing_auction,
            "pre_submit": pre_submit,
        },
    }


def _sell_node(
    *,
    price: str,
    confirmation: str = "manual",
    priority: int = 1,
    opening_auction: bool = False,
    closing_auction: bool = False,
    pre_submit: bool = False,
) -> dict[str, Any]:
    return {
        "kind": "sell",
        "rule": {
            "priority": priority,
            "pricing": {"mode": "fixed", "price": price},
            "confirmation": confirmation,
            "opening_auction": opening_auction,
            "closing_auction": closing_auction,
            "pre_submit": pre_submit,
        },
    }


class AuctionScene(MatchingScene):
    """
    支持开收盘集合竞价最终价量定制、调用计数、精确时刻推进与持久化重开的模拟场景。
    """

    def __init__(self, path: Path, *, start: datetime | None = None) -> None:
        super().__init__(path)
        self.morning_codes = ["000001"]
        if start is not None:
            self.clock.at = start
        self.auctions: dict[
            tuple[Security, AuctionSession],
            tuple[Decimal | None, int | None, Problem | None]
            | Callable[[Security, date, AuctionSession, datetime], AuctionResult]
            | BaseException,
        ] = {}
        self.auction_calls: list[tuple[Security, date, AuctionSession]] = []

        scene_ref = self

        def custom_auction(
            security: Security, day: date, session: AuctionSession, deadline: datetime, *, stop: Any = None
        ) -> AuctionResult:
            scene_ref.auction_calls.append((security, day, session))
            spec = scene_ref.auctions.get((security, session))
            if isinstance(spec, BaseException):
                raise spec
            if spec is not None and not isinstance(spec, tuple):
                return spec(security, day, session, deadline)
            now = scene_ref.clock.now()
            at = auction_at(day, session)
            stamp = Stamp(uuid4().hex, now, at, day, "offline_market")
            if spec is None:
                return AuctionResult(
                    security,
                    stamp,
                    session,
                    None,
                    None,
                    Problem("missing_input", "行情来源未返回最终竞价结果。", subject=security),
                )
            price, shares, problem = spec
            return AuctionResult(security, stamp, session, price, shares, problem)

        self.market_capability.auction = custom_auction  # type: ignore[method-assign]

    @contextmanager
    def open_sim(self, *, plugin_available: bool = False):
        self.scheduler_wake.clear()
        injected: tuple[type[Plugin], ...] = (
            (self.plugin, self.sources_plugin, self.market_plugin)
            if plugin_available
            else (self.sources_plugin, self.market_plugin)
        )
        with (
            open_workbench(
                self.path,
                port=9001,
                clock=self.clock,
                plugins=injected,
                scheduler_wake=self.scheduler_wake,
                scheduler_interval=3600,
                synchronous="OFF",
            ) as app,
            TestClient(
                app, base_url=BASE + "/api/workbench/", client=("127.0.0.1", 1122), headers={"Origin": BASE}
            ) as http,
        ):
            self.http = http
            yield self

    def tick_at(
        self,
        target: datetime,
        *,
        security: Security = MORNING_STOCK,
        expect_update: bool = True,
    ) -> dict[str, Any] | None:
        self.clock.at = target
        self.wake_scheduler()
        end = monotonic() + 5.0
        while monotonic() < end:
            status = next(item for item in self.call("GET", "status") if item["service"] == "scheduler")
            assert status["state"] != "failed", status
            if status["checked_at"] and datetime.fromisoformat(status["checked_at"]) == target:
                latest = self.call("GET", f"market/updates/{security.market}/{security.code}")
                if not expect_update:
                    return latest
                if latest and datetime.fromisoformat(latest["observed_at"]) >= target:
                    return latest
            sleep(0.01)
        raise AssertionError(f"等待行情调度完成超时: {target.isoformat()}")

    def run_now(self, workflow_id: str, revision_id: str, entry: str = "entry") -> str:
        rid = self.run(workflow_id, revision_id, entry=entry, wait=False)
        self.wait_run(rid, advance_clock=False)
        return rid


def test_open_auction_boundaries_pre_submit_price_rules_and_continuous_carryover(tmp_path: Path) -> None:
    """
    验证 09:15–09:20 可报可撤、09:20–09:25 可报禁撤不排队、09:25 开盘竞价（含等价与不合格限价及余量延续）、
    09:25–09:30 预提交等待开市不参与 09:25 竞价，以及 09:30 进入连续竞价撮合（含次日卖出开盘竞价）。
    """
    scene = AuctionScene(tmp_path / "open_boundaries", start=_at(DAY1, 9, 16, 0))
    scene.bids[MORNING_STOCK] = ()
    scene.asks[MORNING_STOCK] = ()
    fee_rule = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
    }

    with scene.open_sim(plugin_available=False) as s:
        u_cancel = _create_sim_unit(s, "可撤单元", initial_cash="11000", max_holdings=1, fee_rule=fee_rule)
        u_equal = _create_sim_unit(s, "等价限价单元", initial_cash="11000", max_holdings=1, fee_rule=fee_rule)
        u_low = _create_sim_unit(s, "低限价单元", initial_cash="11000", max_holdings=1, fee_rule=fee_rule)
        u_high = _create_sim_unit(s, "高限价部分成单元", initial_cash="32000", max_holdings=1, fee_rule=fee_rule)
        u_pre = _create_sim_unit(s, "预提交单元", initial_cash="11000", max_holdings=1, fee_rule=fee_rule)

        wf = s.call("POST", "workflows", {"name": "开盘竞价买入"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("morning_star"),
                "buy_cancel": _buy_node([u_cancel["unit_id"]], price="10.20", priority=1, opening_auction=True),
                "buy_equal": _buy_node([u_equal["unit_id"]], price="10.10", priority=2, opening_auction=True),
                "buy_low": _buy_node([u_low["unit_id"]], price="10.05", priority=3, opening_auction=True),
                "buy_high": _buy_node([u_high["unit_id"]], price="10.30", priority=4, opening_auction=True),
            },
            [("src", "buy_cancel"), ("src", "buy_equal"), ("src", "buy_low"), ("src", "buy_high")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        # 09:16 报单：四个单元在开盘集合竞价时段提交。
        rid = s.run_now(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]}
        o_cancel = s.call("POST", f"plans/{plans[u_cancel['unit_id']]['plan_id']}/confirm")["order_id"]
        o_equal = s.call("POST", f"plans/{plans[u_equal['unit_id']]['plan_id']}/confirm")["order_id"]
        o_low = s.call("POST", f"plans/{plans[u_low['unit_id']]['plan_id']}/confirm")["order_id"]
        o_high = s.call("POST", f"plans/{plans[u_high['unit_id']]['plan_id']}/confirm")["order_id"]

        # 09:15–09:20 可撤单：09:18 撤掉 u_cancel，立即释放预占，不参与 09:25 开盘竞价。
        s.clock.at = _at(DAY1, 9, 18, 0)
        cancelled = s.call("POST", f"orders/{o_cancel}/cancel")
        assert cancelled["termination"] == "remainder_cancelled" and cancelled["reconciliation"] == "reconciled"
        assert Decimal(s.call("GET", f"units/{u_cancel['unit_id']}")["reserved_cash"]) == 0

        # 09:20–09:25 禁撤：09:21 尝试撤单必须明确拒绝且不排队。
        s.clock.at = _at(DAY1, 9, 21, 0)
        denied = s.http.post(f"orders/{o_equal}/cancel", headers={"Idempotency-Key": "deny-0921"})
        assert denied.status_code >= 400 and denied.json()["code"] == "blocked"
        assert "09:20" in denied.json()["message"] or "不可撤单" in denied.json()["message"]
        still_open = s.call("GET", f"orders/{o_equal}")
        assert still_open["termination"] == "open" and still_open["cancel_state"] == "none"

        # 09:21 集合竞价未结束前不触发连续撮合也不读取竞价结果。
        calls_before = s.quote_calls
        s.tick_at(_at(DAY1, 9, 22, 0), expect_update=False)
        assert s.quote_calls == calls_before and s.auction_calls == []

        # 09:25:00 开盘集合竞价：最终成交价 10.10，最终成交量 1,500 股。
        # - u_cancel 已撤单 -> 0 股；
        # - u_equal 限价 10.10 == 10.10，买 1,000 股 -> 按 10.10 全成 1,000 股；
        # - u_low 限价 10.05 < 10.10 -> 不成交，余量 1,000 股进入连续竞价；
        # - u_high 限价 10.30 > 10.10，买 3,100 股 -> 按最终价 10.10 成交 1,500 股（不超场次量），余 1,600 股进入连续竞价。
        s.auctions[(MORNING_STOCK, "open")] = (Decimal("10.10"), 1500, None)
        s.tick_at(_at(DAY1, 9, 25, 0))

        assert s.call("GET", f"orders/{o_cancel}")["filled_shares"] == 0
        eq = s.call("GET", f"orders/{o_equal}")
        assert eq["filled_shares"] == 1000 and Decimal(eq["filled_amount"]) == Decimal("10100.00")
        assert eq["termination"] == "filled" and eq["reconciliation"] == "reconciled"
        eq_matches = s.call("GET", f"orders/{o_equal}/matches")["items"]
        assert len(eq_matches) == 1
        assert eq_matches[0]["mode"] == "open_auction" and eq_matches[0]["outcome"] == "filled"
        assert Decimal(eq_matches[0]["auction_price"]) == Decimal("10.10")
        assert eq_matches[0]["auction_shares"] == 1500

        low = s.call("GET", f"orders/{o_low}")
        assert low["filled_shares"] == 0 and low["remaining_shares"] == 1000 and low["termination"] == "open"
        low_matches = s.call("GET", f"orders/{o_low}/matches")["items"]
        assert low_matches[-1]["mode"] == "open_auction" and low_matches[-1]["outcome"] == "waiting"
        assert Decimal(low_matches[-1]["auction_price"]) == Decimal("10.10")

        high = s.call("GET", f"orders/{o_high}")
        assert high["filled_shares"] == 1500 and Decimal(high["filled_amount"]) == Decimal("15150.00")
        assert high["remaining_shares"] == plans[u_high["unit_id"]]["shares"] - 1500
        assert high["termination"] == "open"
        high_matches = s.call("GET", f"orders/{o_high}/matches")["items"]
        assert high_matches[-1]["mode"] == "open_auction" and high_matches[-1]["outcome"] == "partial"

        # 09:26 预提交窗口（09:25–09:30）：允许预提交，但不参与 09:25 开盘竞价，且 09:25–09:30 不可撤单。
        s.clock.at = _at(DAY1, 9, 26, 0)
        wf_pre = s.call("POST", "workflows", {"name": "预提交买入"})
        pwid, prev = wf_pre["workflow_id"], wf_pre["revision_id"]
        saved_pre = _save_graph(
            s,
            pwid,
            prev,
            {
                "src": source("morning_star"),
                "buy_pre": _buy_node([u_pre["unit_id"]], price="10.20", pre_submit=True),
            },
            [("src", "buy_pre")],
            {"entry": ["src"]},
        )
        prev = saved_pre["revision_id"]
        s.call("POST", f"workflows/{pwid}/resume")
        s.call("POST", f"workflows/{pwid}/entries/entry/resume")
        s.call("PUT", f"workflows/{pwid}/authorization", {"environment": "simulated", "authorized": True})

        rid_pre = s.run_now(pwid, prev)
        (batch_pre,) = s.call("GET", f"batches?run_id={rid_pre}")["items"]
        (plan_pre,) = s.call("GET", f"plans?batch_id={batch_pre['batch_id']}")["items"]
        o_pre = s.call("POST", f"plans/{plan_pre['plan_id']}/confirm")["order_id"]

        # 09:27 推进调度：不触发开盘竞价也不触发连续撮合，且 09:27 撤单被拒绝。
        s.tick_at(_at(DAY1, 9, 27, 0), expect_update=False)
        assert s.call("GET", f"orders/{o_pre}")["filled_shares"] == 0
        assert len(s.auction_calls) == 1  # 仅 09:25 读过一次，不重复读取
        pre_cancel_denied = s.http.post(f"orders/{o_pre}/cancel", headers={"Idempotency-Key": "deny-0927"})
        assert pre_cancel_denied.status_code >= 400 and pre_cancel_denied.json()["code"] == "blocked"

        # 09:30:01 进入连续竞价：卖一 10.05 x 2,000 股 -> u_low、u_high 余量、u_pre 均按各自限价正常撮合！
        s.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(2000)),)
        s.bids[MORNING_STOCK] = (BookLevel(1, Decimal("10.04"), Decimal(2000)),)
        s.sequence[MORNING_STOCK] = 1
        s.source_time[MORNING_STOCK] = _at(DAY1, 9, 30, 1)
        s.tick_at(_at(DAY1, 9, 30, 1))

        assert s.call("GET", f"orders/{o_low}")["termination"] == "filled"
        assert s.call("GET", f"orders/{o_high}")["termination"] == "filled"
        assert s.call("GET", f"orders/{o_pre}")["termination"] == "filled"
        # u_pre 从未出现 open_auction 依据记录。
        assert all(m["mode"] == "continuous" for m in s.call("GET", f"orders/{o_pre}/matches")["items"])

    # 次交易日（DAY2）09:16 验证卖出开盘集合竞价：卖价等于最终价成交，卖价高于最终价不成交。
    scene.clock.at = _at(DAY2, 9, 16, 0)
    scene.bids[MORNING_STOCK] = ()
    scene.asks[MORNING_STOCK] = ()
    scene.sequence.clear()
    scene.source_time.clear()
    scene.auction_calls.clear()
    with scene.open_sim(plugin_available=False) as s:
        wf_s = s.call("POST", "workflows", {"name": "次日开盘竞价卖出"})
        swid, srev = wf_s["workflow_id"], wf_s["revision_id"]
        saved_s = _save_graph(
            s,
            swid,
            srev,
            {
                "pos_eq": {"kind": "positions", "unit_ids": [u_equal["unit_id"]]},
                "pos_low": {"kind": "positions", "unit_ids": [u_low["unit_id"]]},
                "sell_eq": _sell_node(price="10.20", priority=1, opening_auction=True),
                "sell_high": _sell_node(price="10.25", priority=2, opening_auction=True),
            },
            [("pos_eq", "sell_eq"), ("pos_low", "sell_high")],
            {"entry": ["pos_eq", "pos_low"]},
        )
        srev = saved_s["revision_id"]
        s.call("POST", f"workflows/{swid}/resume")
        s.call("POST", f"workflows/{swid}/entries/entry/resume")
        s.call("PUT", f"workflows/{swid}/authorization", {"environment": "simulated", "authorized": True})

        rid_s = s.run_now(swid, srev)
        (batch_s,) = s.call("GET", f"batches?run_id={rid_s}")["items"]
        splans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch_s['batch_id']}")["items"]}
        so_eq = s.call("POST", f"plans/{splans[u_equal['unit_id']]['plan_id']}/confirm")["order_id"]
        so_high = s.call("POST", f"plans/{splans[u_low['unit_id']]['plan_id']}/confirm")["order_id"]

        # 09:25 开盘竞价最终价 10.20 x 2,000 股：限价 10.20（相等）全成，限价 10.25（高于最终价）未成等待连续竞价。
        s.auctions[(MORNING_STOCK, "open")] = (Decimal("10.20"), 2000, None)
        s.tick_at(_at(DAY2, 9, 25, 0))

        done_sell = s.call("GET", f"orders/{so_eq}")
        assert done_sell["filled_shares"] == 1000 and Decimal(done_sell["filled_amount"]) == Decimal("10200.00")
        assert done_sell["termination"] == "filled"

        miss_sell = s.call("GET", f"orders/{so_high}")
        assert miss_sell["filled_shares"] == 0 and miss_sell["termination"] == "open"
        assert s.call("GET", f"orders/{so_high}/matches")["items"][-1]["outcome"] == "waiting"


def test_auction_unit_volume_sharing_cross_unit_isolation_and_duplicate_suppression(tmp_path: Path) -> None:
    """
    验证同单元多笔委托共享单场集合竞价实际成交量（合计不超量），多虚拟单元各自独立享有全额成交量，
    且重复分发或同日重启不能再次消耗同一（证券、交易日、场次）竞价结果。
    """
    from typing import cast

    from contracts.common import PositionKey
    from contracts.data import MarketUpdate
    from contracts.execution import Order, Plan
    from contracts.ledger import FeeRule, Reservation
    from contracts.workflows import Pricing, TradeRule
    from execution_rules.service import WorkbenchExecution
    from portfolio.ledger import WorkbenchLedger

    scene = AuctionScene(tmp_path / "auction_unit_volume", start=_at(DAY1, 9, 18, 0))
    scene.bids[MORNING_STOCK] = ()
    scene.asks[MORNING_STOCK] = ()

    with scene.open_sim(plugin_available=False) as s:
        u1 = _create_sim_unit(s, "共享竞价单元", initial_cash="50000", max_holdings=3)
        u2 = _create_sim_unit(s, "独立竞价单元", initial_cash="50000", max_holdings=3)
        execution = cast(WorkbenchExecution, s.http.app.state.execution)  # type: ignore[union-attr]
        ledger = cast(WorkbenchLedger, s.http.app.state.ledger)  # type: ignore[union-attr]
        fee_rule = FeeRule(Decimal("0.00025"), Decimal(5), Decimal("0.00001"), Decimal("0.0005"))
        now = s.clock.now()

        def seed_open_auction_buy(unit: dict[str, Any], shares: int, tag: str) -> str:
            plan = Plan(
                plan_id=f"plan-{tag}",
                batch_id=f"batch-{tag}",
                intent_ids=(f"intent-{tag}",),
                main_node_id="buy",
                position=PositionKey(unit["unit_id"], MORNING_STOCK),
                side="buy",
                limit_price=Decimal("10.20"),
                shares=shares,
                estimated_fee=ledger.cumulative_fee(fee_rule, "buy", Decimal("10.20") * shares),
                fee_rule=fee_rule,
                rule=TradeRule(1, Pricing("fixed", price=Decimal("10.20")), opening_auction=True),
                input_ids=(),
                generated_at=now,
                deadline=_at(DAY1, 9, 25, 0),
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
                waiting_reason="等待 09:25 开盘集合竞价最终结果",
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
                execution.store.insert_origin(tx, order.order_id, DAY1)
            return order.order_id

        o1a = seed_open_auction_buy(u1, 600, "u1a")
        o1b = seed_open_auction_buy(u1, 800, "u1b")
        o1c = seed_open_auction_buy(u1, 500, "u1c")
        o2a = seed_open_auction_buy(u2, 1000, "u2a")

        # 09:25:00 开盘竞价最终价 10.10、最终量 1,000 股：
        # u1 三单共享 1,000 股 -> 600 全成 + 400 部分成（余 400）+ 0 股（余 500，同单元量耗尽）；
        # u2 独立享有全额 1,000 股 -> 1,000 股全成。
        s.auctions[(MORNING_STOCK, "open")] = (Decimal("10.10"), 1000, None)
        s.tick_at(_at(DAY1, 9, 25, 0))

        assert s.call("GET", f"orders/{o1a}")["filled_shares"] == 600
        assert s.call("GET", f"orders/{o1a}")["termination"] == "filled"
        r1b = s.call("GET", f"orders/{o1b}")
        assert r1b["filled_shares"] == 400 and r1b["remaining_shares"] == 400 and r1b["termination"] == "open"
        r1c = s.call("GET", f"orders/{o1c}")
        assert r1c["filled_shares"] == 0 and r1c["remaining_shares"] == 500 and r1c["termination"] == "open"
        r1c_matches = s.call("GET", f"orders/{o1c}/matches")["items"]
        assert r1c_matches[-1]["mode"] == "open_auction" and r1c_matches[-1]["outcome"] == "waiting"
        assert "消耗" in (r1c_matches[-1]["waiting_reason"] or "")

        assert s.call("GET", f"orders/{o2a}")["filled_shares"] == 1000
        assert s.call("GET", f"orders/{o2a}")["termination"] == "filled"

        # 重复分发同一（证券、交易日、场次）竞价结果：绝对不得再次消耗或入账！
        at_open = _at(DAY1, 9, 25, 0)
        dup_stamp = Stamp("dup-open", at_open, at_open, DAY1, "offline_market")
        dup_update = MarketUpdate(
            security=MORNING_STOCK,
            observed_at=at_open,
            status="new",
            update_id=f"{MORNING_STOCK.market}:{MORNING_STOCK.code}:{DAY1}:open",
            stamp=dup_stamp,
            auction=AuctionResult(MORNING_STOCK, dup_stamp, "open", Decimal("10.10"), 1000),
            session="open",
        )
        with execution.uow.write() as tx:
            execution.consume_market_update(tx, dup_update)
        assert s.call("GET", f"orders/{o1b}")["filled_shares"] == 400
        assert s.call("GET", f"orders/{o1c}")["filled_shares"] == 0

    # 重开工作台（同日 09:26）后仍不能再次消耗开盘竞价，也不会再次请求 auction()。
    scene.clock.at = _at(DAY1, 9, 26, 0)
    with scene.open_sim(plugin_available=False) as s:
        calls_before = len(s.auction_calls)
        s.tick_at(_at(DAY1, 9, 26, 5), expect_update=False)
        assert len(s.auction_calls) == calls_before
        assert s.call("GET", f"orders/{o1b}")["filled_shares"] == 400
        assert s.call("GET", f"orders/{o1c}")["filled_shares"] == 0


def test_auction_missing_price_or_shares_zero_shares_and_late_skip_without_backfill(tmp_path: Path) -> None:
    """
    验证集合竞价缺失可靠最终价或成交量时跳过并持久化原因（后续补来结果也不补算）、
    真实零成交量与缺失分别表达，以及迟到竞价结果直接跳过且不回补。
    """
    # 场景 A：缺失成交股数 -> skipped，公开详情保留已有价格与跳过原因，后续补回有效价量不补算。
    scene_miss = AuctionScene(tmp_path / "auction_missing", start=_at(DAY1, 9, 16, 0))
    scene_miss.bids[MORNING_STOCK] = ()
    scene_miss.asks[MORNING_STOCK] = ()
    with scene_miss.open_sim(plugin_available=False) as s:
        u = _create_sim_unit(s, "缺失量单元", initial_cash="11000", max_holdings=1)
        wf = s.call("POST", "workflows", {"name": "缺失竞价测试"})
        saved = _save_graph(
            s,
            wf["workflow_id"],
            wf["revision_id"],
            {"src": source("morning_star"), "buy": _buy_node([u["unit_id"]], price="10.20", opening_auction=True)},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        s.call("POST", f"workflows/{wf['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf['workflow_id']}/entries/entry/resume")
        s.call("PUT", f"workflows/{wf['workflow_id']}/authorization", {"environment": "simulated", "authorized": True})
        rid = s.run_now(wf["workflow_id"], saved["revision_id"])
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        oid = s.call("POST", f"plans/{plan['plan_id']}/confirm")["order_id"]

        s.auctions[(MORNING_STOCK, "open")] = (Decimal("10.10"), None, None)
        s.tick_at(_at(DAY1, 9, 25, 0))

        order = s.call("GET", f"orders/{oid}")
        assert order["filled_shares"] == 0 and order["termination"] == "open"
        matches = s.call("GET", f"orders/{oid}/matches")["items"]
        assert len(matches) == 1
        assert matches[0]["mode"] == "open_auction" and matches[0]["outcome"] == "skipped"
        assert Decimal(matches[0]["auction_price"]) == Decimal("10.10")
        assert matches[0]["auction_shares"] is None
        assert "缺少" in (matches[0]["waiting_reason"] or "")

        # 即使随后行情源补出完整价量，同场不再补算也不再重复调用 auction()。
        s.auctions[(MORNING_STOCK, "open")] = (Decimal("10.10"), 5000, None)
        s.tick_at(_at(DAY1, 9, 26, 0), expect_update=False)
        assert len(s.auction_calls) == 1
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 0

    # 场景 B：真实 0 股成交量（有效价格 + 0 股）-> outcome="waiting" 而非 skipped，余量进入连续竞价。
    scene_zero = AuctionScene(tmp_path / "auction_zero_shares", start=_at(DAY1, 9, 16, 0))
    scene_zero.bids[MORNING_STOCK] = ()
    scene_zero.asks[MORNING_STOCK] = ()
    with scene_zero.open_sim(plugin_available=False) as s:
        u = _create_sim_unit(s, "零量单元", initial_cash="11000", max_holdings=1)
        wf = s.call("POST", "workflows", {"name": "零量竞价测试"})
        saved = _save_graph(
            s,
            wf["workflow_id"],
            wf["revision_id"],
            {"src": source("morning_star"), "buy": _buy_node([u["unit_id"]], price="10.20", opening_auction=True)},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        s.call("POST", f"workflows/{wf['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf['workflow_id']}/entries/entry/resume")
        s.call("PUT", f"workflows/{wf['workflow_id']}/authorization", {"environment": "simulated", "authorized": True})
        rid = s.run_now(wf["workflow_id"], saved["revision_id"])
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        oid = s.call("POST", f"plans/{plan['plan_id']}/confirm")["order_id"]

        s.auctions[(MORNING_STOCK, "open")] = (Decimal("10.10"), 0, None)
        s.tick_at(_at(DAY1, 9, 25, 0))
        matches = s.call("GET", f"orders/{oid}/matches")["items"]
        assert len(matches) == 1
        assert matches[0]["mode"] == "open_auction" and matches[0]["outcome"] == "waiting"
        assert matches[0]["auction_shares"] == 0 and Decimal(matches[0]["auction_price"]) == Decimal("10.10")

    # 场景 C：调度错过 09:25:00（同进程跳至 09:26:00）-> 迟到结果不补算，不调 auction()，记 skipped。
    scene_late = AuctionScene(tmp_path / "auction_late", start=_at(DAY1, 9, 16, 0))
    scene_late.bids[MORNING_STOCK] = ()
    scene_late.asks[MORNING_STOCK] = ()
    with scene_late.open_sim(plugin_available=False) as s:
        u = _create_sim_unit(s, "迟到跳过单元", initial_cash="11000", max_holdings=1)
        wf = s.call("POST", "workflows", {"name": "迟到竞价跳过"})
        saved = _save_graph(
            s,
            wf["workflow_id"],
            wf["revision_id"],
            {"src": source("morning_star"), "buy": _buy_node([u["unit_id"]], price="10.20", opening_auction=True)},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        s.call("POST", f"workflows/{wf['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf['workflow_id']}/entries/entry/resume")
        s.call("PUT", f"workflows/{wf['workflow_id']}/authorization", {"environment": "simulated", "authorized": True})
        rid = s.run_now(wf["workflow_id"], saved["revision_id"])
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        oid = s.call("POST", f"plans/{plan['plan_id']}/confirm")["order_id"]

        s.auctions[(MORNING_STOCK, "open")] = (Decimal("10.10"), 5000, None)
        s.tick_at(_at(DAY1, 9, 26, 0))
        assert s.auction_calls == []  # 迟到不回补调用
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 0
        matches = s.call("GET", f"orders/{oid}/matches")["items"]
        assert len(matches) == 1 and matches[0]["mode"] == "open_auction" and matches[0]["outcome"] == "skipped"
        assert "错过" in (matches[0]["waiting_reason"] or "")


def test_lunch_break_close_auction_eod_termination_and_live_order_isolation(tmp_path: Path) -> None:
    """
    验证午休（11:30–13:00）暂停撮合并保留挂单且禁撤、14:57–15:00 收盘竞价可报禁撤不排队、
    15:00 先处理收盘竞价再终结模拟余单并释放冻结资金与股份，而同场实盘原单不受模拟日终终结影响且模拟零终端调用。
    """
    scene = AuctionScene(tmp_path / "lunch_close_eod", start=_at(DAY1, 11, 25, 0))
    scene.bids[MORNING_STOCK] = (BookLevel(1, Decimal("9.98"), Decimal(1000)),)
    scene.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(1000)),)
    fee_rule = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
    }

    with scene.open_sim(plugin_available=True) as s:
        # 1. 建立实盘单元（带 20,000 现金）和三个模拟单元（含一个先全成以便次日验证卖单冻结股份释放）。
        live_uid = s.setup_unit("实盘单元", 20000)
        u_lunch = _create_sim_unit(s, "午休延续单元", initial_cash="21000", max_holdings=1, fee_rule=fee_rule)
        u_close_part = _create_sim_unit(s, "收盘部分成单元", initial_cash="21000", max_holdings=1, fee_rule=fee_rule)
        u_close_full = _create_sim_unit(s, "收盘等价全成单元", initial_cash="11000", max_holdings=1, fee_rule=fee_rule)
        u_close_miss = _create_sim_unit(s, "收盘未成单元", initial_cash="11000", max_holdings=1, fee_rule=fee_rule)

        wf = s.call("POST", "workflows", {"name": "午休与实盘对照"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("morning_star"),
                "buy_sim": _buy_node([u_lunch["unit_id"]], price="10.00", priority=1),
                "buy_live": _buy_node([live_uid], price="10.00", priority=2),
            },
            [("src", "buy_sim"), ("src", "buy_live")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "live", "authorized": True})

        rid = s.run_now(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]}
        o_sim = s.call("POST", f"plans/{plans[u_lunch['unit_id']]['plan_id']}/confirm")["order_id"]
        o_live = s.call("POST", f"plans/{plans[live_uid]['plan_id']}/confirm")["order_id"]
        live_initial = s.call("GET", f"orders/{o_live}")
        assert live_initial["reconciliation"] != "reconciled" and live_initial["termination"] in ("unknown", "open")

        # 清空实盘命令记录作为基线，后续全部模拟操作不得产生任何终端命令。
        s.window.commands.clear()

        # 11:28 上午连续竞价部分成交 500 股（计划共 2,000 股，余 1,500 股）。
        s.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(500)),)
        s.sequence[MORNING_STOCK] = 1
        s.source_time[MORNING_STOCK] = _at(DAY1, 11, 28, 0)
        s.tick_at(_at(DAY1, 11, 28, 0))
        assert s.call("GET", f"orders/{o_sim}")["filled_shares"] == 500
        assert s.call("GET", f"orders/{o_sim}")["remaining_shares"] == 1500

        # 11:30–13:00 午休：停止撮合（零行情采集），挂单保持开放，撤单被明确拒绝且不排队。
        calls_at_noon = s.quote_calls
        s.asks[MORNING_STOCK] = (BookLevel(1, Decimal("9.99"), Decimal(5000)),)
        s.sequence[MORNING_STOCK] = 2
        s.source_time[MORNING_STOCK] = _at(DAY1, 12, 0, 0)
        s.tick_at(_at(DAY1, 12, 0, 0), expect_update=False)
        assert s.quote_calls == calls_at_noon
        assert s.call("GET", f"orders/{o_sim}")["filled_shares"] == 500
        assert s.call("GET", f"orders/{o_sim}")["termination"] == "open"
        noon_cancel = s.http.post(f"orders/{o_sim}/cancel", headers={"Idempotency-Key": "deny-noon"})
        assert noon_cancel.status_code >= 400 and noon_cancel.json()["code"] == "blocked"
        assert "午间休市" in noon_cancel.json()["message"]

        # 13:05 下午连续竞价恢复：再成交 500 股（累计 1,000 股，余 1,000 股）。
        s.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(500)),)
        s.sequence[MORNING_STOCK] = 3
        s.source_time[MORNING_STOCK] = _at(DAY1, 13, 5, 0)
        s.tick_at(_at(DAY1, 13, 5, 0))
        assert s.call("GET", f"orders/{o_sim}")["filled_shares"] == 1000
        assert s.call("GET", f"orders/{o_sim}")["remaining_shares"] == 1000

        # 14:58 收盘集合竞价时段：允许提交 closing_auction=True 的新单，但 14:57–15:00 禁撤且不排队、不连续撮合。
        s.clock.at = _at(DAY1, 14, 58, 0)
        wf_c = s.call("POST", "workflows", {"name": "收盘竞价买入"})
        cwid, crev = wf_c["workflow_id"], wf_c["revision_id"]
        saved_c = _save_graph(
            s,
            cwid,
            crev,
            {
                "src": source("morning_star"),
                "buy_part": _buy_node([u_close_part["unit_id"]], price="10.20", priority=1, closing_auction=True),
                "buy_full": _buy_node([u_close_full["unit_id"]], price="10.10", priority=2, closing_auction=True),
                "buy_miss": _buy_node([u_close_miss["unit_id"]], price="10.05", priority=3, closing_auction=True),
            },
            [("src", "buy_part"), ("src", "buy_full"), ("src", "buy_miss")],
            {"entry": ["src"]},
        )
        crev = saved_c["revision_id"]
        s.call("POST", f"workflows/{cwid}/resume")
        s.call("POST", f"workflows/{cwid}/entries/entry/resume")
        s.call("PUT", f"workflows/{cwid}/authorization", {"environment": "simulated", "authorized": True})

        rid_c = s.run_now(cwid, crev)
        (batch_c,) = s.call("GET", f"batches?run_id={rid_c}")["items"]
        cplans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch_c['batch_id']}")["items"]}
        o_close_part = s.call("POST", f"plans/{cplans[u_close_part['unit_id']]['plan_id']}/confirm")["order_id"]
        o_close_full = s.call("POST", f"plans/{cplans[u_close_full['unit_id']]['plan_id']}/confirm")["order_id"]
        o_close_miss = s.call("POST", f"plans/{cplans[u_close_miss['unit_id']]['plan_id']}/confirm")["order_id"]

        # 14:59 禁撤不排队，且不触发连续盘口采集。
        s.clock.at = _at(DAY1, 14, 59, 0)
        close_cancel = s.http.post(f"orders/{o_close_part}/cancel", headers={"Idempotency-Key": "deny-1459"})
        assert close_cancel.status_code >= 400 and close_cancel.json()["code"] == "blocked"
        assert "14:57" in close_cancel.json()["message"] or "不可撤单" in close_cancel.json()["message"]
        assert s.call("GET", f"orders/{o_close_part}")["cancel_state"] == "none"
        calls_1459 = s.quote_calls
        s.tick_at(_at(DAY1, 14, 59, 30), expect_update=False)
        assert s.quote_calls == calls_1459

        # 15:00:00 收盘集合竞价：最终价 10.10、最终量 1,200 股！
        # 先按收盘竞价撮合：
        # - o_sim（限价 10.00 < 10.10，余 1,000 股）-> 收盘竞价未成，随后日终终结（保留已成 1,000 股），释放剩余冻结现金；
        # - o_close_part（限价 10.20 >= 10.10，2,000 股）-> 按 10.10 成 1,200 股，余 800 股日终终结并释放冻结现金；
        # - o_close_miss（限价 10.05 < 10.10，1,000 股）-> 0 股成交、0 费用，日终终结并释放全部冻结现金；
        # - o_live（实盘原单）-> 不受模拟收盘终结影响，仍保持 open / tracking！
        s.auctions[(MORNING_STOCK, "close")] = (Decimal("10.10"), 1200, None)
        s.tick_at(_at(DAY1, 15, 0, 0))

        sim_done = s.call("GET", f"orders/{o_sim}")
        assert sim_done["filled_shares"] == 1000 and sim_done["remaining_shares"] == 0
        assert sim_done["termination"] == "remainder_cancelled" and sim_done["cancel_state"] == "none"
        assert sim_done["reconciliation"] == "reconciled" and sim_done["waiting_reason"] is None
        assert Decimal(s.call("GET", f"units/{u_lunch['unit_id']}")["reserved_cash"]) == 0

        part_done = s.call("GET", f"orders/{o_close_part}")
        assert part_done["filled_shares"] == 1200 and Decimal(part_done["filled_amount"]) == Decimal("12120.00")
        assert part_done["remaining_shares"] == 0 and part_done["termination"] == "remainder_cancelled"
        assert part_done["cancel_state"] == "none" and part_done["reconciliation"] == "reconciled"
        assert Decimal(s.call("GET", f"units/{u_close_part['unit_id']}")["reserved_cash"]) == 0
        part_matches = s.call("GET", f"orders/{o_close_part}/matches")["items"]
        assert part_matches[-1]["mode"] == "close_auction" and part_matches[-1]["outcome"] == "partial"
        assert Decimal(part_matches[-1]["auction_price"]) == Decimal("10.10")
        assert part_matches[-1]["auction_shares"] == 1200

        full_done = s.call("GET", f"orders/{o_close_full}")
        assert full_done["filled_shares"] == 1000 and Decimal(full_done["filled_amount"]) == Decimal("10100.00")
        assert full_done["termination"] == "filled" and full_done["reconciliation"] == "reconciled"
        assert full_done["waiting_reason"] is None
        assert Decimal(s.call("GET", f"units/{u_close_full['unit_id']}")["reserved_cash"]) == 0
        full_matches = s.call("GET", f"orders/{o_close_full}/matches")["items"]
        assert full_matches[-1]["mode"] == "close_auction" and full_matches[-1]["outcome"] == "filled"

        miss_done = s.call("GET", f"orders/{o_close_miss}")
        assert miss_done["filled_shares"] == 0 and Decimal(miss_done["calculated_fee"]) == 0
        assert miss_done["termination"] == "remainder_cancelled" and miss_done["reconciliation"] == "reconciled"
        assert Decimal(s.call("GET", f"units/{u_close_miss['unit_id']}")["reserved_cash"]) == 0
        assert Decimal(s.call("GET", f"units/{u_close_miss['unit_id']}")["cash"]) == Decimal(11000)

        # 实盘原单保持未终结，且模拟全过程零终端命令！
        live_now = s.call("GET", f"orders/{o_live}")
        assert live_now["termination"] in ("unknown", "open") and live_now["reconciliation"] != "reconciled"
        assert s.window.commands == []

    # 次交易日（DAY2）14:58 验证卖出收盘竞价缺失价量 -> 跳过收盘竞价并日终释放冻结股份。
    scene.clock.at = _at(DAY2, 14, 58, 0)
    scene.auction_calls.clear()
    with scene.open_sim(plugin_available=False) as s:
        wf_s = s.call("POST", "workflows", {"name": "收盘竞价卖出释放股份"})
        swid, srev = wf_s["workflow_id"], wf_s["revision_id"]
        saved_s = _save_graph(
            s,
            swid,
            srev,
            {
                "pos": {"kind": "positions", "unit_ids": [u_close_part["unit_id"]]},
                "sell": _sell_node(price="10.15", closing_auction=True),
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        srev = saved_s["revision_id"]
        s.call("POST", f"workflows/{swid}/resume")
        s.call("POST", f"workflows/{swid}/entries/entry/resume")
        s.call("PUT", f"workflows/{swid}/authorization", {"environment": "simulated", "authorized": True})

        rid_s = s.run_now(swid, srev)
        (batch_s,) = s.call("GET", f"batches?run_id={rid_s}")["items"]
        (plan_s,) = s.call("GET", f"plans?batch_id={batch_s['batch_id']}")["items"]
        soid = s.call("POST", f"plans/{plan_s['plan_id']}/confirm")["order_id"]
        # 委托生效后 1,200 股全部冻结，可卖为 0。
        assert s.call("GET", f"positions?unit_id={u_close_part['unit_id']}")["items"][0]["sellable_shares"] == 0

        # 15:00 收盘竞价缺失最终成交价 -> 记录 skipped，日终终结并释放全部 1,200 股冻结股份！
        s.auctions[(MORNING_STOCK, "close")] = (None, 3000, None)
        s.tick_at(_at(DAY2, 15, 0, 0))

        sell_done = s.call("GET", f"orders/{soid}")
        assert sell_done["filled_shares"] == 0 and sell_done["termination"] == "remainder_cancelled"
        assert sell_done["reconciliation"] == "reconciled"
        sell_matches = s.call("GET", f"orders/{soid}/matches")["items"]
        assert sell_matches[-1]["mode"] == "close_auction" and sell_matches[-1]["outcome"] == "skipped"
        assert "缺少" in (sell_matches[-1]["waiting_reason"] or "")
        pos_after = s.call("GET", f"positions?unit_id={u_close_part['unit_id']}")["items"][0]
        assert (
            pos_after["shares"] == 1200 and pos_after["sellable_shares"] == 1200 and pos_after["reserved_shares"] == 0
        )


def test_market_outage_deduplicated_record_and_recovery_without_replay(tmp_path: Path) -> None:
    """
    验证行情中断期间停止撮合且仅保留必要去重中断记录，水线不丢失，恢复后重读旧盘口不重复成交，只接受新有效行情。
    """
    scene = AuctionScene(tmp_path / "market_outage", start=_at(DAY1, 10, 0, 0))
    scene.bids[MORNING_STOCK] = (BookLevel(1, Decimal("9.98"), Decimal(1000)),)
    scene.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(1000)),)
    with scene.open_sim(plugin_available=False) as s:
        u = _create_sim_unit(s, "中断恢复单元", initial_cash="21000", max_holdings=1)
        wf = s.call("POST", "workflows", {"name": "行情中断测试"})
        saved = _save_graph(
            s,
            wf["workflow_id"],
            wf["revision_id"],
            {"src": source("morning_star"), "buy": _buy_node([u["unit_id"]], price="10.00")},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        s.call("POST", f"workflows/{wf['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf['workflow_id']}/entries/entry/resume")
        s.call("PUT", f"workflows/{wf['workflow_id']}/authorization", {"environment": "simulated", "authorized": True})
        rid = s.run_now(wf["workflow_id"], saved["revision_id"])
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        oid = s.call("POST", f"plans/{plan['plan_id']}/confirm")["order_id"]

        # 先正常成交 500 股（sequence=10）。
        s.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(500)),)
        s.sequence[MORNING_STOCK] = 10
        s.source_time[MORNING_STOCK] = _at(DAY1, 10, 1, 0)
        s.tick_at(_at(DAY1, 10, 1, 0))
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 500

        # 注入连续三次行情中断（OSError）：不撮合、仅保留一条去重中断记录。
        def fail_quote(security: Security, deadline: datetime) -> Any:
            raise OSError("行情通道暂时断开")

        s.quote_override = fail_quote
        s.tick_at(_at(DAY1, 10, 2, 0))
        s.tick_at(_at(DAY1, 10, 2, 5))
        s.tick_at(_at(DAY1, 10, 2, 10))
        s.quote_override = None

        during = s.call("GET", f"orders/{oid}")
        assert during["filled_shares"] == 500 and during["termination"] == "open"
        matches_after_outage = s.call("GET", f"orders/{oid}/matches")["items"]
        outage_records = [m for m in matches_after_outage if m["outcome"] == "waiting" and m["update_id"] is None]
        assert len(outage_records) == 1
        assert datetime.fromisoformat(outage_records[0]["observed_at"]) == _at(DAY1, 10, 2, 10)

        # 中断恢复后若重读旧序号 10 -> 重复不成交；新序号 11 -> 正常成交剩余 1,500 股。
        s.sequence[MORNING_STOCK] = 10
        s.source_time[MORNING_STOCK] = _at(DAY1, 10, 3, 0)
        s.tick_at(_at(DAY1, 10, 3, 0))
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 500

        s.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(1500)),)
        s.sequence[MORNING_STOCK] = 11
        s.source_time[MORNING_STOCK] = _at(DAY1, 10, 3, 5)
        s.tick_at(_at(DAY1, 10, 3, 5))
        done = s.call("GET", f"orders/{oid}")
        assert done["filled_shares"] == 2000 and done["termination"] == "filled"


def test_downtime_across_open_and_close_auctions_and_same_day_restart_recovery(tmp_path: Path) -> None:
    """
    验证停机跨过开盘竞价（不补算、记录跳过）、同日盘中重启恢复（恢复账本/委托/预占/水线、拒绝停机前时间戳行情、
    不重复入账），以及同日收盘后重启（停机跨过收盘竞价不补算、立即日终终结并释放冻结资金）。
    """
    scene = AuctionScene(tmp_path / "downtime_same_day", start=_at(DAY1, 9, 18, 0))
    scene.bids[MORNING_STOCK] = ()
    scene.asks[MORNING_STOCK] = ()
    fee_rule = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
    }

    # 1. 09:18 提交 2,000 股开盘竞价买单，09:22 停机跨过 09:25 开盘竞价。
    with scene.open_sim(plugin_available=False) as s:
        u = _create_sim_unit(s, "同日停机恢复单元", initial_cash="21000", max_holdings=1, fee_rule=fee_rule)
        uid = u["unit_id"]
        wf = s.call("POST", "workflows", {"name": "停机恢复测试"})
        saved = _save_graph(
            s,
            wf["workflow_id"],
            wf["revision_id"],
            {"src": source("morning_star"), "buy": _buy_node([uid], price="10.20", opening_auction=True)},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        s.call("POST", f"workflows/{wf['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf['workflow_id']}/entries/entry/resume")
        s.call("PUT", f"workflows/{wf['workflow_id']}/authorization", {"environment": "simulated", "authorized": True})
        rid = s.run_now(wf["workflow_id"], saved["revision_id"])
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        oid = s.call("POST", f"plans/{plan['plan_id']}/confirm")["order_id"]
        reserved_initial = Decimal(s.call("GET", f"units/{uid}")["reserved_cash"])
        assert reserved_initial > 0

    # 2. 09:26 重启（停机跨过 09:25）：不调用 auction()，立即记录开盘竞价 skipped，保留原单与预占。
    scene.clock.at = _at(DAY1, 9, 26, 0)
    scene.auctions[(MORNING_STOCK, "open")] = (Decimal("10.10"), 5000, None)
    with scene.open_sim(plugin_available=False) as s:
        assert s.auction_calls == []
        recovered = s.call("GET", f"orders/{oid}")
        assert recovered["filled_shares"] == 0 and recovered["termination"] == "open"
        assert Decimal(s.call("GET", f"units/{uid}")["reserved_cash"]) == reserved_initial
        matches = s.call("GET", f"orders/{oid}/matches")["items"]
        assert len(matches) == 1 and matches[0]["mode"] == "open_auction" and matches[0]["outcome"] == "skipped"
        assert "停机" in (matches[0]["waiting_reason"] or "")

        # 09:30:01 正常开市后，新行情成交 1,000 股（余 1,000 股），验证不会再拉取开盘竞价。
        s.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(1000)),)
        s.bids[MORNING_STOCK] = (BookLevel(1, Decimal("9.99"), Decimal(1000)),)
        s.sequence[MORNING_STOCK] = 5
        s.source_time[MORNING_STOCK] = _at(DAY1, 9, 30, 1)
        s.tick_at(_at(DAY1, 9, 30, 1))
        assert s.auction_calls == []
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 1000
        cash_after_part1 = Decimal(s.call("GET", f"units/{uid}")["cash"])

    # 3. 10:15 同日盘中重启：恢复账本/委托/预占/水线；早于重启时刻 10:15:00 的行情被拒绝（不回放停机缺口），
    # 重读停机前序号 5 不重复入账，仅接受恢复后的新有效行情再成 500 股（累计 1,500 股，余 500 股）。
    scene.clock.at = _at(DAY1, 10, 15, 0)
    with scene.open_sim(plugin_available=False) as s:
        assert Decimal(s.call("GET", f"units/{uid}")["cash"]) == cash_after_part1
        assert s.call("GET", f"positions?unit_id={uid}")["items"][0]["shares"] == 1000
        matches_reopen = s.call("GET", f"orders/{oid}/matches")["items"]
        assert any("重启恢复" in (m["waiting_reason"] or "") for m in matches_reopen)

        # 早于恢复时刻 10:15:00 的停机期间盘口（source_time=10:14:58）被拒绝。
        s.sequence[MORNING_STOCK] = 6
        s.source_time[MORNING_STOCK] = _at(DAY1, 10, 14, 58)
        s.tick_at(_at(DAY1, 10, 15, 1))
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 1000

        # 重读停机前序号 5 -> 重复不成交。
        s.sequence[MORNING_STOCK] = 5
        s.source_time[MORNING_STOCK] = _at(DAY1, 10, 15, 2)
        s.tick_at(_at(DAY1, 10, 15, 2))
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 1000

        # 恢复后的新有效行情（sequence=7, source_time=10:15:05）-> 成交 500 股（累计 1,500，余 500）。
        s.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(500)),)
        s.sequence[MORNING_STOCK] = 7
        s.source_time[MORNING_STOCK] = _at(DAY1, 10, 15, 5)
        s.tick_at(_at(DAY1, 10, 15, 5))
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 1500
        assert s.call("GET", f"orders/{oid}")["remaining_shares"] == 500
        cash_before_close_downtime = Decimal(s.call("GET", f"units/{uid}")["cash"])

    # 4. 同日 15:05 重启（停机跨过 15:00 收盘竞价）：不补算收盘竞价，立即终结余量 500 股并释放冻结资金。
    scene.clock.at = _at(DAY1, 15, 5, 0)
    scene.auctions[(MORNING_STOCK, "close")] = (Decimal("10.00"), 9000, None)
    with scene.open_sim(plugin_available=False) as s:
        assert s.auction_calls == []
        closed = s.call("GET", f"orders/{oid}")
        assert closed["filled_shares"] == 1500 and closed["remaining_shares"] == 0
        assert closed["termination"] == "remainder_cancelled" and closed["cancel_state"] == "none"
        assert closed["reconciliation"] == "reconciled" and closed["waiting_reason"] is None
        unit_final = s.call("GET", f"units/{uid}")
        assert Decimal(unit_final["cash"]) == cash_before_close_downtime
        assert Decimal(unit_final["reserved_cash"]) == 0
        close_matches = [m for m in s.call("GET", f"orders/{oid}/matches")["items"] if m["mode"] == "close_auction"]
        assert len(close_matches) == 1 and close_matches[0]["outcome"] == "skipped"
        assert "停机" in (close_matches[0]["waiting_reason"] or "")


def test_cross_day_restart_terminates_previous_day_sim_orders_without_touching_live_or_baseline(tmp_path: Path) -> None:
    """
    验证跨交易日重启恢复：先终结前日剩余模拟委托并释放预占、保留前日已成交批次（次日 T+1 可卖）、
    不补算且不重复入账，不触碰实盘未决原单；并验证存在开放模拟委托时不影响实盘首次账户核对基准建立。
    """
    scene = AuctionScene(tmp_path / "cross_day_recovery", start=_at(DAY1, 14, 0, 0))
    scene.bids[MORNING_STOCK] = (BookLevel(1, Decimal("9.98"), Decimal(1000)),)
    scene.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(1000)),)
    fee_rule = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
    }

    # DAY1 14:00：提交模拟买单（部分成 1,000/2,000，余 1,000）与实盘买单（未终结），14:50 停机过夜。
    with scene.open_sim(plugin_available=True) as s:
        live_uid = s.setup_unit("跨日实盘单元", 20000)
        sim_u = _create_sim_unit(s, "跨日模拟单元", initial_cash="21000", max_holdings=1, fee_rule=fee_rule)
        sim_uid = sim_u["unit_id"]

        wf = s.call("POST", "workflows", {"name": "跨日混合图"})
        saved = _save_graph(
            s,
            wf["workflow_id"],
            wf["revision_id"],
            {
                "src": source("morning_star"),
                "buy_sim": _buy_node([sim_uid], price="10.00", priority=1),
                "buy_live": _buy_node([live_uid], price="10.00", priority=2),
            },
            [("src", "buy_sim"), ("src", "buy_live")],
            {"entry": ["src"]},
        )
        s.call("POST", f"workflows/{wf['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf['workflow_id']}/entries/entry/resume")
        s.call("PUT", f"workflows/{wf['workflow_id']}/authorization", {"environment": "simulated", "authorized": True})
        s.call("PUT", f"workflows/{wf['workflow_id']}/authorization", {"environment": "live", "authorized": True})

        rid = s.run_now(wf["workflow_id"], saved["revision_id"])
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]}
        o_sim = s.call("POST", f"plans/{plans[sim_uid]['plan_id']}/confirm")["order_id"]
        o_live = s.call("POST", f"plans/{plans[live_uid]['plan_id']}/confirm")["order_id"]

        # DAY1 14:10 模拟买单成交 1,000 股，余 1,000 股未成交即停机过夜。
        s.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(1000)),)
        s.sequence[MORNING_STOCK] = 1
        s.source_time[MORNING_STOCK] = _at(DAY1, 14, 10, 0)
        s.tick_at(_at(DAY1, 14, 10, 0))
        assert s.call("GET", f"orders/{o_sim}")["filled_shares"] == 1000
        assert Decimal(s.call("GET", f"units/{sim_uid}")["reserved_cash"]) > 0
        cash_day1 = Decimal(s.call("GET", f"units/{sim_uid}")["cash"])
        fills_day1 = s.call("GET", f"orders/{o_sim}/fills")["total"]
        assert fills_day1 == 1

    # DAY2 09:35 跨交易日重开：前日模拟余单立即终结并释放预占，实盘原单保持未终结，零补算零重复入账。
    scene.clock.at = _at(DAY2, 9, 35, 0)
    scene.auction_calls.clear()
    with scene.open_sim(plugin_available=True) as s:
        assert s.auction_calls == []
        sim_after = s.call("GET", f"orders/{o_sim}")
        assert sim_after["filled_shares"] == 1000 and sim_after["remaining_shares"] == 0
        assert sim_after["termination"] == "remainder_cancelled" and sim_after["cancel_state"] == "none"
        assert sim_after["reconciliation"] == "reconciled" and sim_after["waiting_reason"] is None
        assert s.call("GET", f"orders/{o_sim}/fills")["total"] == fills_day1

        unit_day2 = s.call("GET", f"units/{sim_uid}")
        assert Decimal(unit_day2["cash"]) == cash_day1 and Decimal(unit_day2["reserved_cash"]) == 0
        (pos_day2,) = s.call("GET", f"positions?unit_id={sim_uid}")["items"]
        assert pos_day2["shares"] == 1000 and pos_day2["sellable_shares"] == 1000

        close_matches = [m for m in s.call("GET", f"orders/{o_sim}/matches")["items"] if m["mode"] == "close_auction"]
        assert len(close_matches) == 1 and close_matches[0]["outcome"] == "skipped"
        assert "跨交易日" in (close_matches[0]["waiting_reason"] or "")

        # 实盘前日原单仍未终结，绝不由模拟日终规则终结。
        live_after = s.call("GET", f"orders/{o_live}")
        assert live_after["termination"] in ("unknown", "open") and live_after["reconciliation"] != "reconciled"

    # 额外核对账户基准隔离：无实盘基准时先提交模拟开放委托，再首次接入实盘刷新账户基准不得被模拟单阻挡。
    scene_iso = AuctionScene(tmp_path / "sim_does_not_block_baseline", start=_at(DAY1, 10, 0, 0))
    scene_iso.bids[MORNING_STOCK] = (BookLevel(1, Decimal("9.98"), Decimal(1000)),)
    scene_iso.asks[MORNING_STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(1000)),)
    with scene_iso.open_sim(plugin_available=True) as s:
        sim_u2 = _create_sim_unit(s, "先开模拟单元", initial_cash="11000", max_holdings=1)
        wf2 = s.call("POST", "workflows", {"name": "先下模拟单"})
        saved2 = _save_graph(
            s,
            wf2["workflow_id"],
            wf2["revision_id"],
            {"src": source("morning_star"), "buy": _buy_node([sim_u2["unit_id"]], price="10.00")},
            [("src", "buy")],
            {"entry": ["src"]},
        )
        s.call("POST", f"workflows/{wf2['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf2['workflow_id']}/entries/entry/resume")
        s.call("PUT", f"workflows/{wf2['workflow_id']}/authorization", {"environment": "simulated", "authorized": True})
        rid2 = s.run_now(wf2["workflow_id"], saved2["revision_id"])
        (batch2,) = s.call("GET", f"batches?run_id={rid2}")["items"]
        (plan2,) = s.call("GET", f"plans?batch_id={batch2['batch_id']}")["items"]
        o_sim2 = s.call("POST", f"plans/{plan2['plan_id']}/confirm")["order_id"]
        assert s.call("GET", f"orders/{o_sim2}")["reconciliation"] == "tracking"

        # 存在未决模拟委托时，首次实盘账户刷新仍可正常建立实盘核对基准。
        refreshed = s.call("POST", "account/refresh")
        assert refreshed["snapshot"]["account_snapshot_id"]
        resources = s.call("GET", "account/resources")
        assert resources["baseline"] is not None
