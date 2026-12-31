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

from tradedag_sdk.data import BookLevel, Quote, SecurityFacts, Stamp

from tests.support.scenes import OfflineMarketCapability, Scene, source
from tests.unit._helpers import _save_graph, buy_node, sell_node
from tradedag.kernel.types import Security, is_etf_security, is_ordinary_stock
from tradedag.trading.models import Reservation

BEIJING = timezone(timedelta(hours=8))
STOCK = Security("SZ", "000001")


class MatchingMarketCapability(OfflineMarketCapability):
    def __init__(self, scene: MatchingScene) -> None:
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
        want_limits = bool(set(fields) & {"upper_limit", "lower_limit"})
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
                upper_limit=scene_ref.upper_limit.get(security, Decimal("11.00")) if want_limits else None,
                lower_limit=scene_ref.lower_limit.get(security, Decimal("9.00")) if want_limits else None,
            )
        return out


class MatchingScene(Scene):
    def _create_market_capability(self) -> MatchingMarketCapability:
        return MatchingMarketCapability(self)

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


def test_continuous_five_level_buy_matching_fees_and_traceability_without_terminal(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "buy_five_levels")
    with scene.open_sim(plugin_available=False) as s:
        fee_rule = {
            "commission_rate": "0.00025",
            "minimum_commission": "5",
            "transfer_fee_rate": "0.00001",
            "stamp_tax_rate": "0.0005",
            "etf_commission_rate": "0.00025",
            "etf_minimum_commission": "5",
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
        assert Decimal(s.call("GET", f"units/{uid}")["reserved_cash"]) == 0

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

        s.last_price[STOCK] = Decimal("10.00")
        s.volume_shares[STOCK] = Decimal(500000)
        s.tick_market()
        after_same = s.call("GET", f"orders/{oid}")
        assert after_same["filled_shares"] == 0 and after_same["remaining_shares"] == 5000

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
        assert Decimal(updated["calculated_fee"]) == Decimal("9.89")
        assert updated["remaining_shares"] == 1200
        assert updated["termination"] == "open" and updated["reconciliation"] == "tracking"
        assert updated["waiting_reason"]

        fills = s.call("GET", f"orders/{oid}/fills")["items"]
        assert [(f["shares"], Decimal(f["amount"]), f["external_order_id"], f["broker_fill_id"]) for f in fills] == [
            (1000, Decimal("10000.00"), "", ""),
            (1500, Decimal("15015.00"), "", ""),
            (500, Decimal("5010.00"), "", ""),
            (800, Decimal("8024.00"), "", ""),
        ]
        assert s.call("GET", f"orders/{oid}/evidence")["total"] == 0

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

        unit_now = s.call("GET", f"units/{uid}")
        assert Decimal(unit_now["cash"]) == Decimal(50500) - Decimal("38049.00") - Decimal("9.89")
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
        "etf_commission_rate": "0.00025",
        "etf_minimum_commission": "5",
    }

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

        s.call("POST", f"units/{uid}/adjustments", {"cycle_id": unit["cycle_id"], "amount": "-9900"})
        rid_buy = s.run(buy_wid, buy_rev)
        (batch_buy,) = s.call("GET", f"batches?run_id={rid_buy}")["items"]
        (plan_buy,) = s.call("GET", f"plans?batch_id={batch_buy['batch_id']}")["items"]
        assert plan_buy["shares"] == 5000

        buy_order = s.call("POST", f"plans/{plan_buy['plan_id']}/confirm")
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(3000)),)
        s.tick_market()
        assert s.call("GET", f"orders/{buy_order['order_id']}")["filled_shares"] == 3000
        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(2000)),)
        s.tick_market()
        done_buy = s.call("GET", f"orders/{buy_order['order_id']}")
        assert done_buy["filled_shares"] == 5000 and done_buy["remaining_shares"] == 0
        assert done_buy["termination"] == "filled" and done_buy["reconciliation"] == "reconciled"
        assert done_buy["waiting_reason"] is None

        calls_after_fill = s.quote_calls
        s.tick_market(expect_update=False)
        assert s.quote_calls == calls_after_fill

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
        assert skips_day1 and "无可卖股数" in skips_day1[0]["reason"]

    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    scene.bids[STOCK] = (BookLevel(1, Decimal("9.95"), Decimal(1000)),)
    scene.asks[STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(1000)),)
    with scene.open_sim(plugin_available=True) as s:
        s.window.commands.clear()
        (pos_day2,) = s.call("GET", f"positions?unit_id={uid}")["items"]
        assert pos_day2["shares"] == 5000 and pos_day2["sellable_shares"] == 5000

        s.call("PUT", f"workflows/{sell_wid}/authorization", {"environment": "simulated", "authorized": True})
        rid_sell_day2 = s.run(sell_wid, sell_rev)
        (batch_day2,) = s.call("GET", f"batches?run_id={rid_sell_day2}")["items"]
        (plan_sell,) = s.call("GET", f"plans?batch_id={batch_day2['batch_id']}")["items"]
        assert plan_sell["shares"] == 5000 and Decimal(plan_sell["limit_price"]) == Decimal("9.97")
        assert s.call("GET", f"positions?unit_id={uid}")["items"][0]["sellable_shares"] == 5000

        cash_before_sell = Decimal(s.call("GET", f"units/{uid}")["cash"])
        sell_order = s.call("POST", f"plans/{plan_sell['plan_id']}/confirm")
        soid = sell_order["order_id"]
        assert s.call("GET", f"positions?unit_id={uid}")["items"][0]["sellable_shares"] == 0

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
        assert Decimal(partial_sell["calculated_fee"]) == Decimal("28.85")
        assert partial_sell["termination"] == "open" and partial_sell["waiting_reason"]

        cash_after_partial = Decimal(s.call("GET", f"units/{uid}")["cash"])
        assert cash_after_partial == cash_before_sell + Decimal("37951.00") - Decimal("28.85")

        assert s.call("POST", f"orders/{soid}/query")["filled_shares"] == 3800
        cancel_headers = {"Idempotency-Key": "cancel-partial-sell-1"}
        cancelled = s.http.post(f"orders/{soid}/cancel", headers=cancel_headers).json()
        assert cancelled["termination"] == "remainder_cancelled" and cancelled["reconciliation"] == "reconciled"
        assert cancelled["filled_shares"] == 3800 and cancelled["remaining_shares"] == 0
        assert cancelled["waiting_reason"] is None
        assert s.http.post(f"orders/{soid}/cancel", headers=cancel_headers).json() == cancelled

        (pos_after_cancel,) = s.call("GET", f"positions?unit_id={uid}")["items"]
        assert pos_after_cancel["shares"] == 1200 and pos_after_cancel["sellable_shares"] == 1200
        (cycle,) = s.call("GET", f"units/{uid}/cycles")["items"]
        assert Decimal(cycle["realized_pnl"]) == Decimal("37951.00") - Decimal("28.85") - Decimal("38009.88")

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

    with scene.open_sim(plugin_available=False) as s:
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 1000
        assert s.call("GET", f"orders/{o2}")["filled_shares"] == 1000

        s.sequence[STOCK] = 10
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 1000
        assert s.call("GET", f"orders/{o2}")["filled_shares"] == 1000

        s.sequence[STOCK] = 11
        s.tick_market()
        assert s.call("GET", f"orders/{o1}")["filled_shares"] == 2000
        assert s.call("GET", f"orders/{o2}")["filled_shares"] == 2000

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
                change_rate=Decimal(0),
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
    from typing import cast

    from tradedag.formula.models import ConstantValue
    from tradedag.kernel.types import PositionKey
    from tradedag.market.models import MarketUpdate
    from tradedag.trading.execution.service import WorkbenchExecution
    from tradedag.trading.ledger.service import WorkbenchLedger
    from tradedag.trading.models import FeeRule, Order, Plan
    from tradedag.workflow.models import Pricing, TradeRule

    scene = MatchingScene(tmp_path / "same_unit_shared")
    with scene.open_sim(plugin_available=False) as s:
        u1 = _create_sim_unit(s, "共享流动性单元", initial_cash="50000", max_holdings=3)
        u2 = _create_sim_unit(s, "独立对比单元", initial_cash="50000", max_holdings=3)
        execution = cast(WorkbenchExecution, s.http.app.state.execution)
        ledger = cast(WorkbenchLedger, s.http.app.state.ledger)
        fee_rule = FeeRule(
            Decimal("0.00025"), Decimal(5), Decimal("0.00001"), Decimal("0.0005"), Decimal("0.00025"), Decimal(5)
        )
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
                estimated_fee=ledger.cumulative_fee(fee_rule, "buy", Decimal("10.01") * shares, STOCK),
                fee_rule=fee_rule,
                rule=TradeRule(1, Pricing("value", value=ConstantValue(10.01, "yuan"))),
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

        assert s.call("GET", f"orders/{o1a}")["filled_shares"] == 600
        assert s.call("GET", f"orders/{o1a}")["termination"] == "filled"
        order_1b = s.call("GET", f"orders/{o1b}")
        assert order_1b["filled_shares"] == 400 and order_1b["remaining_shares"] == 400
        assert s.call("GET", f"orders/{o2a}")["filled_shares"] == 1000
        assert s.call("GET", f"orders/{o2a}")["termination"] == "filled"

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
        "etf_commission_rate": "0.00025",
        "etf_minimum_commission": "5",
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

        s.suspended[STOCK] = True
        s.clock.at += timedelta(seconds=6)
        resp_susp = s.http.post(f"plans/{plans[uid_zero]['plan_id']}/confirm")
        assert resp_susp.is_error and "停牌" in resp_susp.json()["message"]
        assert Decimal(s.call("GET", f"units/{uid_zero}")["reserved_cash"]) == 0
        s.suspended[STOCK] = False
        s.clock.at += timedelta(seconds=6)

        o_buy = s.call("POST", f"plans/{plans[uid_buy]['plan_id']}/confirm")["order_id"]
        assert s.call("POST", f"plans/{plans[uid_buy]['plan_id']}/confirm")["order_id"] == o_buy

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

        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(200)),)
        s.suspended[STOCK] = True
        s.tick_market(step_seconds=6)
        susp_order = s.call("GET", f"orders/{o_buy}")
        assert susp_order["filled_shares"] == 0
        assert "停牌" in (susp_order["waiting_reason"] or "")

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

        rid2 = s.run(wid, rev)
        (batch2,) = s.call("GET", f"batches?run_id={rid2}")["items"]
        (plan_zero,) = [
            p
            for p in s.call("GET", f"plans?batch_id={batch2['batch_id']}")["items"]
            if p["position"]["unit_id"] == uid_zero
        ]
        o_zero = s.call("POST", f"plans/{plan_zero['plan_id']}/confirm")["order_id"]

        s.clock.at = s.clock.at.replace(hour=11, minute=35, second=0)
        deny = s.http.post(f"orders/{o_zero}/cancel", headers={"Idempotency-Key": "cancel-lunch"})
        assert deny.is_error and deny.json()["code"] == "blocked"
        assert s.call("GET", f"orders/{o_zero}")["termination"] == "open"

        s.clock.at = s.clock.at.replace(hour=13, minute=5, second=0)
        cancelled = s.call("POST", f"orders/{o_zero}/cancel")
        assert cancelled["termination"] == "remainder_cancelled" and Decimal(cancelled["calculated_fee"]) == 0
        u_zero_now = s.call("GET", f"units/{uid_zero}")
        assert Decimal(u_zero_now["cash"]) == Decimal(5500) and Decimal(u_zero_now["reserved_cash"]) == 0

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

        s.clock.at += timedelta(seconds=120)
        s.call("POST", f"workflows/{wid}/entries/entry/pause")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": False})

        fresh_reset = s.call(
            "POST", f"units/{uid_reset}/reset", {"cycle_id": u_reset["cycle_id"], "initial_cash": "30000"}
        )
        assert s.call("GET", f"orders/{o_reset}")["termination"] == "remainder_cancelled"
        assert s.call("GET", f"orders/{o_reset}")["remaining_shares"] == 0
        s.call("POST", f"units/{uid_reset}/resume", {"cycle_id": fresh_reset["cycle_id"]})

        assert s.http.post(f"plans/{plans[uid_reset]['plan_id']}/confirm").is_success
        assert s.call("GET", f"orders/{o_reset}")["termination"] == "remainder_cancelled"

        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(500)),)
        s.tick_market()
        assert s.call("GET", f"orders/{o_keep}")["filled_shares"] == 500
        assert s.call("GET", f"orders/{o_reset}")["filled_shares"] == 0
        assert Decimal(s.call("GET", f"units/{uid_reset}")["cash"]) == Decimal(30000)
        assert s.call("GET", f"positions?unit_id={uid_reset}")["total"] == 0


