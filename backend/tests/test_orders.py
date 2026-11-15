from collections.abc import Generator
from contextlib import contextmanager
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
from trading.market_data import SourceError
from trading.terminal import (
    AccountPosition,
    PendingOrder,
    TerminalCapabilities,
    TerminalFill,
    TerminalOrder,
    TerminalSnapshot,
)


class SimulatedTerminal:
    def __init__(self) -> None:
        self.history_complete = False
        self.sent: list[PendingOrder] = []
        self.orders: list[TerminalOrder] = []
        self.fills: list[TerminalFill] = []
        self.fail_submit = False
        self.fail_query = False
        self.cancelled: list[str] = []

    def capabilities(self) -> TerminalCapabilities:
        return TerminalCapabilities(True, "显式测试终端")

    def submit(self, pending: PendingOrder) -> str:
        self.sent.append(pending)
        if self.fail_submit:
            raise TimeoutError("测试发送后超时")
        self.orders.append(
            TerminalOrder(
                pending.order_id,
                pending.stock_code,
                pending.trading_date,
                "0000123",
                pending.quantity,
                pending.price_yuan,
                "accepted",
                0,
                Decimal("0"),
            )
        )
        return "发送成功；这不是成交证据"

    def query(self, pending: tuple[PendingOrder, ...]) -> TerminalSnapshot:
        if self.fail_query:
            raise TimeoutError("测试查询失败")
        return TerminalSnapshot(
            NOW,
            True,
            tuple(self.orders),
            tuple(self.fills),
            SimulatedAccount().snapshot(),
            tuple(
                AccountPosition(
                    code,
                    sum(
                        fill.quantity for fill in self.fills if fill.stock_code == code
                    ),
                    0,
                )
                for code in {fill.stock_code for fill in self.fills}
            ),
            "测试完整查询",
            history_start=NOW.date(),
            history_end=NOW.date(),
            history_complete=getattr(self, "history_complete", False),
        )

    def cancel(self, pending: PendingOrder) -> str:
        assert pending.contract_no is not None
        self.cancelled.append(pending.contract_no)
        return "撤单已发送"

    def close(self) -> None:
        pass


@contextmanager
def trading_runtime(tmp_path: Path, terminal: SimulatedTerminal) -> Generator[Runtime]:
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
        quote_source=SimulatedQuotes(),
        monotonic=lambda: 100.0,
        terminal=terminal,
    ) as runtime:
        runtime.pools.save("a", configuration(buying=budget()))
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        yield runtime


def test_buy_check_submits_once_and_acceptance_is_not_a_fill(tmp_path: Path) -> None:
    terminal = SimulatedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        first = run(runtime, "a", "buy_check", "buy")
        again = run(runtime, "a", "buy_check", "buy")
        assert first.operation_id == again.operation_id
        view = runtime.orders.view()
        order = view["orders"][0]
        assert order["status"] == "accepted" and order["contract_no"] == "0000123"
        assert order["filled_quantity"] == 0 and order["filled_amount_yuan"] == "0.00"
        assert order["possible_send_at"] is not None and len(terminal.sent) == 1
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "0.00"


def test_submit_receipt_retains_contract_when_independent_query_fails(
    tmp_path: Path,
) -> None:
    from trading.terminal import TerminalReceipt

    class ReceiptTerminal(SimulatedTerminal):
        def query(self, pending: tuple[PendingOrder, ...]) -> TerminalSnapshot:
            if self.sent:
                raise SourceError("terminal_query_failed", "独立查询中断。")
            return super().query(pending)

    terminal = ReceiptTerminal()
    from unittest.mock import patch

    with trading_runtime(tmp_path, terminal) as runtime:

        def submit(pending: PendingOrder) -> TerminalReceipt:
            terminal.sent.append(pending)
            return TerminalReceipt("0000123", "回显合同号，等待查询。")

        with patch.object(terminal, "submit", side_effect=submit):
            run(runtime, "a", "buy_check", "buy")
        run(runtime, "a", "buy_check", "buy")
        order = runtime.orders.view()["orders"][0]
        assert order["status"] == "unknown"
        assert order["contract_no"] == "0000123"
        assert order["reservation"]["principal_yuan"] == "9000.00"
        assert len(terminal.sent) == 1
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "0.00"


