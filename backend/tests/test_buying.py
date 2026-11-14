from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from test_pools import TradingCalendar, configuration, response
from trading.buying import AccountSnapshot
from trading.config import Settings
from trading.deployment import Runtime, initialize_database, open_runtime
from trading.pool_source import PoolSource
from trading.quotes import Quote, stock_board
from trading.services import Action, OperationRequest, TaskProgress

NOW = datetime(2026, 11, 13, 2, tzinfo=UTC)


class SimulatedAccount:
    def snapshot(self) -> AccountSnapshot:
        return AccountSnapshot(Decimal("30000"), NOW, True, "测试账户完整快照")


class SimulatedQuotes:
    def fetch(self, stock_code: str) -> Quote:
        return Quote(
            stock_code,
            stock_board(stock_code),
            "测试行情",
            NOW.date(),
            NOW,
            NOW,
            100.0,
            Decimal("10"),
            Decimal("9.99"),
            Decimal("10"),
            Decimal("10"),
            Decimal("9"),
            Decimal("11"),
            tradable=True,
            phase="continuous",
            validity="valid",
            market_accepted=True,
            message="显式离线证据",
        )

    def close(self) -> None:
        pass


class SimulatedPools(PoolSource):
    def fetch(self, source: str, day: date, fetched_at: str) -> list[dict[str, object]]:
        candidates = super().fetch(source, day, fetched_at)
        for candidate in candidates:
            candidate["identity_validity"] = "valid"
            opening = candidate["open_rise"]
            assert isinstance(opening, dict)
            opening["validity"] = "valid"
        return candidates


def budget(**changes: object) -> dict[str, object]:
    return {
        "budget_yuan": "10000",
        "allocation": "equal_cash",
        "slots": None,
        "commission_rate": "0.0003",
        "minimum_commission_yuan": "5",
        "transfer_rate": "0.00001",
        "fee_basis": "离线测试费率，须按账户确认",
        "buy_slippage_pct": "0",
        **changes,
    }


def run(
    runtime: Runtime, pool_id: str, action: Action, request_id: str
) -> TaskProgress:
    task = runtime.tasks.submit(
        OperationRequest(request_id=request_id, action=action, target_id=pool_id),
        "manual",
    )
    runtime.tasks.wait()
    progress = runtime.tasks.get(task.operation_id)
    assert progress is not None
    return progress


def test_buy_plan_reserves_fixed_amounts_with_fees_persists_and_deduplicates(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data", source_token="fixture")
    initialize_database(settings)
    stocks: list[dict[str, object]] = [
        {"stock_code": "000001", "stock_name": "甲", "open_rise": 2},
        {"stock_code": "600001", "stock_name": "乙", "open_rise": 2},
    ]
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        pool_transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=response(stocks=stocks))
        ),
        pool_source=SimulatedPools(
            settings.source_token,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=response(stocks=stocks))
            ),
        ),
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        monotonic=lambda: 100.0,
    ) as runtime:
        runtime.pools.save("a", configuration(buying=budget()))
        run(runtime, "a", "pull_candidates", "pull-a")
        run(runtime, "a", "screen_candidates", "screen-a")
        completed = run(runtime, "a", "buy_check", "buy-a")
        assert completed.status == "completed"
        detail = runtime.pools.get("a")
        plan = detail["buy_plan"]
        assert plan["operation_id"] == completed.operation_id
        assert plan["batch_id"] == detail["batch"]["batch_id"]
        assert plan["configuration_version"] == detail["version"]
        assert [
            (
                item["allocation_yuan"],
                item["quantity"],
                item["principal_yuan"],
                item["fee_yuan"],
            )
            for item in plan["items"]
        ] == [("5000.00", 400, "4000.00", "5.04"), ("5000.00", 400, "4000.00", "5.04")]
        assert detail["budget"]["reserved_principal_yuan"] == "8000.00"
        assert detail["budget"]["remaining_yuan"] == "2000.00"
        assert detail["budget"]["reserved_fee_yuan"] == "10.08"
        assert detail["account"]["available_cash_yuan"] == "30000.00"
        assert detail["account"]["unreserved_cash_yuan"] == "21989.92"
        duplicate = run(runtime, "a", "buy_check", "buy-a")
        assert duplicate.operation_id == completed.operation_id
        run(runtime, "a", "buy_check", "buy-again")
        assert all(
            item["status"] == "skipped"
            for item in runtime.pools.get("a")["buy_plan"]["items"]
        )
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        monotonic=lambda: 100.0,
    ) as runtime:
        assert runtime.pools.get("a")["budget"]["reserved_principal_yuan"] == "8000.00"
        assert (
            runtime.pools.get("a")["buy_plans"][1]["operation_id"]
            == completed.operation_id
        )