def test_atomic_rollback_and_replay_idempotency_on_commit_faults(tmp_path: Path) -> None:
    from sqlite3 import OperationalError
    from typing import cast

    import pytest

    from tests.unit.test_execution_faults import FaultyDriver
    from tradedag.market.models import MarketUpdate
    from tradedag.trading.execution.service import WorkbenchExecution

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

        execution = cast(WorkbenchExecution, s.http.app.state.execution)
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

        faulty_after = FaultyDriver(execution.uow, "after")
        with pytest.raises(OperationalError, match="回执丢失"), faulty_after.write() as tx:
            execution.consume_market_update(tx, update)

        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 2500
        assert s.call("GET", f"orders/{oid}/fills")["total"] == 2
        cash_after_commit = Decimal(s.call("GET", f"units/{uid}")["cash"])

        with execution.uow.write() as tx:
            execution.consume_market_update(tx, update)
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 2500
        assert s.call("GET", f"orders/{oid}/fills")["total"] == 2
        assert Decimal(s.call("GET", f"units/{uid}")["cash"]) == cash_after_commit


def test_auto_submit_odd_lot_sell_clearing_and_confirm_revalidation(tmp_path: Path) -> None:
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
                    "kind": "trade",
                    "action": "buy",
                    "unit_scope": "fixed",
                    "unit_ids": [uid_recheck],
                    "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 10000, "unit": "shares"}},
                    "rule": {
                        "priority": 2,
                        "pricing": {"mode": "counterparty", "rank": 1},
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

        s.asks[STOCK] = (BookLevel(1, Decimal("10.02"), Decimal(1000)),)
        s.clock.at += timedelta(seconds=6)
        confirmed = s.call("POST", f"plans/{plans[uid_recheck]['plan_id']}/confirm")
        assert confirmed["acceptance"] == "accepted" and confirmed["termination"] == "open"
        assert Decimal(s.call("GET", f"plans/{plans[uid_recheck]['plan_id']}")["limit_price"]) == Decimal("10.00")
        assert Decimal(s.call("GET", f"units/{uid_recheck}")["reserved_cash"]) > 0
        s.call("POST", f"orders/{confirmed['order_id']}/cancel")
        assert Decimal(s.call("GET", f"units/{uid_recheck}")["reserved_cash"]) == 0

        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(150)),)
        s.tick_market()
        part = s.call("GET", f"orders/{auto_oid}")
        assert part["filled_shares"] == 150 and part["remaining_shares"] == plans[uid_auto]["shares"] - 150
        s.call("POST", f"orders/{auto_oid}/cancel")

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


