from pathlib import Path
from typing import cast

import pytest
from test_buying import run
from test_orders import SimulatedTerminal, trading_runtime


@pytest.mark.parametrize(
    ("hour", "minute", "allowed"),
    [
        (1, 14, False),
        (1, 15, True),
        (1, 19, True),
        (1, 20, False),
        (1, 24, False),
        (1, 25, True),
        (1, 30, True),
        (3, 30, True),
        (4, 0, True),
        (5, 0, True),
        (6, 56, True),
        (6, 57, False),
        (7, 0, False),
    ],
)
def test_cancel_uses_confirmed_beijing_phase_without_requiring_a_quote(
    tmp_path: Path, hour: int, minute: int, allowed: bool
) -> None:
    from test_buying import NOW

    terminal = SimulatedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy")
        order = runtime.orders.view()["orders"][0]
        runtime.orders.clock = lambda: NOW.replace(hour=hour, minute=minute)
        result = run(runtime, order["order_id"], "order_cancel", "cancel")
        assert bool(terminal.cancelled) is allowed
        assert result.status == ("completed" if allowed else "blocked")
        if not allowed:
            assert result.error_code == "phase_cancel_blocked"


def test_lunch_does_not_relabel_a_fresh_snapshot_as_continuous_pricing(
    tmp_path: Path,
) -> None:
    from datetime import timedelta

    from test_selling import buy, selling_runtime

    with selling_runtime(tmp_path) as (runtime, clock, terminal, quotes):
        buy(runtime, terminal, "a", {"max_holding_days": 1})
        clock.now += timedelta(days=1)
        clock.now = clock.now.replace(hour=4)
        run(runtime, "a", "sell_check", "lunch")
        assert len(terminal.sent) == 1
        assert "阶段" in runtime.selling.view()["checks"][0]["items"][0]["reason"]


def test_active_sell_keeps_its_slot_until_final_order_evidence(tmp_path: Path) -> None:
    from dataclasses import replace
    from datetime import timedelta

    from test_buying import budget
    from test_pools import configuration
    from test_selling import buy, selling_runtime

    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        buy(runtime, terminal, "a", {"max_holding_days": 1})
        clock.now += timedelta(days=1)
        run(runtime, "a", "sell_check", "sell")
        sell = next(
            row for row in runtime.orders.view()["orders"] if row["side"] == "sell"
        )
        terminal.fill(1, 900, "8991")
        original_query = terminal.query

        def incomplete_order_evidence(pending):
            snapshot = original_query(pending)
            return replace(
                snapshot,
                orders=tuple(
                    row for row in snapshot.orders if row.order_id != sell["order_id"]
                ),
            )

        terminal.query = incomplete_order_evidence
        run(runtime, sell["order_id"], "order_query", "fill-only")
        assert runtime.pools.get("a")["budget"]["occupied_slots"] == 1
        runtime.pools.save(
            "a", configuration(buying=budget(allocation="slots", slots=1))
        )
        for action in ("pull_candidates", "screen_candidates", "buy_check"):
            run(runtime, "a", action, f"next-{action}")
        assert [row.side for row in terminal.sent] == ["buy", "sell"]
        terminal.query = original_query
        run(runtime, sell["order_id"], "order_query", "final-evidence")
        assert runtime.pools.get("a")["budget"]["occupied_slots"] == 0


def test_wall_clock_jump_is_persistent_until_explicit_reanchoring(
    tmp_path: Path,
) -> None:
    from datetime import timedelta

    from test_selling import selling_runtime

    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        from test_buying import budget
        from test_pools import configuration

        runtime.pools.save("a", configuration(buying=budget()))
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        run(runtime, "a", "buy_check", "buy")
        runtime.safety.monotonic = lambda: 100.0
        clock.now += timedelta(seconds=60)
        result = run(runtime, terminal.sent[0].order_id, "order_cancel", "jump")
        assert result.status == "blocked" and result.error_code == "clock_paused"
        clock.now -= timedelta(seconds=60)
        run(runtime, terminal.sent[0].order_id, "order_cancel", "after-correction")
        assert terminal.sent and not getattr(terminal, "cancelled", [])
        assert "clock" in {row["scope"] for row in runtime.orders.view()["pauses"]}
        from trading.safety import TimeRecoveryRequest

        recovered = runtime.safety.resume(
            TimeRecoveryRequest(
                request_id="checked-clock",
                scope="clock",
                confirmed_date=clock().date(),
                confirmed_phase="morning",
                source="已核对操作系统校时及交易阶段",
            )
        )
        assert recovered["status"] == "passed"
        assert "clock" not in {row["scope"] for row in runtime.orders.view()["pauses"]}
        assert runtime.overview()["automation"] == {"buy": False, "sell": False}