def test_queued_pools_compete_in_configuration_order_without_resizing(
    tmp_path: Path,
) -> None:
    from threading import Event

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture")
    initialize_database(settings)
    started, release = Event(), Event()

    class CashAccount(SimulatedAccount):
        def snapshot(self) -> AccountSnapshot:
            return AccountSnapshot(Decimal("6000"), NOW, True, "测试资金")

    stocks: list[dict[str, object]] = [
        {"stock_code": "000001", "stock_name": "甲", "open_rise": 2}
    ]
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        pool_source=SimulatedPools(
            settings.source_token,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=response(stocks=stocks))
            ),
        ),
        account_source=CashAccount(),
        quote_source=SimulatedQuotes(),
        monotonic=lambda: 100.0,
    ) as runtime:
        for pool_id, order in [("b", 2), ("a", 1)]:
            runtime.pools.save(
                pool_id,
                configuration(
                    processing_order=order, buying=budget(budget_yuan="5000")
                ),
            )
            run(runtime, pool_id, "pull_candidates", f"pull-{pool_id}")
            run(runtime, pool_id, "screen_candidates", f"screen-{pool_id}")

        def pause() -> None:
            started.set()
            assert release.wait(5)

        runtime.tasks.status_check = pause
        runtime.tasks.submit(
            OperationRequest(request_id="pause", action="status_check"), "manual"
        )
        assert started.wait(5)
        try:
            runtime.tasks.submit(
                OperationRequest(request_id="buy-b", action="buy_check", target_id="b"),
                "scheduler",
            )
            runtime.tasks.submit(
                OperationRequest(request_id="buy-a", action="buy_check", target_id="a"),
                "manual",
            )
        finally:
            release.set()
        runtime.tasks.wait()
        first = runtime.pools.get("a")["buy_plan"]["items"][0]
        second = runtime.pools.get("b")["buy_plan"]["items"][0]
        assert first["status"] == "reserved" and second["status"] == "skipped"
        assert second["quantity"] == 400 and second["principal_yuan"] == "4000.00"
        assert "不缩量" in second["reason"]


def test_slow_quote_rechecks_latest_cash_without_changing_prepared_quantity(
    tmp_path: Path,
) -> None:
    class ChangingAccount(SimulatedAccount):
        cash = Decimal("30000")

        def snapshot(self) -> AccountSnapshot:
            return AccountSnapshot(self.cash, NOW, True, "测试账户")

    account = ChangingAccount()

    class SlowQuotes(SimulatedQuotes):
        def fetch(self, stock_code: str) -> Quote:
            account.cash = Decimal("3000")
            return super().fetch(stock_code)

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture")
    initialize_database(settings)
    stocks: list[dict[str, object]] = [{"stock_code": "000001", "stock_name": "甲"}]
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        pool_source=SimulatedPools(
            settings.source_token,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=response(stocks=stocks))
            ),
        ),
        account_source=account,
        quote_source=SlowQuotes(),
        monotonic=lambda: 100.0,
    ) as runtime:
        runtime.pools.save("a", configuration(buying=budget(budget_yuan="5000")))
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        run(runtime, "a", "buy_check", "buy")
        item = runtime.pools.get("a")["buy_plan"]["items"][0]
        assert item["quantity"] == 400 and item["status"] == "skipped"
        assert runtime.pools.get("a")["budget"]["reserved_principal_yuan"] == "0.00"