def test_possible_send_timeout_persists_unknown_and_blocks_all_pools(
    tmp_path: Path,
) -> None:
    terminal = SimulatedTerminal()
    terminal.fail_submit = True
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy")
        order = runtime.orders.view()["orders"][0]
        assert (
            order["status"] == "unknown"
            and order["reservation"]["principal_yuan"] == "9000.00"
        )
        assert {row["scope"] for row in runtime.orders.view()["pauses"]} == {
            "stock:000001"
        }
        runtime.pools.save("b", configuration(buying=budget()))
        run(runtime, "b", "pull_candidates", "pull-b")
        run(runtime, "b", "screen_candidates", "screen-b")
        run(runtime, "b", "buy_check", "buy-b")
        assert "结果未知" in runtime.pools.get("b")["buy_plan"]["items"][0]["reason"]
        assert len(terminal.sent) == 1
        run(runtime, order["order_id"], "order_query", "query")
        assert runtime.orders.view()["orders"][0]["status"] == "unknown"


def test_partial_fills_are_deduplicated_keep_slot_and_cancel_waits_for_evidence(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    terminal = SimulatedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy")
        order_id = runtime.orders.view()["orders"][0]["order_id"]
        terminal.fills = [
            TerminalFill(
                "f1",
                "0000123",
                "000001",
                NOW.date(),
                200,
                Decimal("1980"),
                Decimal("2"),
                original_order_date=NOW.date(),
            )
        ]
        terminal.orders[0] = replace(
            terminal.orders[0],
            status="partially_filled",
            filled_quantity=200,
            filled_amount_yuan=Decimal("1980"),
        )
        run(runtime, order_id, "order_query", "query-1")
        run(runtime, order_id, "order_query", "query-2")
        view = runtime.orders.view()
        assert view["orders"][0]["filled_quantity"] == 200
        assert view["orders"][0]["filled_amount_yuan"] == "1980.00"
        detail = runtime.pools.get("a")
        assert detail["budget"]["position_principal_yuan"] == "1980.00"
        assert detail["budget"]["reserved_principal_yuan"] == "7000.00"
        assert detail["budget"]["occupied_slots"] == 1
        assert view["fills"][0]["trading_date"] == "2026-11-13"
        run(runtime, order_id, "order_cancel", "cancel")
        assert runtime.orders.view()["orders"][0]["cancel_status"] == "pending"
        assert runtime.pools.get("a")["budget"]["reserved_principal_yuan"] == "7000.00"
        terminal.fills.append(
            TerminalFill(
                "f2",
                "0000123",
                "000001",
                NOW.date(),
                100,
                Decimal("990"),
                Decimal("1"),
                original_order_date=NOW.date(),
            )
        )
        terminal.orders[0] = replace(
            terminal.orders[0],
            status="cancelled",
            filled_quantity=300,
            filled_amount_yuan=Decimal("2970"),
        )
        run(runtime, order_id, "order_query", "query-final")
        final = runtime.orders.view()["orders"][0]
        assert final["filled_quantity"] == 300 and final["cancel_status"] == "confirmed"
        assert final["reservation"]["principal_yuan"] == "0.00"
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "2970.00"
        assert terminal.cancelled == ["0000123"]


def test_submit_preflight_uses_latest_cash_and_query_failure_pauses_account(
    tmp_path: Path,
) -> None:
    terminal = SimulatedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:

        class LowCash(SimulatedAccount):
            def snapshot(self):
                from trading.buying import AccountSnapshot

                return AccountSnapshot(Decimal("100"), NOW, True, "最新资金不足")

        original = terminal.capabilities
        checks = 0

        def latest_capability():
            nonlocal checks
            checks += 1
            if checks == 1:
                runtime.buying.account = LowCash()
            return original()

        terminal.capabilities = latest_capability
        run(runtime, "a", "buy_check", "buy")
        assert terminal.sent == []
        order = runtime.orders.view()["orders"][0]
        assert order["status"] == "blocked" and "现金" in order["message"]
        terminal.fail_query = True
        run(runtime, order["order_id"], "order_query", "query")
        assert "account" in {row["scope"] for row in runtime.orders.view()["pauses"]}
        assert runtime.pools.get("a")["account"]["available_cash_yuan"] == "100.00"


def test_rejected_batch_waits_for_explicit_manual_retry_and_unknown_cannot_retry(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    terminal = SimulatedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy")
        original = runtime.orders.view()["orders"][0]
        terminal.orders[0] = replace(terminal.orders[0], status="rejected")
        run(runtime, original["order_id"], "order_query", "query-rejected")
        run(runtime, "a", "buy_check", "scheduled-again")
        assert len(terminal.sent) == 1
        assert "人工重试" in runtime.pools.get("a")["buy_plan"]["items"][0]["reason"]
        retry = run(runtime, original["order_id"], "order_retry", "retry")
        assert retry.status == "completed" and len(terminal.sent) == 2
        assert len(runtime.orders.view()["orders"]) == 2
        again = run(runtime, original["order_id"], "order_retry", "retry")
        assert again.operation_id == retry.operation_id and len(terminal.sent) == 2
        latest = next(
            row
            for row in runtime.orders.view()["orders"]
            if row["order_id"] != original["order_id"]
        )
        forbidden = run(runtime, latest["order_id"], "order_retry", "retry-active")
        assert forbidden.status == "blocked" and len(terminal.sent) == 2


def test_incomplete_fill_evidence_rolls_back_before_unknown_and_global_pause(
    tmp_path: Path,
) -> None:
    class ConflictingTerminal(SimulatedTerminal):
        def submit(self, pending: PendingOrder) -> str:
            result = super().submit(pending)
            self.fills = [
                TerminalFill(
                    "ok",
                    "0000123",
                    "000001",
                    NOW.date(),
                    100,
                    Decimal("1000"),
                    Decimal("1"),
                    original_order_date=NOW.date(),
                ),
                TerminalFill(
                    "bad",
                    "0000123",
                    "000001",
                    NOW.date(),
                    900,
                    Decimal("9000"),
                    Decimal("1"),
                    original_order_date=NOW.date(),
                ),
            ]
            return result

    terminal = ConflictingTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy")
        view = runtime.orders.view()
        assert view["orders"][0]["status"] == "unknown"
        assert view["fills"] == []
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "0.00"
        assert {row["scope"] for row in view["pauses"]} == {"account", "stock:000001"}


def test_terminal_snapshot_requires_fresh_complete_account_and_correlated_contract(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    class InvalidQuery(SimulatedTerminal):
        def query(self, pending: tuple[PendingOrder, ...]) -> TerminalSnapshot:
            snapshot = super().query(pending)
            return replace(snapshot, account=replace(snapshot.account, complete=False))

    with trading_runtime(tmp_path, InvalidQuery()) as runtime:
        run(runtime, "a", "buy_check", "buy")
        view = runtime.orders.view()
        assert view["orders"][0]["status"] == "unknown"
        assert "account" in {row["scope"] for row in view["pauses"]}
        assert view["orders"][0]["reservation"]["principal_yuan"] == "9000.00"


def test_cancelled_order_cannot_release_reservation_with_missing_cumulative_fill(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    terminal = SimulatedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy")
        order_id = runtime.orders.view()["orders"][0]["order_id"]
        terminal.orders[0] = replace(
            terminal.orders[0],
            status="cancelled",
            filled_quantity=100,
            filled_amount_yuan=Decimal("1000"),
        )
        run(runtime, order_id, "order_query", "query")
        order = runtime.orders.view()["orders"][0]
        assert order["reservation"]["principal_yuan"] == "9000.00"
        assert order["status"] != "cancelled"


def test_restart_preserves_possible_send_unknown_without_resubmitting(
    tmp_path: Path,
) -> None:
    terminal = SimulatedTerminal()
    terminal.fail_submit = True
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy")
        order_id = runtime.orders.view()["orders"][0]["order_id"]
        settings = runtime.settings
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        monotonic=lambda: 100.0,
        terminal=terminal,
    ) as runtime:
        order = runtime.orders.view()["orders"][0]
        assert order["order_id"] == order_id and order["status"] == "unknown"
        assert order["reservation"]["principal_yuan"] == "9000.00"
        assert len(terminal.sent) == 1
        assert runtime.overview()["trading_pauses"] == [
            {
                "scope": "stock:000001",
                "message": "委托可能已发送；保留预占并等待查询，不会重发。",
            }
        ]


def test_retry_uses_current_pool_configuration_and_keeps_request_target(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    terminal = SimulatedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy")
        original = runtime.orders.view()["orders"][0]
        terminal.orders[0] = replace(terminal.orders[0], status="rejected")
        run(runtime, original["order_id"], "order_query", "query-rejected")
        saved = runtime.pools.save(
            "a", configuration(buying=budget(budget_yuan="5000"))
        )
        run(runtime, "a", "screen_candidates", "screen-current")
        retry = run(runtime, original["order_id"], "order_retry", "retry-current")
        assert retry.status == "completed" and retry.target_id == original["order_id"]
        assert retry.configuration_version == saved["version"]
        assert terminal.sent[-1].quantity == 400
        duplicate = run(runtime, original["order_id"], "order_retry", "retry-current")
        assert duplicate.operation_id == retry.operation_id


def test_interruption_after_possible_send_recovers_as_unknown_without_replay(
    tmp_path: Path,
) -> None:
    class InterruptedTerminal(SimulatedTerminal):
        def submit(self, pending: PendingOrder) -> str:
            self.sent.append(pending)
            raise SystemExit("模拟核心在可能发送后中断")

    terminal = InterruptedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "interrupted-buy")
        settings = runtime.settings
        assert runtime.orders.view()["orders"][0]["status"] == "submitting"
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        monotonic=lambda: 100.0,
        terminal=terminal,
    ) as runtime:
        order = runtime.orders.view()["orders"][0]
        assert order["status"] == "unknown"
        assert runtime.orders.view()["pauses"][0]["scope"] == "stock:000001"
        assert (
            order["reservation"]["principal_yuan"] == "9000.00"
            and len(terminal.sent) == 1
        )


def test_manual_order_reconciliation_is_audited_idempotent_and_resume_is_separate(
    tmp_path: Path,
) -> None:
    from trading.orders import ManualReconciliationRequest, ResumeRequest

    terminal = SimulatedTerminal()
    terminal.fail_submit = True
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy")
        original = runtime.orders.view()["orders"][0]
        evidence = ManualReconciliationRequest(
            request_id="manual-1",
            order_id=original["order_id"],
            contract_no="0000123",
            trading_date=NOW.date(),
            final_status="cancelled",
            filled_quantity=0,
            filled_amount_yuan="0",
            filled_fee_yuan="0",
            pool_id="a",
            pool_quantity=0,
            source="券商历史委托人工核实",
        )
        result = runtime.orders.reconcile(evidence)
        assert result["status"] == "passed"
        assert runtime.orders.reconcile(evidence) == result
        view = runtime.orders.view()
        assert view["orders"][0]["status"] == "cancelled"
        assert view["orders"][0]["reservation"]["quantity"] == 0
        assert view["pauses"] and len(view["reconciliations"]) == 1
        assert runtime.overview()["automation"] == {"buy": False, "sell": False}
        resumed = runtime.orders.resume(
            ResumeRequest(request_id="resume-1", scope="stock:000001")
        )
        assert resumed["status"] == "passed"
        assert runtime.orders.view()["pauses"] == []
        assert runtime.overview()["automation"] == {"buy": False, "sell": False}
        bad = evidence.model_copy(
            update={"request_id": "conflict", "filled_quantity": 100}
        )
        assert runtime.orders.reconcile(bad)["status"] == "failed"
        assert len(runtime.orders.view()["reconciliations"]) == 3


def test_restart_releases_never_sent_actions_but_keeps_accepted_tracking(
    tmp_path: Path,
) -> None:
    class PendingTerminal(SimulatedTerminal):
        ready = False

        def capabilities(self):
            return TerminalCapabilities(self.ready, "测试尚未开放")

    terminal = PendingTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "not-sent")
        assert runtime.orders.view()["orders"][0]["status"] == "pending_submit"
        settings = runtime.settings
    terminal.ready = True
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        terminal=terminal,
    ) as runtime:
        runtime.tasks.wait()
        order = runtime.orders.view()["orders"][0]
        assert order["status"] == "blocked" and order["reservation"]["quantity"] == 0
        assert terminal.sent == []