def test_automation_requires_current_scope_confirmation_and_restart_closes_switches(
    tmp_path: Path,
) -> None:
    from test_buying import budget
    from test_pools import configuration
    from trading.automation import AutomationChange

    terminal = SimulatedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        preview = runtime.automation.preview("buy")
        assert preview["pools"][0]["pool_id"] == "a"
        assert preview["enabled"] is False
        changed = runtime.automation.change(
            AutomationChange(
                request_id="enable-buy",
                side="buy",
                enabled=True,
                preview_token=preview["preview_token"],
                confirmed_pool_ids=["a"],
            )
        )
        assert changed["status"] == "passed"
        assert runtime.overview()["automation"] == {"buy": True, "sell": False}
        runtime.pools.save("a", configuration(buying=budget()))
        with pytest.raises(Exception, match="预览"):
            runtime.automation.change(
                AutomationChange(
                    request_id="stale-confirm",
                    side="sell",
                    enabled=True,
                    preview_token=preview["preview_token"],
                    confirmed_pool_ids=["a"],
                )
            )
        runtime.automation.change(
            AutomationChange(request_id="disable", side="buy", enabled=False)
        )
        assert runtime.overview()["automation"] == {"buy": False, "sell": False}
        assert runtime.automation.view()["sell_interval_seconds"] == 5


def test_disable_and_reenable_during_quote_fetch_cannot_revive_old_automatic_send(
    tmp_path: Path,
) -> None:
    from test_buying import SimulatedQuotes
    from trading.automation import AutomationChange
    from trading.services import OperationRequest

    terminal = SimulatedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        preview = runtime.automation.preview("buy")
        runtime.automation.change(
            AutomationChange(
                request_id="on",
                side="buy",
                enabled=True,
                preview_token=preview["preview_token"],
                confirmed_pool_ids=["a"],
            )
        )
        original = SimulatedQuotes().fetch
        switched = False

        def quote_with_toggle(stock_code: str):
            nonlocal switched
            if not switched:
                switched = True
                runtime.automation.change(
                    AutomationChange(request_id="off", side="buy", enabled=False)
                )
                preview = runtime.automation.preview("buy")
                runtime.automation.change(
                    AutomationChange(
                        request_id="on-again",
                        side="buy",
                        enabled=True,
                        preview_token=preview["preview_token"],
                        confirmed_pool_ids=["a"],
                    )
                )
            return original(stock_code)

        cast(SimulatedQuotes, runtime.quotes).fetch = quote_with_toggle
        task = runtime.tasks.submit(
            OperationRequest(
                request_id="old-automatic", action="buy_check", target_id="a"
            ),
            "scheduler",
        )
        runtime.tasks.wait()
        assert terminal.sent == []
        assert runtime.pools.get("a")["budget"]["reserved_principal_yuan"] == "0.00"
        order = runtime.orders.view()["orders"][0]
        assert order["status"] == "blocked" and order["possible_send_at"] is None
        assert runtime.tasks.get(task.operation_id) is not None


def test_scheduler_only_runs_current_future_ticks_in_stable_pool_order(
    tmp_path: Path,
) -> None:
    from test_buying import budget
    from test_pools import configuration
    from test_selling import selling_runtime
    from trading.automation import AutomationChange

    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        runtime.pools.save(
            "last",
            configuration(
                processing_order=3,
                buying=budget(),
                polling_start="10:00",
                polling_end="10:01",
                polling_interval_seconds=5,
            ),
        )
        runtime.pools.save(
            "first",
            configuration(
                processing_order=1,
                buying=budget(),
                polling_start="10:00",
                polling_end="10:01",
                polling_interval_seconds=5,
            ),
        )
        preview = runtime.automation.preview("buy")
        runtime.automation.change(
            AutomationChange(
                request_id="enable",
                side="buy",
                enabled=True,
                preview_token=preview["preview_token"],
                confirmed_pool_ids=["first", "last"],
            )
        )
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        assert not terminal.sent
        clock.now = clock.now.replace(second=5)
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        tasks = [row for row in runtime.tasks.recent() if row.action == "pool_poll"]
        assert len(tasks) == 2
        assert [row.side for row in terminal.sent] == ["buy", "buy"]
        orders = sorted(
            runtime.orders.view()["orders"], key=lambda row: row["updated_at"]
        )
        assert terminal.sent[0].order_id == next(
            row["order_id"] for row in orders if row["pool_id"] == "first"
        )
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        assert len(terminal.sent) == 2
        clock.now = clock.now.replace(second=17)
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        assert (
            len([row for row in runtime.tasks.recent() if row.action == "pool_poll"])
            == 2
        )