@pytest.mark.parametrize(
    "code,amount,expected",
    [
        ("000001", "2030", 200),
        ("300001", "2030", 200),
        ("688001", "2030", 202),
        ("920001", "1030", 102),
        ("688001", "2000", None),
        ("300001", "4000000", None),
    ],
)
def test_market_minimum_increment_and_maximum_apply_after_fee_reserve(
    tmp_path: Path, code: str, amount: str, expected: int | None
) -> None:
    settings = Settings(data_dir=tmp_path / "data", source_token="fixture")
    initialize_database(settings)
    stocks: list[dict[str, object]] = [{"stock_code": code, "stock_name": "甲"}]
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        pool_source=SimulatedPools(
            settings.source_token,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=response(stocks=stocks))
            ),
        ),
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        monotonic=lambda: 100.0,
    ) as runtime:
        runtime.pools.save("a", configuration(buying=budget(budget_yuan=amount)))
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        run(runtime, "a", "buy_check", "buy")
        item = runtime.pools.get("a")["buy_plan"]["items"][0]
        assert item["quantity"] == expected
        assert item["status"] == ("reserved" if expected is not None else "skipped")
        if expected is None:
            assert "申报数量" in item["reason"] or "单笔上限" in item["reason"]


def test_cash_split_excludes_bad_quote_before_amounts_are_fixed(tmp_path: Path) -> None:
    class Quotes(SimulatedQuotes):
        def fetch(self, stock_code: str) -> Quote:
            quote = super().fetch(stock_code)
            return replace(quote, upper_limit=None) if stock_code == "000001" else quote

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture")
    initialize_database(settings)
    stocks: list[dict[str, object]] = [
        {"stock_code": "000001", "stock_name": "甲"},
        {"stock_code": "600001", "stock_name": "乙"},
    ]
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        pool_source=SimulatedPools(
            settings.source_token,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=response(stocks=stocks))
            ),
        ),
        account_source=SimulatedAccount(),
        quote_source=Quotes(),
        monotonic=lambda: 100.0,
    ) as runtime:
        runtime.pools.save("a", configuration(buying=budget()))
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        run(runtime, "a", "buy_check", "buy")
        items = runtime.pools.get("a")["buy_plan"]["items"]
        assert items[0]["status"] == "skipped" and items[0]["allocation_yuan"] is None
        assert items[1]["allocation_yuan"] == "10000.00" and items[1]["quantity"] == 900


def test_slots_sort_stably_and_keep_principal_budget_across_dates(
    tmp_path: Path,
) -> None:
    from sqlalchemy.orm import Session
    from trading.models import PoolPositionLedger

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture")
    initialize_database(settings)
    stocks: list[dict[str, object]] = [
        {"stock_code": "000001", "stock_name": "甲", "open_rise": 2},
        {"stock_code": "600001", "stock_name": "乙", "open_rise": 2},
        {"stock_code": "600002", "stock_name": "丙", "open_rise": 3},
    ]
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        pool_source=SimulatedPools(
            settings.source_token,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=response(stocks=stocks))
            ),
        ),
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        monotonic=lambda: 100.0,
    ) as runtime:
        runtime.pools.save(
            "a",
            configuration(
                sort="open_rise_desc",
                buying=budget(budget_yuan="15000", allocation="slots", slots=3),
            ),
        )
        # 外部成交边界的人造前日归属证据；不把账户既有持仓自动接管为股池持仓。
        with Session(runtime.engine) as session:
            session.add(
                PoolPositionLedger(
                    pool_id="a",
                    stock_code="600003",
                    quantity=400,
                    principal_yuan="4000.00",
                )
            )
            session.commit()
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        run(runtime, "a", "buy_check", "buy")
        detail = runtime.pools.get("a")
        assert [
            (item["stock_code"], item["status"]) for item in detail["buy_plan"]["items"]
        ] == [("600002", "reserved"), ("000001", "reserved"), ("600001", "skipped")]
        assert detail["budget"]["occupied_slots"] == 3
        assert detail["budget"]["position_principal_yuan"] == "4000.00"
        assert detail["budget"]["remaining_yuan"] == "3000.00"