def test_manual_fill_uses_real_identity_and_conflicts_rollback_all_accounting(
    tmp_path: Path,
) -> None:

    from trading.orders import FillEvidence, ManualReconciliationRequest

    terminal = SimulatedTerminal()
    terminal.fail_submit = True
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy")
        order = runtime.orders.view()["orders"][0]
        terminal.fills = [
            TerminalFill(
                "real-1",
                "0000123",
                "000001",
                NOW.date(),
                200,
                Decimal("1980"),
                Decimal("2"),
                original_order_date=NOW.date(),
            )
        ]
        evidence = ManualReconciliationRequest(
            request_id="new-fill",
            order_id=order["order_id"],
            contract_no="0000123",
            trading_date=NOW.date(),
            final_status="cancelled",
            filled_quantity=200,
            filled_amount_yuan="1980",
            filled_fee_yuan="2",
            pool_id="a",
            pool_quantity=200,
            source="券商真实成交编号核对",
            fills=[
                FillEvidence(
                    trade_id="real-1",
                    trading_date=NOW.date(),
                    quantity=200,
                    amount_yuan="1980",
                    fee_yuan="2",
                )
            ],
        )
        assert runtime.orders.reconcile(evidence)["status"] == "passed"
        assert len(runtime.orders.view()["fills"]) == 1
        assert runtime.pools.get("a")["budget"]["position_principal_yuan"] == "1980.00"
        conflict = evidence.model_copy(
            update={"request_id": "conflicting-fee", "filled_fee_yuan": Decimal("3")}
        )
        assert runtime.orders.reconcile(conflict)["status"] == "failed"
        assert runtime.orders.view()["orders"][0]["filled_fee_yuan"] == "2.00"