def test_offline_evidence_does_not_open_any_production_market_and_is_persistent(
    tmp_path: Path,
) -> None:
    from test_pools import TradingCalendar
    from trading.acceptance import AcceptanceRecord
    from trading.config import Settings
    from trading.deployment import initialize_database, open_runtime

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    with open_runtime(settings, market_source=TradingCalendar()) as runtime:
        listing = runtime.acceptance.view()
        assert {entry["key"] for entry in listing["markets"]} == {
            "main",
            "chinext",
            "star",
            "beijing",
        }
        assert all(not entry["available"] for entry in listing["markets"])
        runtime.acceptance.record(
            AcceptanceRecord(
                evidence_id="offline-main",
                scope="market",
                key="main",
                item="identity",
                result="passed",
                verification="offline",
                version="fixture-v1",
                reference="临时模拟证券样例",
                notes="只验证离线逻辑",
            )
        )
        assert runtime.status()["capabilities"]["markets"] == {
            "available": False,
            "message": "各板块依据独立真实验收证据开放",
        }
    with open_runtime(settings, market_source=TradingCalendar()) as runtime:
        evidence = runtime.acceptance.view()["evidence"]
        assert evidence[0]["evidence_id"] == "offline-main"
        assert all(
            not entry["available"] for entry in runtime.acceptance.view()["markets"]
        )


