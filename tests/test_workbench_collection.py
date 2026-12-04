"""
通过正式宿主及 HTTP 验证核对与重试拆分后的兼容行为；替身仅控制终端及后台唤醒。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Event, Semaphore, current_thread

import pytest

from app.terminal_api.context import CommandContext
from app.terminal_api.models import SendEvidence, SendStatus
from app.terminal_api.plugin import AccountEvidence, ActivityEvidence, OrderRequest
from tests.terminal_fake import OfflinePlugin
from tests.test_workbench_journeys import Scene, source, trade


@pytest.mark.parametrize("outcome", ["retry", "authorization", "deadline"])
def test_background_retries_only_authorized_unsent_fixed_plans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    cycles = Semaphore(0)
    finished = Semaphore(0)

    class ControlledWake(Event):
        """
        仅替换核对线程的等待边界，逐轮放行并在下一次等待确认本轮完成。
        """

        def wait(self, timeout: float | None = None) -> bool:
            if current_thread().name == "workbench-reconciliation":
                finished.release()
                cycles.acquire()
                return self.is_set()
            return super().wait(timeout)

        def set(self) -> None:
            super().set()
            cycles.release()

    monkeypatch.setattr("app.host.Event", ControlledWake)
    account = scene.plugin.account
    activity = scene.plugin.activity
    unavailable = False
    activity_reads: list[tuple[date, date, datetime]] = []

    def read_account(plugin: OfflinePlugin, context: CommandContext) -> AccountEvidence:
        if unavailable:
            raise TimeoutError
        return account(plugin, context)

    def read_activity(plugin: OfflinePlugin, start: date, end: date, context: CommandContext) -> ActivityEvidence:
        activity_reads.append((start, end, scene.clock.now()))
        return activity(plugin, start, end, context)

    def send_unknown(request: OrderRequest, context: CommandContext) -> SendEvidence:
        context.before_send()
        scene.window.commands.append(request.security.code)
        return SendEvidence(SendStatus.UNKNOWN, None, "离线发送结果未知")

    monkeypatch.setattr(scene.plugin, "account", read_account)
    monkeypatch.setattr(scene.plugin, "activity", read_activity)
    monkeypatch.setattr(scene.window, "send", send_unknown)
    with scene.open() as s:
        assert finished.acquire(timeout=3)
        unit = s.setup_unit("固定计划重试", 6000)
        workflow = s.graph({"src": source("auction_long"), "buy": trade(unit)}, [("src", "buy")])
        s.run(*workflow)
        (plan,) = s.call("GET", "plans")["items"]
        path = f"plans/{plan['plan_id']}"
        s.clock.at += timedelta(seconds=6)
        unavailable = True
        refused = s.http.post(path + "/confirm", headers={"Idempotency-Key": "confirm"})
        assert refused.status_code == 503 and refused.json()["code"] == "read_failed"
        assert s.call("GET", path) == {**plan, "status": "authorized", "reason": "等待有效账户证据"}
        assert s.call("GET", "orders")["total"] == 0

        unavailable = False
        if outcome == "authorization":
            s.call("PUT", f"workflows/{workflow[0]}/authorization", {"authorized": False})
        elif outcome == "deadline":
            s.clock.at = datetime.fromisoformat(plan["deadline"])
        cycles.release()
        assert finished.acquire(timeout=3)
        expected = "submitted" if outcome == "retry" else "invalid"
        saved = s.call("GET", path)
        assert saved["status"] == expected
        assert (saved["shares"], saved["limit_price"], saved["deadline"]) == (
            plan["shares"],
            plan["limit_price"],
            plan["deadline"],
        )
        if outcome != "retry":
            assert not s.window.commands and s.call("GET", "orders")["total"] == 0
            return

        (original,) = s.call("GET", "orders")["items"]
        reservation = s.call("GET", "reservations")["items"]
        assert original["reconciliation"] == "needs_evidence" and reservation
        reads = len(activity_reads)
        cycles.release()
        assert finished.acquire(timeout=3)
        assert len(activity_reads) == reads
        s.clock.at += timedelta(seconds=5)
        cycles.release()
        assert finished.acquire(timeout=3)
        assert len(activity_reads) == reads + 1
        assert s.call("GET", "orders")["items"] == [original]
        assert s.call("GET", "reservations")["items"] == reservation
        assert len(s.window.commands) == 1


def test_refresh_and_allocation_preview_share_account_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(tmp_path / "live")
    entered, release = Event(), Event()
    account = scene.plugin.account
    reads = 0

    def read_account(plugin: OfflinePlugin, context: CommandContext) -> AccountEvidence:
        nonlocal reads
        reads += 1
        entered.set()
        assert release.wait(3)
        return account(plugin, context)

    with scene.open() as s:
        unit = s.setup_unit("共享账户读取", 6000)
        previous = s.call("GET", "account")
        s.clock.at += timedelta(seconds=6)
        monkeypatch.setattr(scene.plugin, "account", read_account)
        with ThreadPoolExecutor(max_workers=2) as pool:
            refreshing = pool.submit(s.call, "POST", "account/refresh")
            try:
                assert entered.wait(3)
                previewing = pool.submit(
                    s.call,
                    "POST",
                    "allocations",
                    {"unit_id": unit, "cash": 1000, "account_snapshot_id": previous["account_snapshot_id"], "lots": []},
                )
            finally:
                release.set()
            refreshed, preview = refreshing.result(), previewing.result()
        assert reads == 1
        assert refreshed["received_at"] == s.clock.now().isoformat()
        assert preview["status"] == "preview"
        assert preview["allocation"]["account_snapshot_id"] == previous["account_snapshot_id"]
        assert s.call("GET", "account") == refreshed