def test_shutdown_during_first_send_prevents_next_concrete_order(
    tmp_path: Path,
) -> None:
    from threading import Event

    entered, release = Event(), Event()

    class BlockingTerminal(SimulatedTerminal):
        def submit(self, pending: PendingOrder) -> str:
            result = super().submit(pending)
            entered.set()
            release.wait(3)
            return result

    terminal = BlockingTerminal()
    settings = Settings(data_dir=tmp_path / "data", source_token="fixture")
    initialize_database(settings)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        monotonic=lambda: 100.0,
        terminal=terminal,
        pool_source=SimulatedPools(
            settings.source_token,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    json=response(
                        stocks=[
                            {"stock_code": "000001", "stock_name": "甲"},
                            {"stock_code": "600001", "stock_name": "乙"},
                        ]
                    ),
                )
            ),
        ),
    ) as runtime:
        runtime.pools.save("a", configuration(buying=budget()))
        run(runtime, "a", "pull_candidates", "pull")
        run(runtime, "a", "screen_candidates", "screen")
        from trading.services import OperationRequest

        runtime.tasks.submit(
            OperationRequest(request_id="buy", action="buy_check", target_id="a"),
            "manual",
        )
        assert entered.wait(2)
        assert runtime.close(timeout=0.01) is False
        release.set()
        runtime.tasks.wait()
        assert len(terminal.sent) == 1