def test_continuous_same_reason_waiting_matches_refresh_in_place_without_merging_transitions(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "waiting_dedup")
    with scene.open_sim(plugin_available=False) as s:
        uid = _create_sim_unit(s, "等待合并单元")["unit_id"]
        wf = s.call("POST", "workflows", {"name": "等待合并验证"})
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
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        oid = s.call("POST", f"plans/{plan['plan_id']}/confirm")["order_id"]

        s.asks[STOCK] = (BookLevel(1, Decimal("10.02"), Decimal(1000)),)
        s.tick_market()
        first_page = s.call("GET", f"orders/{oid}/matches")
        assert first_page["total"] == 1
        first_match = first_page["items"][0]
        assert first_match["outcome"] == "waiting"
        assert "卖盘价格高于委托限价" in (first_match["waiting_reason"] or "")

        s.asks[STOCK] = (BookLevel(1, Decimal("10.03"), Decimal(1200)),)
        s.tick_market()
        s.asks[STOCK] = (BookLevel(1, Decimal("10.04"), Decimal(1500)),)
        s.tick_market()
        refreshed_page = s.call("GET", f"orders/{oid}/matches")
        assert refreshed_page["total"] == 1
        refreshed = refreshed_page["items"][0]
        assert refreshed["match_id"] == first_match["match_id"]
        assert refreshed["update_id"] != first_match["update_id"]
        assert (
            datetime.fromisoformat(refreshed["observed_at"]).timestamp()
            > datetime.fromisoformat(first_match["observed_at"]).timestamp()
        )
        assert (
            datetime.fromisoformat(refreshed["quote_received_at"]).timestamp()
            > datetime.fromisoformat(first_match["quote_received_at"]).timestamp()
        )

        s.asks[STOCK] = ()
        s.tick_market()
        reason_changed = s.call("GET", f"orders/{oid}/matches")
        assert reason_changed["total"] == 2
        assert "卖盘无可见对手盘" in (reason_changed["items"][1]["waiting_reason"] or "")

        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(1000)),)
        s.tick_market()
        after_partial = s.call("GET", f"orders/{oid}/matches")
        assert after_partial["total"] == 3
        assert after_partial["items"][2]["outcome"] == "partial"
        assert after_partial["items"][2]["filled_shares"] == 1000

        s.asks[STOCK] = (BookLevel(1, Decimal("10.05"), Decimal(800)),)
        s.tick_market()
        after_partial_wait = s.call("GET", f"orders/{oid}/matches")
        assert after_partial_wait["total"] == 4
        post_partial_id = after_partial_wait["items"][3]["match_id"]
        post_partial_obs = datetime.fromisoformat(after_partial_wait["items"][3]["observed_at"]).timestamp()

        s.asks[STOCK] = (BookLevel(1, Decimal("10.06"), Decimal(900)),)
        s.tick_market()
        after_partial_wait_2 = s.call("GET", f"orders/{oid}/matches")
        assert after_partial_wait_2["total"] == 4
        assert after_partial_wait_2["items"][3]["match_id"] == post_partial_id
        assert datetime.fromisoformat(after_partial_wait_2["items"][3]["observed_at"]).timestamp() > post_partial_obs

        s.asks[STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(plan["shares"])),)
        s.tick_market()
        final_page = s.call("GET", f"orders/{oid}/matches")
        assert final_page["total"] == 5
        assert [m["outcome"] for m in final_page["items"]] == ["waiting", "waiting", "partial", "waiting", "filled"]
