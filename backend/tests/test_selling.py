from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
from test_buying import (
    NOW,
    SimulatedAccount,
    SimulatedPools,
    SimulatedQuotes,
    budget,
    run,
)
from test_pools import TradingCalendar, configuration, response
from trading.config import Settings
from trading.deployment import Runtime, initialize_database, open_runtime
from trading.terminal import (
    AccountPosition,
    PendingOrder,
    TerminalCapabilities,
    TerminalFill,
    TerminalOrder,
    TerminalSnapshot,
)


class TestClock:
    __test__ = False

    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Account(SimulatedAccount):
    def __init__(self, clock: TestClock) -> None:
        self.clock = clock

    def snapshot(self):
        return replace(super().snapshot(), fetched_at=self.clock())


class Quotes(SimulatedQuotes):
    def __init__(self, clock: TestClock) -> None:
        self.clock = clock
        self.last = Decimal("10")
        self.bid = Decimal("9.99")
        self.phase = "continuous"
        self.tradable = True
        self.age = 0

    def fetch(self, stock_code: str):
        return replace(
            super().fetch(stock_code),
            source_trading_date=self.clock().date(),
            source_time=self.clock() - timedelta(seconds=self.age),
            fetched_at=self.clock(),
            fetched_monotonic=100.0 + (self.clock() - NOW).total_seconds(),
            last=self.last,
            bid1=self.bid,
            phase=self.phase,
            tradable=self.tradable,
        )


class Terminal:
    def __init__(self, clock: TestClock) -> None:
        self.clock = clock
        self.sent: list[PendingOrder] = []
        self.orders: list[TerminalOrder] = []
        self.fills: list[TerminalFill] = []
        self.external = {"000001": 500, "600001": 200}
        self.sellable_cap: int | None = None
        self.fail_submit = False

    def capabilities(self) -> TerminalCapabilities:
        return TerminalCapabilities(True, "显式离线终端")

    def submit(self, pending: PendingOrder) -> str:
        self.sent.append(pending)
        if self.fail_submit:
            raise TimeoutError("发送结果未知")
        self.orders.append(
            TerminalOrder(
                pending.order_id,
                pending.stock_code,
                pending.trading_date,
                f"{len(self.sent):07d}",
                pending.quantity,
                pending.price_yuan,
                "accepted",
                0,
                Decimal(0),
            )
        )
        return "已发送"

    def fill(
        self, index: int, quantity: int, amount: str, status: str = "filled"
    ) -> None:
        order = self.orders[index]
        self.fills.append(
            TerminalFill(
                f"f{len(self.fills)}",
                order.contract_no,
                order.stock_code,
                self.clock().date(),
                quantity,
                Decimal(amount),
                Decimal("5"),
                order.trading_date,
            )
        )
        self.orders[index] = replace(
            order,
            status=status,
            filled_quantity=order.filled_quantity + quantity,
            filled_amount_yuan=order.filled_amount_yuan + Decimal(amount),
        )

    def query(self, pending: tuple[PendingOrder, ...]) -> TerminalSnapshot:
        quantities = dict(self.external)
        for fill in self.fills:
            order = next(
                row for row in self.orders if row.contract_no == fill.contract_no
            )
            side = next(row.side for row in self.sent if row.order_id == order.order_id)
            quantities[fill.stock_code] = quantities.get(fill.stock_code, 0) + (
                fill.quantity if side == "buy" else -fill.quantity
            )
        return TerminalSnapshot(
            self.clock(),
            True,
            tuple(self.orders),
            tuple(self.fills),
            Account(self.clock).snapshot(),
            tuple(
                AccountPosition(
                    code,
                    qty,
                    min(qty, self.sellable_cap)
                    if self.sellable_cap is not None
                    else qty,
                )
                for code, qty in quantities.items()
            ),
            "完整离线查询",
        )

    def cancel(self, pending: PendingOrder) -> str:
        return "撤单待确认"

    def close(self) -> None:
        pass


