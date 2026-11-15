import sqlite3
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from test_buying import run
from test_selling import buy, selling_runtime
from trading.orders import (
    ExternalFillAttribution,
    ExternalReconciliationRequest,
    ResumeRequest,
)
from trading.terminal import TerminalFill


def test_daily_external_fill_reconciliation_preserves_pool_lots_and_requires_resume(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        external: list[TerminalFill] = []

        def snapshot(pending):
            return replace(
                query(pending),
                fills=tuple(terminal.fills + external),
                history_complete=True,
                history_start=clock().date(),
                history_end=clock().date(),
            )

        terminal.query = snapshot
        buy(runtime, terminal, "a")
        terminal.external["000001"] += 100
        external.append(
            TerminalFill(
                "manual-1",
                "manual-contract",
                "000001",
                clock().date(),
                100,
                Decimal("1000"),
                Decimal("5"),
                clock().date(),
                side="buy",
            )
        )
        run(runtime, "a", "order_query", "manual-difference")
        request = ExternalReconciliationRequest(
            request_id="manual-reconcile",
            stock_code="000001",
            history_start=clock().date(),
            history_end=clock().date(),
            external_fills=[
                ExternalFillAttribution(
                    **{
                        name: getattr(external[0], name)
                        for name in external[0].__dataclass_fields__
                    },
                    ownership="account_external",
                )
            ],
            source="终端完整历史逐笔核对",
        )
        result = runtime.orders.reconcile_external(request)
        assert result["status"] == "passed", result["message"]
        holding = next(
            row
            for row in runtime.selling.view()["account_positions"]
            if row["stock_code"] == "000001"
        )
        assert (
            holding["quantity"],
            holding["expected_quantity"],
            holding["external_quantity"],
        ) == (1500, 1500, 600)
        assert runtime.selling.view()["positions"][0]["quantity"] == 900
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "8910.00"
        assert runtime.orders.reconcile_external(request) == result
        again = request.model_copy(update={"request_id": "manual-again"})
        assert runtime.orders.reconcile_external(again)["status"] == "passed"
        assert runtime.orders.view()["pauses"][0]["scope"] == "stock:000001"
        assert runtime.overview()["automation"] == {"buy": False, "sell": False}
        assert (
            runtime.orders.resume(
                ResumeRequest(request_id="resume-manual", scope="stock:000001")
            )["status"]
            == "passed"
        )
        assert runtime.orders.view()["pauses"] == []


def test_external_sell_cannot_borrow_system_shares_before_later_external_buy(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        external: list[TerminalFill] = []
        terminal.query = lambda pending: replace(
            query(pending),
            fills=tuple(terminal.fills + external),
            history_complete=True,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        external.extend(
            [
                TerminalFill(
                    "manual-sale",
                    "sell-manual",
                    "000001",
                    clock().date(),
                    600,
                    Decimal("6000"),
                    Decimal("5"),
                    clock().date(),
                    side="sell",
                ),
                TerminalFill(
                    "manual-buy",
                    "buy-manual",
                    "000001",
                    clock().date(),
                    700,
                    Decimal("7000"),
                    Decimal("5"),
                    clock().date(),
                    side="buy",
                ),
            ]
        )
        terminal.external["000001"] += 100
        run(runtime, "a", "order_query", "external-difference")
        request = ExternalReconciliationRequest(
            request_id="ambiguous-order",
            stock_code="000001",
            history_start=clock().date(),
            history_end=clock().date(),
            source="缺少日内顺序不能扣减系统份额",
            external_fills=[
                ExternalFillAttribution(
                    **{name: getattr(fill, name) for name in fill.__dataclass_fields__},
                    ownership="account_external",
                )
                for fill in external
            ],
        )
        result = runtime.orders.reconcile_external(request)
        assert result["status"] == "failed"
        holding = next(
            row
            for row in runtime.selling.view()["account_positions"]
            if row["stock_code"] == "000001"
        )
        assert (holding["expected_quantity"], holding["external_quantity"]) == (
            1400,
            500,
        )
        assert runtime.selling.view()["positions"][0]["quantity"] == 900


def test_initial_same_day_external_fill_is_not_counted_again(tmp_path: Path) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        old = TerminalFill(
            "before",
            "manual-before",
            "000001",
            clock().date(),
            200,
            Decimal("2000"),
            Decimal("5"),
            clock().date(),
            side="buy",
        )
        external = [old]
        terminal.query = lambda pending: replace(
            query(pending),
            fills=tuple(terminal.fills + external),
            history_complete=True,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        fresh = replace(
            old,
            trade_id="after",
            contract_no="manual-after",
            quantity=100,
            amount_yuan=Decimal("1000"),
        )
        external.append(fresh)
        terminal.external["000001"] += 100
        run(runtime, "a", "order_query", "external-later")
        request = ExternalReconciliationRequest(
            request_id="same-day",
            stock_code="000001",
            history_start=clock().date(),
            history_end=clock().date(),
            source="只补核基线后逐笔成交",
            external_fills=[
                ExternalFillAttribution(
                    **{
                        name: getattr(fresh, name)
                        for name in fresh.__dataclass_fields__
                    },
                    ownership="account_external",
                )
            ],
        )
        result = runtime.orders.reconcile_external(request)
        assert result["status"] == "passed", result["message"]
        holding = next(
            row
            for row in runtime.selling.view()["account_positions"]
            if row["stock_code"] == "000001"
        )
        assert holding["expected_quantity"] == 1500
        external[0] = replace(old, fee_yuan=Decimal("6"))
        conflict = runtime.orders.reconcile_external(
            request.model_copy(update={"request_id": "same-day-conflict"})
        )
        assert conflict["status"] == "failed"
        assert "初始快照" in conflict["message"]


def test_external_reconciliation_itself_keeps_stock_paused_without_prior_query(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        external: list[TerminalFill] = []
        terminal.query = lambda pending: replace(
            query(pending),
            fills=tuple(terminal.fills + external),
            history_complete=True,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        fill = TerminalFill(
            "manual",
            "manual-contract",
            "000001",
            clock().date(),
            100,
            Decimal("1000"),
            Decimal("5"),
            clock().date(),
            side="buy",
        )
        external.append(fill)
        terminal.external["000001"] += 100
        request = ExternalReconciliationRequest(
            request_id="manual-direct",
            stock_code="000001",
            history_start=clock().date(),
            history_end=clock().date(),
            source="直接核对仍须保留暂停",
            external_fills=[
                ExternalFillAttribution(
                    **{name: getattr(fill, name) for name in fill.__dataclass_fields__},
                    ownership="account_external",
                )
            ],
        )
        assert runtime.orders.reconcile_external(request)["status"] == "passed"
        assert {row["scope"] for row in runtime.orders.view()["pauses"]} == {
            "stock:000001"
        }


def test_external_reconciliation_rejects_unproven_evidence_atomically(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        external: list[TerminalFill] = []
        complete = True
        terminal.query = lambda pending: replace(
            query(pending),
            fills=tuple(terminal.fills + external),
            history_complete=complete,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        fill = TerminalFill(
            "manual",
            "manual-contract",
            "000001",
            clock().date(),
            100,
            Decimal("1000"),
            Decimal("5"),
            clock().date(),
            side="buy",
        )
        external.append(fill)
        terminal.external["000001"] += 100
        request = ExternalReconciliationRequest(
            request_id="base",
            stock_code="000001",
            history_start=clock().date(),
            history_end=clock().date(),
            source="逐笔核对",
            external_fills=[
                ExternalFillAttribution(
                    **{name: getattr(fill, name) for name in fill.__dataclass_fields__},
                    ownership="account_external",
                )
            ],
        )
        complete = False
        failed = runtime.orders.reconcile_external(
            request.model_copy(update={"request_id": "incomplete"})
        )
        assert failed["status"] == "failed" and "完整历史" in failed["message"]
        complete = True
        for field, value in [
            ("side", "sell"),
            ("quantity", 101),
            ("amount_yuan", Decimal("1001")),
            ("fee_yuan", Decimal("6")),
            ("stock_code", "600001"),
            ("contract_no", "different"),
            ("trade_id", "different"),
        ]:
            claim = request.external_fills[0].model_copy(update={field: value})
            result = runtime.orders.reconcile_external(
                request.model_copy(
                    update={"request_id": f"bad-{field}", "external_fills": [claim]}
                )
            )
            assert result["status"] == "failed", field
        external[0] = replace(fill, side=None)
        assert (
            runtime.orders.reconcile_external(
                request.model_copy(update={"request_id": "side-missing"})
            )["status"]
            == "failed"
        )
        external[0] = fill
        external.append(fill)
        assert (
            runtime.orders.reconcile_external(
                request.model_copy(update={"request_id": "duplicate"})
            )["status"]
            == "failed"
        )
        external.pop()
        terminal.external["000001"] += 1
        assert (
            runtime.orders.reconcile_external(
                request.model_copy(update={"request_id": "residual"})
            )["status"]
            == "failed"
        )
        holding = next(
            row
            for row in runtime.selling.view()["account_positions"]
            if row["stock_code"] == "000001"
        )
        assert (
            holding["quantity"],
            holding["expected_quantity"],
            holding["external_quantity"],
        ) == (1400, 1400, 500)
        terminal.external["000001"] -= 1
        assert runtime.orders.reconcile_external(request)["status"] == "passed"
        assert (
            runtime.orders.reconcile_external(
                request.model_copy(update={"request_id": "dedup"})
            )["status"]
            == "passed"
        )
        holding = next(
            row
            for row in runtime.selling.view()["account_positions"]
            if row["stock_code"] == "000001"
        )
        assert holding["external_quantity"] == 600


def test_missing_initial_history_is_not_replaced_by_later_success(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        buy(runtime, terminal, "a")
        query = terminal.query
        fill = TerminalFill(
            "manual",
            "manual-contract",
            "000001",
            clock().date(),
            100,
            Decimal("1000"),
            Decimal("5"),
            clock().date(),
            side="buy",
        )
        terminal.query = lambda pending: replace(
            query(pending),
            fills=tuple(terminal.fills + [fill]),
            history_complete=True,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        terminal.external["000001"] += 100
        run(runtime, "a", "order_query", "later-complete")
        request = ExternalReconciliationRequest(
            request_id="no-initial-boundary",
            stock_code="000001",
            history_start=clock().date(),
            history_end=clock().date(),
            source="不能事后覆盖初始歧义",
            external_fills=[
                ExternalFillAttribution(
                    **{name: getattr(fill, name) for name in fill.__dataclass_fields__},
                    ownership="account_external",
                )
            ],
        )
        result = runtime.orders.reconcile_external(request)
        assert result["status"] == "failed" and "初始账户" in result["message"]
        assert runtime.orders.view()["external_reconciliation"]["available"] is False


def test_old_backup_catchup_preserves_already_reconciled_external_identity(
    tmp_path: Path,
) -> None:
    from test_pools import TradingCalendar
    from test_selling import Account, Quotes
    from trading.deployment import backup_data, open_runtime, restore_data
    from trading.orders import RecoveryCatchupRequest

    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        fill = TerminalFill(
            "before",
            "manual-before",
            "000001",
            clock().date(),
            100,
            Decimal("1000"),
            Decimal("5"),
            clock().date(),
            side="buy",
        )
        external = [fill]
        terminal.query = lambda pending: replace(
            query(pending),
            fills=tuple(terminal.fills + external),
            history_complete=True,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        settings = runtime.settings
    backup = backup_data(settings)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=clock,
        account_source=Account(clock),
        quote_source=Quotes(clock),
        terminal=terminal,
    ) as runtime:
        new = replace(fill, trade_id="after", contract_no="manual-after")
        external.append(new)
        terminal.external["000001"] += 100
        request = ExternalReconciliationRequest(
            request_id="before-restore",
            stock_code="000001",
            history_start=clock().date(),
            history_end=clock().date(),
            source="恢复前外部核对",
            external_fills=[
                ExternalFillAttribution(
                    **{name: getattr(new, name) for name in new.__dataclass_fields__},
                    ownership="account_external",
                )
            ],
        )
        assert runtime.orders.reconcile_external(request)["status"] == "passed"
    restore_data(settings, backup)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=clock,
        account_source=Account(clock),
        quote_source=Quotes(clock),
        terminal=terminal,
    ) as runtime:
        runtime.tasks.wait()
        recovery = runtime.orders.view()["recoveries"][0]
        request = RecoveryCatchupRequest(
            request_id="restore-external",
            recovery_id=recovery["recovery_id"],
            confirmed_differences=[row["identity"] for row in recovery["differences"]],
            source="沿用可靠副本已核实身份",
        )
        result = runtime.orders.catch_up(request)
        assert result["status"] == "passed", result["message"]
        holding = next(
            row
            for row in runtime.selling.view()["account_positions"]
            if row["stock_code"] == "000001"
        )
        assert (holding["expected_quantity"], holding["external_quantity"]) == (
            1500,
            600,
        )
        assert runtime.selling.view()["positions"][0]["quantity"] == 900


def test_failed_external_evidence_cannot_be_resumed_just_because_total_matches(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        terminal.query = lambda pending: replace(
            query(pending),
            history_complete=True,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        request = ExternalReconciliationRequest(
            request_id="unproven-manual",
            stock_code="000001",
            history_start=clock().date(),
            history_end=clock().date(),
            source="缺少终端成交",
            external_fills=[
                ExternalFillAttribution(
                    stock_code="000001",
                    original_order_date=clock().date(),
                    trading_date=clock().date(),
                    contract_no="manual",
                    trade_id="unproven",
                    side="buy",
                    quantity=100,
                    amount_yuan=Decimal("1000"),
                    fee_yuan=Decimal("5"),
                    ownership="account_external",
                )
            ],
        )
        assert runtime.orders.reconcile_external(request)["status"] == "failed"
        result = runtime.orders.resume(
            ResumeRequest(request_id="cannot-resume-unproven", scope="stock:000001")
        )
        assert result["status"] == "failed"
        assert runtime.orders.view()["pauses"]


def test_new_stock_after_baseline_requires_external_evidence_instead_of_adoption(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        external: list[TerminalFill] = []
        terminal.query = lambda pending: replace(
            query(pending),
            fills=tuple(terminal.fills + external),
            history_complete=True,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        terminal.external["600002"] = 100
        fill = TerminalFill(
            "new-stock",
            "manual-new",
            "600002",
            clock().date(),
            100,
            Decimal("1000"),
            Decimal("5"),
            clock().date(),
            side="buy",
        )
        external.append(fill)
        run(runtime, "a", "order_query", "new-external-stock")
        holding = next(
            row
            for row in runtime.selling.view()["account_positions"]
            if row["stock_code"] == "600002"
        )
        assert (holding["expected_quantity"], holding["external_quantity"]) == (0, 0)
        request = ExternalReconciliationRequest(
            request_id="new-stock-reconcile",
            stock_code="600002",
            history_start=clock().date(),
            history_end=clock().date(),
            source="新证券仍须逐笔核对",
            external_fills=[
                ExternalFillAttribution(
                    **{name: getattr(fill, name) for name in fill.__dataclass_fields__},
                    ownership="account_external",
                )
            ],
        )
        assert runtime.orders.reconcile_external(request)["status"] == "passed"
        holding = next(
            row
            for row in runtime.selling.view()["account_positions"]
            if row["stock_code"] == "600002"
        )
        assert (
            holding["quantity"],
            holding["expected_quantity"],
            holding["external_quantity"],
        ) == (100, 100, 100)


def test_observed_external_round_trip_requires_reconciliation_before_resume(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        external: list[TerminalFill] = []
        terminal.query = lambda pending: replace(
            query(pending),
            fills=tuple(terminal.fills + external),
            history_complete=True,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        sold = TerminalFill(
            "external-sell",
            "manual-sell",
            "000001",
            clock().date(),
            100,
            Decimal("1000"),
            Decimal("5"),
            clock().date(),
            side="sell",
        )
        external.append(sold)
        terminal.external["000001"] -= 100
        run(runtime, "a", "order_query", "observe-external-sale")
        assert {row["scope"] for row in runtime.orders.view()["pauses"]} == {
            "stock:000001"
        }
        bought = replace(
            sold, trade_id="external-buy", contract_no="manual-buy", side="buy"
        )
        external.append(bought)
        terminal.external["000001"] += 100
        result = runtime.orders.resume(
            ResumeRequest(
                request_id="resume-before-round-trip-check", scope="stock:000001"
            )
        )
        assert result["status"] == "failed", result["message"]
        assert "外部逐笔证据" in result["message"]
        request = ExternalReconciliationRequest(
            request_id="round-trip-check",
            stock_code="000001",
            history_start=clock().date(),
            history_end=clock().date(),
            source="完整逐笔核对外部卖出与买回",
            external_fills=[
                ExternalFillAttribution(
                    **{name: getattr(fill, name) for name in fill.__dataclass_fields__},
                    ownership="account_external",
                )
                for fill in external
            ],
        )
        assert runtime.orders.reconcile_external(request)["status"] == "passed"
        assert {row["scope"] for row in runtime.orders.view()["pauses"]} == {
            "stock:000001"
        }
        assert runtime.selling.view()["positions"][0]["quantity"] == 900
        assert (
            runtime.orders.resume(
                ResumeRequest(
                    request_id="resume-after-round-trip-check", scope="stock:000001"
                )
            )["status"]
            == "passed"
        )


def test_resume_observation_keeps_difference_after_failed_transaction(
    tmp_path: Path,
) -> None:
    with selling_runtime(tmp_path) as (runtime, _, terminal, _):
        buy(runtime, terminal, "a")
        terminal.external["000001"] -= 100
        assert (
            runtime.orders.resume(
                ResumeRequest(request_id="observe-on-resume", scope="stock:000001")
            )["status"]
            == "failed"
        )
        terminal.external["000001"] += 100
        result = runtime.orders.resume(
            ResumeRequest(
                request_id="resume-after-failed-observation", scope="stock:000001"
            )
        )
        assert result["status"] == "failed", result["message"]
        assert "外部逐笔证据" in result["message"]


@pytest.mark.parametrize("boundary_present", [False, True])
def test_legacy_external_difference_pause_requires_evidence_after_totals_match(
    tmp_path: Path, boundary_present: bool
) -> None:
    from test_pools import TradingCalendar
    from test_selling import Account, Quotes
    from trading.deployment import open_runtime

    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        terminal.query = lambda pending: replace(
            query(pending),
            history_complete=True,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        terminal.external["000001"] -= 100
        run(runtime, "a", "order_query", "legacy-observed-difference")
        settings = runtime.settings
    # 模拟修复前已保存差异暂停但未保存待核对标记的库。
    with sqlite3.connect(settings.data_dir / "trading.sqlite3") as connection:
        if boundary_present:
            connection.execute(
                "UPDATE account_evidence_boundary SET unresolved_stocks = '[]'"
            )
        else:
            connection.execute("DELETE FROM account_evidence_boundary")
    terminal.external["000001"] += 100
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=clock,
        account_source=Account(clock),
        quote_source=Quotes(clock),
        terminal=terminal,
    ) as runtime:
        result = runtime.orders.resume(
            ResumeRequest(request_id="legacy-cannot-resume", scope="stock:000001")
        )
        assert result["status"] == "failed", result["message"]
        assert "外部逐笔证据" in result["message"]
        if not boundary_present:
            request = ExternalReconciliationRequest(
                request_id="legacy-no-boundary",
                stock_code="000001",
                history_start=clock().date(),
                history_end=clock().date(),
                source="当前总量不能证明原始边界",
                external_fills=[
                    ExternalFillAttribution(
                        stock_code="000001",
                        original_order_date=clock().date(),
                        trading_date=clock().date(),
                        contract_no="legacy-manual",
                        trade_id="legacy-manual",
                        side="sell",
                        quantity=100,
                        amount_yuan=Decimal("1000"),
                        fee_yuan=Decimal("5"),
                        ownership="account_external",
                    )
                ],
            )
            assert runtime.orders.reconcile_external(request)["status"] == "failed"
            assert (
                runtime.orders.view()["external_reconciliation"]["available"] is False
            )
            assert (
                runtime.orders.resume(
                    ResumeRequest(
                        request_id="legacy-still-blocked", scope="stock:000001"
                    )
                )["status"]
                == "failed"
            )


def test_backup_catchup_clears_only_fully_proven_external_stock(
    tmp_path: Path,
) -> None:
    from test_pools import TradingCalendar
    from test_selling import Account, Quotes
    from trading.deployment import backup_data, open_runtime, restore_data
    from trading.orders import RecoveryCatchupRequest

    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        external: list[TerminalFill] = []
        terminal.query = lambda pending: replace(
            query(pending),
            fills=tuple(terminal.fills + external),
            history_complete=True,
            history_start=clock().date(),
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        settings = runtime.settings
    backup = backup_data(settings)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=clock,
        account_source=Account(clock),
        quote_source=Quotes(clock),
        terminal=terminal,
    ) as runtime:
        for code in ("000001", "600001"):
            terminal.external[code] -= 100
        run(runtime, "a", "order_query", "observe-before-backup-restore")
        for code in ("000001", "600001"):
            terminal.external[code] += 100
        sold = TerminalFill(
            "external-sell",
            "manual-sell",
            "000001",
            clock().date(),
            100,
            Decimal("1000"),
            Decimal("5"),
            clock().date(),
            side="sell",
        )
        external.extend(
            [
                sold,
                replace(
                    sold, trade_id="external-buy", contract_no="manual-buy", side="buy"
                ),
            ]
        )
    restore_data(settings, backup)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=clock,
        account_source=Account(clock),
        quote_source=Quotes(clock),
        terminal=terminal,
    ) as runtime:
        runtime.tasks.wait()
        recovery = runtime.orders.view()["recoveries"][0]
        result = runtime.orders.catch_up(
            RecoveryCatchupRequest(
                request_id="catch-up-proven-stock",
                recovery_id=recovery["recovery_id"],
                confirmed_differences=[
                    row["identity"] for row in recovery["differences"]
                ],
                source="只核实000001的完整外部往返成交",
                external_fills=[
                    ExternalFillAttribution(
                        **{
                            name: getattr(fill, name)
                            for name in fill.__dataclass_fields__
                        },
                        ownership="account_external",
                    )
                    for fill in external
                ],
            )
        )
        assert result["status"] == "passed", result["message"]
        assert {row["scope"] for row in runtime.orders.view()["pauses"]} == {
            "account",
            "stock:000001",
            "stock:600001",
        }
        checked = runtime.orders.resume(
            ResumeRequest(
                request_id="proven-stock-account-still-paused", scope="stock:000001"
            )
        )
        assert checked["status"] == "failed" and "全账户暂停" in checked["message"]
        for scope in ("stock:600001", "account"):
            pending = runtime.orders.resume(
                ResumeRequest(request_id=f"pending-{scope}", scope=scope)
            )
            assert (
                pending["status"] == "failed" and "外部逐笔证据" in pending["message"]
            )


def test_backup_catchup_cannot_hide_earlier_external_oversell_by_reordering(
    tmp_path: Path,
) -> None:
    from datetime import timedelta

    from test_pools import TradingCalendar
    from test_selling import Account, Quotes
    from trading.deployment import backup_data, open_runtime, restore_data
    from trading.orders import RecoveryCatchupRequest

    with selling_runtime(tmp_path) as (runtime, clock, terminal, _):
        query = terminal.query
        start = clock().date()
        external: list[TerminalFill] = []
        terminal.query = lambda pending: replace(
            query(pending),
            fills=tuple(terminal.fills + external),
            history_complete=True,
            history_start=start,
            history_end=clock().date(),
        )
        buy(runtime, terminal, "a")
        sold = TerminalFill(
            "earlier-sale",
            "manual-sell",
            "000001",
            start,
            600,
            Decimal("6000"),
            Decimal("5"),
            start,
            side="sell",
        )
        external.append(sold)
        terminal.external["000001"] -= 600
        run(runtime, "a", "order_query", "observe-earlier-oversell")
        assert {row["scope"] for row in runtime.orders.view()["pauses"]} == {
            "stock:000001"
        }
        settings = runtime.settings
    backup = backup_data(settings)
    clock.now += timedelta(days=3)
    external.append(
        replace(
            sold,
            trade_id="later-buy",
            contract_no="manual-buy",
            side="buy",
            trading_date=clock().date(),
            original_order_date=clock().date(),
        )
    )
    terminal.external["000001"] += 600
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=clock,
        account_source=Account(clock),
        quote_source=Quotes(clock),
        terminal=terminal,
    ) as runtime:
        run(runtime, "a", "order_query", "observe-restored-total")
    restore_data(settings, backup)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=clock,
        account_source=Account(clock),
        quote_source=Quotes(clock),
        terminal=terminal,
    ) as runtime:
        runtime.tasks.wait()
        before = runtime.selling.view()
        order_view = runtime.orders.view()
        recovery = order_view["recoveries"][0]
        request = RecoveryCatchupRequest(
            request_id="reverse-dated-evidence",
            recovery_id=recovery["recovery_id"],
            confirmed_differences=[row["identity"] for row in recovery["differences"]],
            source="请求顺序不能改变真实成交先后或借用系统份额",
            external_fills=[
                ExternalFillAttribution(
                    **{name: getattr(fill, name) for name in fill.__dataclass_fields__},
                    ownership="account_external",
                )
                for fill in reversed(external)
            ],
        )
        result = runtime.orders.catch_up(request)
        assert result["status"] == "failed", result["message"]
        assert "外部卖出超过此前已核实外部份额" in result["message"]
        assert runtime.selling.view() == before
        after = runtime.orders.view()
        assert after["external_reconciliation"] == order_view["external_reconciliation"]
        assert after["pauses"] == order_view["pauses"]
        assert after["recoveries"][0]["status"] == "pending"
        assert before["positions"][0]["quantity"] == 900
        holding = next(
            row for row in before["account_positions"] if row["stock_code"] == "000001"
        )
        assert (holding["expected_quantity"], holding["external_quantity"]) == (
            1400,
            500,
        )
        for scope in ("account", "stock:000001"):
            assert (
                runtime.orders.resume(
                    ResumeRequest(
                        request_id=f"oversell-still-blocked-{scope}",
                        scope=scope,
                    )
                )["status"]
                == "failed"
            )