def test_calendar_conflict_needs_explicit_full_cache_reconciliation(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from test_selling import selling_runtime
    from trading.safety import TimeRecoveryRequest

    with selling_runtime(tmp_path) as (runtime, clock, _, _):
        runtime.calendar.current_trading_date()
        original = runtime.market_source.query_trade_dates

        def adjusted(start, end):
            return [
                replace(row, is_trading_day=False) if row.day == clock().date() else row
                for row in original(start, end)
            ]

        from test_pools import TradingCalendar

        cast(TradingCalendar, runtime.market_source).query_trade_dates = adjusted
        assert (
            runtime.calendar.calendar(
                clock().date(), clock().date(), refresh=True
            ).state
            == "conflict"
        )
        cast(TradingCalendar, runtime.market_source).query_trade_dates = original
        assert (
            runtime.calendar.calendar(
                clock().date(), clock().date(), refresh=True
            ).state
            == "conflict"
        )
        result = runtime.safety.resume(
            TimeRecoveryRequest(
                request_id="calendar-checked",
                scope="calendar",
                confirmed_date=clock().date(),
                confirmed_phase="morning",
                source="已核对日历实际覆盖和现行交易日期规则",
            )
        )
        assert result["status"] == "passed"
        assert runtime.calendar.current_trading_date().state == "valid"


def test_seller_and_existing_order_tracking_are_independent_of_buy_polling(
    tmp_path: Path,
) -> None:
    from datetime import timedelta

    from test_buying import budget
    from test_pools import configuration
    from test_selling import buy, selling_runtime
    from trading.automation import AutomationChange, AutomationSettings

    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        buy(runtime, terminal, "a", {"max_holding_days": 1})
        runtime.pools.save(
            "a",
            configuration(
                buying=budget(), selling={"max_holding_days": 1}, polling_enabled=False
            ),
        )
        clock.now += timedelta(days=1)
        runtime.scheduler.rebuild()
        preview = runtime.automation.preview("sell")
        runtime.automation.change(
            AutomationChange(
                request_id="sell-on",
                side="sell",
                enabled=True,
                preview_token=preview["preview_token"],
                confirmed_pool_ids=["a"],
            )
        )
        clock.now += timedelta(seconds=5)
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        assert [row.side for row in terminal.sent] == ["buy", "sell"]
        runtime.automation.change(
            AutomationChange(request_id="sell-off", side="sell", enabled=False)
        )
        clock.now += timedelta(seconds=5)
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        assert any(row.action == "order_query" for row in runtime.tasks.recent())
        assert len(terminal.sent) == 2
        runtime.automation.save_settings(
            AutomationSettings(sell_interval_seconds=8, order_tracking=False)
        )
        clock.now += timedelta(seconds=5)
        count = len(runtime.tasks.recent())
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        assert len(runtime.tasks.recent()) == count


def test_normal_calendar_failure_uses_valid_cache_and_recovers_without_old_ticks(
    tmp_path: Path,
) -> None:
    from test_buying import budget
    from test_pools import configuration
    from test_selling import selling_runtime
    from trading.automation import AutomationChange
    from trading.market_data import SourceError

    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        runtime.pools.save(
            "a",
            configuration(
                buying=budget(),
                polling_start="10:00",
                polling_end="10:01",
                polling_interval_seconds=5,
            ),
        )
        original = runtime.market_source.query_trade_dates

        def failed(start, end):
            raise SourceError("timeout", "离线模拟普通日历刷新超时")

        from test_pools import TradingCalendar

        cast(TradingCalendar, runtime.market_source).query_trade_dates = failed
        assert (
            runtime.calendar.calendar(
                clock().date(), clock().date(), refresh=True
            ).state
            == "valid"
        )
        preview = runtime.automation.preview("buy")
        runtime.automation.change(
            AutomationChange(
                request_id="on-cache",
                side="buy",
                enabled=True,
                preview_token=preview["preview_token"],
                confirmed_pool_ids=["a"],
            )
        )
        clock.now = clock.now.replace(second=7)
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        assert not terminal.sent
        cast(TradingCalendar, runtime.market_source).query_trade_dates = original
        assert (
            runtime.calendar.calendar(
                clock().date(), clock().date(), refresh=True
            ).state
            == "valid"
        )
        clock.now = clock.now.replace(second=10)
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        assert len(terminal.sent) == 1
        assert runtime.automation.view()["buy"] is True


def test_polling_window_starts_on_first_future_tick_and_excludes_end(
    tmp_path: Path,
) -> None:
    from test_pools import configuration
    from test_selling import selling_runtime

    with selling_runtime(tmp_path) as (runtime, clock, _, _):
        clock.now = clock.now.replace(hour=1, minute=59, second=59)
        runtime.pools.save(
            "a",
            configuration(
                polling_start="10:00", polling_end="10:01", polling_interval_seconds=30
            ),
        )
        clock.now = clock.now.replace(hour=2, minute=0, second=0)
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        assert (
            len([row for row in runtime.tasks.recent() if row.action == "pool_poll"])
            == 1
        )
        clock.now = clock.now.replace(minute=1)
        runtime.scheduler.dispatch()
        runtime.tasks.wait()
        assert (
            len([row for row in runtime.tasks.recent() if row.action == "pool_poll"])
            == 1
        )


@pytest.mark.parametrize("seconds", [60, -60])
def test_clock_jump_blocks_manual_buy_until_reanchor(
    tmp_path: Path, seconds: int
) -> None:
    from datetime import timedelta

    from test_buying import budget
    from test_pools import configuration
    from test_selling import selling_runtime

    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        runtime.pools.save("a", configuration(buying=budget()))
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        runtime.safety.monotonic = lambda: 100.0
        clock.now += timedelta(seconds=seconds)
        run(runtime, "a", "buy_check", "jumped-buy")
        assert not terminal.sent
        assert "clock" in {row["scope"] for row in runtime.orders.view()["pauses"]}
        clock.now -= timedelta(seconds=seconds)
        run(runtime, "a", "buy_check", "corrected-buy")
        assert not terminal.sent


def test_restart_disables_automatic_switch_and_does_not_replay_old_ticks(
    tmp_path: Path,
) -> None:
    from test_buying import budget
    from test_pools import TradingCalendar, configuration
    from test_selling import selling_runtime
    from trading.automation import AutomationChange
    from trading.deployment import open_runtime

    with selling_runtime(tmp_path) as (runtime, clock, terminal, quotes):
        runtime.pools.save(
            "a",
            configuration(
                buying=budget(),
                polling_start="10:00",
                polling_end="10:01",
                polling_interval_seconds=5,
            ),
        )
        preview = runtime.automation.preview("buy")
        runtime.automation.change(
            AutomationChange(
                request_id="pre-restart-on",
                side="buy",
                enabled=True,
                preview_token=preview["preview_token"],
                confirmed_pool_ids=["a"],
            )
        )
        settings = runtime.settings
    clock.now = clock.now.replace(second=17)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=clock,
        quote_source=quotes,
        terminal=terminal,
        monotonic=lambda: (
            100.0 + (clock() - __import__("test_buying").NOW).total_seconds()
        ),
    ) as restarted:
        assert restarted.automation.view()["buy"] is False
        assert restarted.automation.view()["sell"] is False
        restarted.scheduler.dispatch()
        restarted.tasks.wait()
        assert not [
            row for row in restarted.tasks.recent() if row.action == "pool_poll"
        ]


def test_scheduler_only_action_cannot_be_requested_as_manual_buy_bypass(
    tmp_path: Path,
) -> None:
    from trading.services import OperationRequest, RequestConflict

    with trading_runtime(tmp_path, SimulatedTerminal()) as runtime:
        with pytest.raises(RequestConflict, match="调度"):
            runtime.tasks.submit(
                OperationRequest(
                    request_id="manual-poll", action="pool_poll", target_id="a"
                ),
                "manual",
            )