@pytest.mark.parametrize(
    "failure",
    [
        "source_date",
        "stale",
        "future",
        "market",
        "suspended",
        "tick",
        "book",
        "bounds",
        "phase",
    ],
)
def test_quote_constraints_block_plan_without_price_fallback(
    tmp_path: Path, failure: str
) -> None:
    from datetime import timedelta

    class Quotes(SimulatedQuotes):
        def fetch(self, stock_code: str) -> Quote:
            quote = super().fetch(stock_code)
            if failure == "source_date":
                return replace(quote, source_trading_date=None)
            if failure == "stale":
                return replace(quote, source_time=NOW - timedelta(seconds=6))
            if failure == "future":
                return replace(quote, fetched_monotonic=101.0)
            if failure == "market":
                return replace(quote, market_accepted=False)
            if failure == "suspended":
                return replace(quote, tradable=False)
            if failure == "tick":
                return replace(quote, ask1=Decimal("10.001"))
            if failure == "book":
                return replace(quote, ask1=None)
            if failure == "bounds":
                return replace(quote, lower_limit=None)
            return replace(quote, phase="auction")

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture")
    initialize_database(settings)
    stocks: list[dict[str, object]] = [{"stock_code": "000001", "stock_name": "甲"}]
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        pool_source=SimulatedPools(
            settings.source_token,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=response(stocks=stocks))
            ),
        ),
        account_source=SimulatedAccount(),
        quote_source=Quotes(),
        monotonic=lambda: 100.0,
    ) as runtime:
        runtime.pools.save("a", configuration(buying=budget()))
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        run(runtime, "a", "buy_check", "buy")
        item = runtime.pools.get("a")["buy_plan"]["items"][0]
        assert item["quantity"] is None and item["status"] == "skipped"
        assert (
            item["reason"]
            and runtime.pools.get("a")["budget"]["reserved_principal_yuan"] == "0.00"
        )


@pytest.mark.anyio
async def test_api_shares_buy_check_plan_and_preserves_validation_fields(
    tmp_path: Path,
) -> None:
    from trading.api import create_app

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture")
    initialize_database(settings)
    stocks: list[dict[str, object]] = [{"stock_code": "000001", "stock_name": "甲"}]
    app = create_app(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        pool_source=SimulatedPools(
            settings.source_token,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=response(stocks=stocks))
            ),
        ),
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        monotonic=lambda: 100.0,
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8765",
            headers={"origin": "http://127.0.0.1:8765"},
        ) as client,
    ):
        invalid = await client.put(
            "/api/pools/a", json=configuration(buying=budget(commission_rate=""))
        )
        assert (
            invalid.status_code == 422
            and "body.buying.commission_rate" in invalid.json()["fields"]
        )
        assert (
            await client.put("/api/pools/a", json=configuration(buying=budget()))
        ).status_code == 200
        for action in ["pull_candidates", "screen_candidates", "buy_check"]:
            accepted = await client.post(
                "/api/operations",
                json={"request_id": action, "action": action, "target_id": "a"},
            )
            assert accepted.status_code == 202
            app.state.runtime.tasks.wait()
        first = (await client.get("/api/pools/a")).json()
        repeated = await client.post(
            "/api/operations",
            json={"request_id": "buy_check", "action": "buy_check", "target_id": "a"},
        )
        assert repeated.json()["operation_id"] == first["buy_plan"]["operation_id"]
        assert first["buy_plan"]["items"][0]["status"] == "reserved"
        assert first["budget"]["reserved_principal_yuan"] == "9000.00"