@contextmanager
def selling_runtime(
    tmp_path: Path,
) -> Generator[tuple[Runtime, TestClock, Terminal, Quotes]]:
    clock = TestClock()
    terminal, quotes = Terminal(clock), Quotes(clock)
    settings = Settings(data_dir=tmp_path / "data", source_token="fixture")
    initialize_database(settings)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=clock,
        pool_source=SimulatedPools(
            settings.source_token,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    json=response(
                        day=clock().date().isoformat(),
                        stocks=[{"stock_code": "000001", "stock_name": "甲"}],
                    ),
                )
            ),
        ),
        account_source=Account(clock),
        quote_source=quotes,
        monotonic=lambda: 100.0 + (clock() - NOW).total_seconds(),
        terminal=terminal,
    ) as runtime:
        yield runtime, clock, terminal, quotes


def buy(
    runtime: Runtime, terminal: Terminal, pool_id: str, selling: dict | None = None
) -> None:
    runtime.pools.save(pool_id, configuration(buying=budget(), selling=selling))
    run(runtime, pool_id, "pull_candidates", f"pull-{pool_id}")
    run(runtime, pool_id, "screen_candidates", f"screen-{pool_id}")
    run(runtime, pool_id, "buy_check", f"buy-{pool_id}")
    terminal.fill(len(terminal.orders) - 1, 900, "8910")
    run(runtime, pool_id, "order_query", f"fills-{pool_id}")


