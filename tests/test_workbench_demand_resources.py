"""
通过工作台 HTTP 验证固定计划使用本地推算资源及按需核对。
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event

import httpx2
import pytest

from app.terminal_api.context import CommandContext
from app.terminal_api.models import ExternalOrderReference, SendEvidence, SendStatus
from app.terminal_api.plugin import (
    AccountEvidence,
    ActivityEvidence,
    Clock,
    ConfigValue,
    OrderRequest,
    ReconciliationEvidence,
    ResourceScope,
)
from tests.terminal_fake import OfflinePlugin, fill_fact, order_fact, position_fact
from tests.test_workbench_data import payload
from tests.test_workbench_journeys import Scene, source, trade


class DemandScene(Scene):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.auction_codes = ["000001"]

    def source(self, request: httpx2.Request) -> httpx2.Response:
        strategy = request.url.params["strategy"]
        result = payload(["000001" if strategy == "auction_long" else "000002"])
        result["data"]["strategy"]["key"] = strategy
        return httpx2.Response(200, json=result)

    def competing_plans(self, unit_id: str) -> tuple[dict, dict]:
        for key in ("auction_long", "morning_star"):
            self.run(*self.graph({"s": source(key), "b": trade(unit_id)}, [("s", "b")]))
        first, second = self.call("GET", "plans?status=pending")["items"]
        return first, second


def test_old_same_day_basis_supports_consecutive_fixed_plans_without_account_reads(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    reads: list[str] = []

    class RecordingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def account(self, context: CommandContext) -> AccountEvidence:
            reads.append("账户资产")
            return super().account(context)

        def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
            reads.append("账户活动")
            return super().activity(start_date, end_date, context)

    scene.plugin = RecordingPlugin
    with scene.open() as s:
        unit = s.setup_unit("连续固定计划", 6000)
        graph = s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")])
        reads.clear()
        scene.clock.at += timedelta(seconds=16)
        run = s.run(*graph)
        plans = s.call("GET", f"plans?run_id={run}")["items"]
        assert len(plans) == 2
        for plan in plans:
            order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
            assert order["plan_id"] == plan["plan_id"]
        assert len(scene.window.commands) == 2
        assert reads == []


def test_concurrent_fixed_plans_cannot_double_spend_and_only_check_needed_cash(tmp_path: Path) -> None:
    scene = DemandScene(tmp_path / "live")
    scopes: list[ResourceScope] = []

    class RecordingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def resources(
            self, start_date: date, end_date: date, scope: ResourceScope, context: CommandContext
        ) -> ReconciliationEvidence:
            scopes.append(scope)
            return super().resources(start_date, end_date, scope, context)

    scene.plugin = RecordingPlugin
    with scene.open() as s, ThreadPoolExecutor(2) as pool:
        unit = s.setup_unit("不能重复支出", 3000)
        plans = scene.competing_plans(unit)
        for plan in plans:
            assert (plan["limit_price"], plan["shares"]) == ("10", 200)
        paths = [f"plans/{plan['plan_id']}" for plan in plans]

        def confirm(path: str) -> tuple[str, int]:
            return path, s.http.post(path + "/confirm", headers={"Idempotency-Key": path}).status_code

        replies = dict(pool.map(confirm, paths))
        assert sorted(replies.values()) == [200, 409]
        (rejected,) = (path for path in paths if replies[path] == 409)
        assert s.call("GET", rejected)["status"] == "invalid"
        assert s.http.post(rejected + "/confirm", headers={"Idempotency-Key": "retry-rejected"}).status_code == 409
        assert scopes == ["cash"]
        assert len(scene.window.commands) == 1


def test_workflow_pause_before_native_send_revokes_permission(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    preparing, resume = Event(), Event()

    class PausedSendPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
            preparing.set()
            assert resume.wait(3)
            return super().send(request, context)

    scene.plugin = PausedSendPlugin
    with scene.open() as s, ThreadPoolExecutor(1) as pool:
        unit = s.setup_unit("发送许可", 3000)
        workflow, revision = s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")])
        s.run(workflow, revision)
        (plan,) = s.call("GET", "plans")["items"]
        path = f"plans/{plan['plan_id']}/confirm"
        sending = pool.submit(s.call, "POST", path)
        try:
            assert preparing.wait(2)
            s.call("POST", f"workflows/{workflow}/pause")
        finally:
            resume.set()
        order = sending.result(timeout=3)
        assert (order["send_state"], order["termination"]) == ("not_sent", "not_sent")
        assert scene.window.commands == []
        (reservation,) = s.call("GET", "reservations")["items"]
        assert reservation["status"] == "released"


def test_live_account_mismatch_blocks_all_new_orders_without_asset_queries(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    reads: list[str] = []

    class RecordingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def account(self, context: CommandContext) -> AccountEvidence:
            reads.append("账户资产")
            return super().account(context)

    scene.plugin = RecordingPlugin
    with scene.open() as s:
        unit = s.setup_unit("原账户", 6000)
        s.run(*s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        first, second = s.call("GET", "plans?status=pending")["items"]
        reads.clear()
        scene.window.account_id = "other"
        order = s.call("POST", f"plans/{first['plan_id']}/confirm")
        assert order["send_state"] == "not_sent"
        assert s.call("GET", "account/resources")["issues"][0]["scope"] == "all"
        blocked = s.http.post(f"plans/{second['plan_id']}/confirm", headers={"Idempotency-Key": "identity"})
        assert blocked.status_code == 503 and reads == [] and scene.window.commands == []


def test_terminal_resource_rejection_is_saved_and_checked_without_resending(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    scopes: list[ResourceScope] = []

    class RejectingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
            super().send(request, context)
            reference = ExternalOrderReference(self.account_id, request.order_date, "0001")
            return SendEvidence(SendStatus.REJECTED, reference, "券商证实可用资金不足", resource_rejected=True)

        def resources(
            self, start_date: date, end_date: date, scope: ResourceScope, context: CommandContext
        ) -> ReconciliationEvidence:
            scopes.append(scope)
            return super().resources(start_date, end_date, scope, context)

    scene.plugin = RejectingPlugin
    with scene.open() as s:
        unit = s.setup_unit("拒单只核对", 3000)
        s.run(*s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        (plan,) = s.call("GET", "plans")["items"]
        path = f"plans/{plan['plan_id']}/confirm"
        order = s.call("POST", path)
        assert (order["acceptance"], order["reconciliation"]) == ("rejected", "reconciled")
        assert s.call("POST", path) == order
        assert scopes == ["cash"] and len(scene.window.commands) == 1


@pytest.mark.parametrize("expires", [True, False])
def test_scoped_cash_failure_backs_off_and_preserves_original_deadline(tmp_path: Path, expires: bool) -> None:
    scene = DemandScene(tmp_path / "live")
    attempts: list[datetime] = []
    cash_fails = True

    class IntermittentPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def resources(
            self, start_date: date, end_date: date, scope: ResourceScope, context: CommandContext
        ) -> ReconciliationEvidence:
            result = super().resources(start_date, end_date, scope, context)
            assert result.account is not None
            if scope == "cash":
                attempts.append(self.clock.now())
                if cash_fails:
                    return replace(result, account=replace(result.account, available_cash=None, frozen_cash=None))
            return result

    scene.plugin = IntermittentPlugin
    with scene.open() as s:
        buyer = s.setup_unit("保留确认期限", 3000)
        first, second = scene.competing_plans(buyer)
        s.call("POST", f"plans/{first['plan_id']}/confirm")
        path = f"plans/{second['plan_id']}"
        response = s.http.post(path + "/confirm", headers={"Idempotency-Key": "wait-for-cash"})
        assert response.status_code == 503 and response.json()["code"] == "read_failed"
        waiting = s.call("GET", path)
        assert waiting["status"] == "authorized"
        assert tuple(waiting[key] for key in ("shares", "limit_price", "deadline")) == tuple(
            second[key] for key in ("shares", "limit_price", "deadline")
        )
        assert s.call("GET", "account/resources")["available_cash"] is None
        assert not s.http.post(path + "/confirm", headers={"Idempotency-Key": "backoff"}).is_success
        assert len(attempts) == 1

        cash_fails = False
        scene.clock.at = (
            datetime.fromisoformat(second["deadline"]) if expires else scene.clock.at + timedelta(seconds=3)
        )
        response = s.http.post(path + "/confirm", headers={"Idempotency-Key": "retry"})
        assert response.json()["code"] == ("expired" if expires else "insufficient_assets")
        assert len(attempts) == (1 if expires else 2)
        assert len(scene.window.commands) == 1


@pytest.mark.parametrize("sellable", [100, 0, None])
def test_cash_evidence_failure_preserves_sale_with_confirmed_share_basis(tmp_path: Path, sellable: int | None) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    scene.window.holdings = (position_fact("000002", "SZ", 100, 100),)
    cash_fails = False

    class MissingCashPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def account(self, context: CommandContext) -> AccountEvidence:
            result = super().account(context)
            return replace(result, available_cash=None, frozen_cash=None) if cash_fails else result

    scene.plugin = MissingCashPlugin
    with scene.open() as s:
        seller = s.setup_unit(
            "卖出不依赖现金",
            0,
            [
                {
                    "security": {"market": "SZ", "code": "000002"},
                    "shares": 100,
                    "amount": 900,
                    "fee": 0,
                    "bought": "2026-11-19",
                }
            ],
        )
        buyer = s.setup_unit("需要现金证据", 3000)
        s.run(*s.graph({"p": {"kind": "positions", "unit_ids": [seller]}, "s": trade()}, [("p", "s")]))
        s.run(*s.graph({"s": source("auction_long"), "b": trade(buyer)}, [("s", "b")]))
        plans = {p["side"]: p for p in s.call("GET", "plans?status=pending")["items"]}
        cash_fails = True
        scene.window.holdings = () if sellable is None else (position_fact("000002", "SZ", 100, sellable),)
        s.call("POST", "terminal/connect")
        failure = s.call("GET", "account/reconciliation")
        assert failure["checks"]["cash"]["state"] == "failed"
        assert failure["checks"]["holdings"]["state"] == ("failed" if sellable is None else "verified")
        buy = s.http.post(f"plans/{plans['buy']['plan_id']}/confirm", headers={"Idempotency-Key": "cash-missing"})
        assert buy.status_code == 503
        sale = s.http.post(f"plans/{plans['sell']['plan_id']}/confirm", headers={"Idempotency-Key": "current-holdings"})
        assert sale.status_code == {100: 200, 0: 409, None: 503}[sellable]
        assert scene.window.commands == (["sell 000002 10.00 100 -notip"] if sellable == 100 else [])


def test_scoped_cash_check_discovers_external_change_and_keeps_fixed_buy(tmp_path: Path) -> None:
    scene = DemandScene(tmp_path / "live")
    scene.window.available_cash = Decimal(3000)
    scene.window.holdings = (position_fact("000002", "SZ", 100, 100),)
    reads: list[str] = []

    class RecordingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
            reads.append("活动")
            return super().activity(start_date, end_date, context)

        def reconciliation_from_activity(
            self, activity: ActivityEvidence, context: CommandContext
        ) -> ReconciliationEvidence:
            reads.append("补读资产")
            return super().reconciliation_from_activity(activity, context)

        def resources(
            self, start_date: date, end_date: date, scope: ResourceScope, context: CommandContext
        ) -> ReconciliationEvidence:
            reads.append(str(scope))
            return super().resources(start_date, end_date, scope, context)

    scene.plugin = RecordingPlugin
    with scene.open() as s:
        unit = s.setup_unit("保留固定计划", 3000)
        first, second = sorted(
            scene.competing_plans(unit), key=lambda p: p["position"]["security"]["code"], reverse=True
        )
        sent = s.call("POST", f"plans/{first['plan_id']}/confirm")
        replacement = f"plans/{second['plan_id']}"
        scene.clock.at += timedelta(seconds=1)
        day = scene.clock.now().strftime("%Y%m%d")
        scene.window.orders = (
            order_fact(
                "000002",
                "SZ",
                "买入",
                sent["external_order_id"],
                day,
                quantity=200,
                filled=0,
                price=10,
                status="已撤",
                cancelled=200,
                amount=0,
            ),
        )
        scene.window.fills = (
            replace(
                fill_fact(
                    "000002", "SZ", "卖出", "manual", day, filled_day=day, identity="sold", quantity=100, amount=1000
                ),
                occurred_at=scene.clock.now(),
            ),
        )
        scene.window.holdings = ()
        scene.window.available_cash = Decimal(3994)
        reads.clear()
        result = s.call("POST", replacement + "/confirm")
        assert result["plan_id"] == second["plan_id"]
        assert s.call("GET", f"orders/{sent['order_id']}")["termination"] == "remainder_cancelled"
        assert reads == ["cash", "活动", "补读资产"]
        assert s.call("GET", "account/external-trades")["total"] == 1
        assert Decimal(s.call("GET", "account/unassigned")["cash"]) == 994
        assert s.call("GET", replacement) == {**second, "status": "submitted", "reason": None}
        assert scene.window.commands == ["buy 000002 10.00 200 -notip", "buy 000001 10.00 200 -notip"]


def test_pause_during_identity_check_commits_without_blocking_and_aborts_send(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    at_verify, allow_verify = Event(), Event()

    class SlowIdentityPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
            def verify() -> None:
                at_verify.set()
                assert allow_verify.wait(3)

            def dispatch() -> None:
                scene.window.commands.append("已原生发送")

            context.before_send(dispatch, verify_identity=verify)
            return SendEvidence(
                SendStatus.ECHO, ExternalOrderReference(self.account_id, request.order_date, "1"), "回显"
            )

    scene.plugin = SlowIdentityPlugin
    with scene.open() as s, ThreadPoolExecutor(2) as pool:
        unit = s.setup_unit("核验期间暂停", 3000)
        workflow, revision = s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")])
        s.run(workflow, revision)
        (plan,) = s.call("GET", "plans")["items"]
        sending = pool.submit(s.call, "POST", f"plans/{plan['plan_id']}/confirm")
        try:
            assert at_verify.wait(2)
            paused = pool.submit(s.call, "POST", f"workflows/{workflow}/pause")
            paused.result(timeout=1)
        finally:
            allow_verify.set()
        order = sending.result(timeout=2)
        assert order["send_state"] == "not_sent"
        assert order["reconciliation"] == "reconciled"
        assert scene.window.commands == []
        assert Decimal(s.call("GET", f"units/{unit}")["reserved_cash"]) == 0


def test_slow_native_dispatch_does_not_block_sqlite_writes(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    at_native, allow_native, waiting_echo, allow_echo = (Event() for _ in range(4))

    class SlowDispatchPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
            def dispatch() -> None:
                at_native.set()
                assert allow_native.wait(3)
                scene.window.commands.append("已原生发送")

            context.before_send(dispatch)
            waiting_echo.set()
            assert allow_echo.wait(3)
            return SendEvidence(
                SendStatus.ECHO, ExternalOrderReference(self.account_id, request.order_date, "1"), "回显"
            )

    scene.plugin = SlowDispatchPlugin
    with scene.open() as s, ThreadPoolExecutor(2) as pool:
        unit = s.setup_unit("发送不锁写库", 3000)
        workflow, revision = s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")])
        s.run(workflow, revision)
        (plan,) = s.call("GET", "plans")["items"]
        sending = pool.submit(s.call, "POST", f"plans/{plan['plan_id']}/confirm")
        try:
            assert at_native.wait(2)
            paused = pool.submit(s.call, "POST", f"workflows/{workflow}/pause")
            paused.result(timeout=1)
            allow_native.set()
            assert waiting_echo.wait(2)
            assert not sending.done() and scene.window.commands == ["已原生发送"]
        finally:
            allow_native.set()
            allow_echo.set()
        assert sending.result(timeout=2)["send_state"] == "terminal_received"