def test_holdings_distinguish_pool_shares_external_account_and_each_fill_t_plus_one(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        buy(runtime, terminal, "a")
        buy(runtime, terminal, "b")
        view = runtime.selling.view()
        assert [
            (row["pool_id"], row["quantity"], row["sellable_quantity"])
            for row in view["positions"]
        ] == [("a", 900, 0), ("b", 900, 0)]
        assert view["account_positions"][0]["quantity"] == 2300
        assert view["account_positions"][0]["external_quantity"] == 500
        assert view["account_positions"][1]["external_quantity"] == 200
        clock.now += timedelta(days=1)
        run(runtime, "a", "order_query", "refresh-next-day")
        assert [
            row["sellable_quantity"] for row in runtime.selling.view()["positions"]
        ] == [900, 900]


def test_multiple_conditions_sell_once_partial_fill_releases_actual_buy_principal(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, quotes):
        rules = {
            "take_profit_pct": "1",
            "max_holding_days": 1,
            "timed": {"trading_days": 1, "submit_time": "09:30"},
        }
        buy(runtime, terminal, "a", rules)
        buy(runtime, terminal, "b")
        same_day = run(runtime, "a", "sell_check", "same-day")
        assert same_day.status == "completed"
        assert len(terminal.sent) == 2
        clock.now += timedelta(days=1)
        quotes.last, quotes.bid = Decimal("10.5"), Decimal("10.49")
        first = run(runtime, "a", "sell_check", "sell")
        assert first.status == "completed"
        sell = next(
            row for row in runtime.orders.view()["orders"] if row["side"] == "sell"
        )
        assert terminal.sent[-1].side == "sell" and terminal.sent[-1].quantity == 900
        assert sell["reservation"]["quantity"] == 900
        assert set(runtime.selling.view()["checks"][0]["items"][0]["triggers"]) == {
            "take_profit",
            "duration",
            "timed",
        }
        duplicate = run(runtime, "a", "sell_check", "sell")
        run(runtime, "a", "sell_check", "sell-again")
        assert duplicate.operation_id == first.operation_id and len(terminal.sent) == 3
        terminal.fill(2, 200, "2100", "partially_filled")
        run(runtime, sell["order_id"], "order_query", "sell-partial")
        run(runtime, sell["order_id"], "order_query", "sell-dedup")
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "6930.00"
        assert runtime.pools.get("a")["budget"]["occupied_slots"] == 1
        assert runtime.pools.get("b")["budget"]["position_principal_yuan"] == "8910.00"
        remaining = next(
            row for row in runtime.orders.view()["orders"] if row["side"] == "sell"
        )
        assert remaining["reservation"]["quantity"] == 700
        terminal.fill(2, 700, "7350")
        run(runtime, sell["order_id"], "order_query", "sell-full")
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "0.00"
        assert runtime.pools.get("a")["budget"]["occupied_slots"] == 0


def test_rejected_or_cancelled_sell_pauses_pool_stock_until_explicit_resume(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, quotes):
        buy(runtime, terminal, "a", {"max_holding_days": 1})
        clock.now += timedelta(days=1)
        run(runtime, "a", "sell_check", "first-sell")
        sell = next(
            row for row in runtime.orders.view()["orders"] if row["side"] == "sell"
        )
        terminal.fill(1, 100, "1000", "cancelled")
        run(runtime, sell["order_id"], "order_query", "cancel-confirm")
        run(runtime, "a", "sell_check", "still-paused")
        assert len(terminal.sent) == 2
        assert "sell:a:000001" in {
            row["scope"] for row in runtime.orders.view()["pauses"]
        }
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "7920.00"
        quotes.bid = Decimal("9.80")
        resumed = run(runtime, sell["order_id"], "sell_resume", "resume-specific-stock")
        assert resumed.status == "completed" and resumed.target_id == sell["order_id"]
        assert len(terminal.sent) == 3 and terminal.sent[-1].quantity == 800
        assert terminal.sent[-1].price_yuan == Decimal("9.80")


def test_due_waits_for_valid_quote_then_reprices_in_current_stage_and_preserves_restart(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, quotes):
        buy(
            runtime,
            terminal,
            "a",
            {"timed": {"trading_days": 1, "submit_time": "09:15"}},
        )
        clock.now += timedelta(days=1)
        clock.now = clock.now.replace(hour=1, minute=20)
        quotes.phase = "auction"
        waiting = run(runtime, "a", "sell_check", "auction-unconfigured")
        assert waiting.status == "completed" and len(terminal.sent) == 1
        assert runtime.selling.view()["checks"][0]["items"][0]["triggers"] == ["timed"]
        quotes.tradable = False
        clock.now = clock.now.replace(hour=2, minute=0)
        quotes.phase = "continuous"
        run(runtime, "a", "sell_check", "suspended")
        quotes.tradable, quotes.age = True, 6
        run(runtime, "a", "sell_check", "stale")
        assert len(terminal.sent) == 1
        quotes.age, quotes.bid = 0, Decimal("9.70")
        run(runtime, "a", "sell_check", "valid-again")
        assert terminal.sent[-1].price_yuan == Decimal("9.70")
        assert terminal.sent[-1].quantity == 900


def test_external_hand_trade_pauses_only_affected_stock_before_new_sell(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        buy(runtime, terminal, "a", {"max_holding_days": 1})
        clock.now += timedelta(days=1)
        terminal.external["000001"] -= 100
        run(runtime, "a", "sell_check", "mismatch")
        assert len(terminal.sent) == 1
        assert {row["scope"] for row in runtime.orders.view()["pauses"]} == {
            "stock:000001"
        }
        assert runtime.selling.view()["account_positions"][0]["quantity"] == 1300
        assert (
            runtime.selling.view()["account_positions"][0]["expected_quantity"] == 1400
        )


def test_lots_filled_across_days_only_sell_prior_day_quantity_at_pool_average(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, quotes):
        runtime.pools.save(
            "a", configuration(buying=budget(), selling={"take_profit_pct": "1"})
        )
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        run(runtime, "a", "buy_check", "buy")
        terminal.fill(0, 400, "3960", "partially_filled")
        run(runtime, "a", "order_query", "first-fill")
        clock.now += timedelta(days=1)
        terminal.fill(0, 500, "5000")
        run(runtime, "a", "order_query", "second-fill")
        assert runtime.selling.view()["positions"][0]["sellable_quantity"] == 400
        quotes.last = Decimal("10.04")
        run(runtime, "a", "sell_check", "below-pool-threshold")
        assert len(terminal.sent) == 1
        quotes.last = Decimal("10.06")
        run(runtime, "a", "sell_check", "trigger-pool-average")
        assert terminal.sent[-1].quantity == 400
        terminal.fill(1, 400, "4000")
        run(runtime, "a", "order_query", "sold-prior-lot")
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "5000.00"


def test_latest_terminal_sellable_snapshot_is_checked_again_before_send(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, quotes):
        buy(runtime, terminal, "a", {"max_holding_days": 1})
        clock.now += timedelta(days=1)
        original = quotes.fetch

        def decreased_sellable(stock_code: str):
            terminal.sellable_cap = 100
            return original(stock_code)

        quotes.fetch = decreased_sellable
        run(runtime, "a", "sell_check", "latest-sellable")
        assert len(terminal.sent) == 1
        assert runtime.orders.view()["orders"][0]["status"] == "blocked"
        assert runtime.orders.view()["orders"][0]["reservation"]["quantity"] == 0


def test_unknown_sell_keeps_share_reservation_and_resume_cannot_bypass_stock_pause(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        buy(runtime, terminal, "a", {"max_holding_days": 1})
        clock.now += timedelta(days=1)
        terminal.fail_submit = True
        run(runtime, "a", "sell_check", "unknown-sell")
        sell = next(
            row for row in runtime.orders.view()["orders"] if row["side"] == "sell"
        )
        assert sell["status"] == "unknown" and sell["reservation"]["quantity"] == 900
        run(runtime, "a", "sell_check", "unknown-repeat")
        resume = run(runtime, sell["order_id"], "sell_resume", "unknown-resume")
        assert resume.status == "blocked" and len(terminal.sent) == 2


def test_auction_uses_explicit_previous_close_discount_and_valid_tick(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, quotes):
        buy(
            runtime,
            terminal,
            "a",
            {
                "timed": {"trading_days": 1, "submit_time": "09:20"},
                "auction_discount_pct": "2",
            },
        )
        clock.now += timedelta(days=1)
        clock.now = clock.now.replace(hour=1, minute=20)
        quotes.phase = "auction"
        run(runtime, "a", "sell_check", "auction")
        assert terminal.sent[-1].price_yuan == Decimal("9.80")


def test_holding_response_and_sell_rule_validation_use_public_api(
    tmp_path: Path,
) -> None:
    from fastapi.testclient import TestClient
    from trading.api import create_app

    clock = TestClock()
    settings = Settings(data_dir=tmp_path / "api-data")
    initialize_database(settings)
    with TestClient(
        create_app(
            settings,
            market_source=TradingCalendar(),
            clock=clock,
            account_source=Account(clock),
            quote_source=Quotes(clock),
            terminal=Terminal(clock),
        ),
        base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 1),
    ) as client:
        response = client.get("/api/holdings")
        assert response.status_code == 200
        assert response.json()["positions"] == []
        invalid = client.put(
            "/api/pools/a",
            json=configuration(
                selling={"timed": {"trading_days": 1, "submit_time": "15:00"}}
            ),
            headers={"origin": "http://127.0.0.1:8765"},
        )
        assert invalid.status_code == 422


def test_pool_odd_lot_is_not_account_odd_lot_and_cannot_bypass_sell_minimum(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        buy(runtime, terminal, "a", {"max_holding_days": 1})
        clock.now += timedelta(days=1)
        terminal.sellable_cap = 50
        run(runtime, "a", "sell_check", "pool-odd-lot")
        assert len(terminal.sent) == 1
        assert "零股" in runtime.selling.view()["checks"][0]["items"][0]["reason"]


def test_due_latch_survives_restart_and_pool_polling_pause_does_not_disable_sell(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, quotes):
        rules = {"timed": {"trading_days": 1, "submit_time": "09:30"}}
        buy(runtime, terminal, "a", rules)
        runtime.pools.save(
            "a", configuration(buying=budget(), selling=rules, polling_enabled=False)
        )
        clock.now += timedelta(days=1)
        quotes.tradable = False
        run(runtime, "a", "sell_check", "due-wait")
        assert runtime.selling.view()["checks"][0]["items"][0]["triggers"] == ["timed"]
        settings = runtime.settings
    clock.now += timedelta(days=1)
    quotes.tradable, quotes.bid = True, Decimal("9.80")
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=clock,
        account_source=Account(clock),
        quote_source=quotes,
        monotonic=lambda: 100.0 + (clock() - NOW).total_seconds(),
        terminal=terminal,
    ) as runtime:
        run(runtime, "a", "sell_check", "due-after-restart")
        assert terminal.sent[-1].side == "sell"
        assert terminal.sent[-1].price_yuan == Decimal("9.80")
        assert len(terminal.sent) == 2


def test_fill_contract_reuse_requires_exact_original_order_date(tmp_path: Path) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        runtime.pools.save("a", configuration(buying=budget()))
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        run(runtime, "a", "buy_check", "buy")
        clock.now += timedelta(days=1)
        terminal.fill(0, 900, "9000")
        terminal.fills[0] = replace(
            terminal.fills[0], original_order_date=clock().date()
        )
        run(runtime, "a", "order_query", "wrong-date-fill")
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "0.00"
        assert runtime.orders.view()["orders"][0]["reservation"]["quantity"] == 900
