from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.data_directory import DataDirectory
from app.host import open_workbench
from management.workbench_api import openapi_contract


def test_official_assembly_has_every_route(tmp_path: Path) -> None:
    with open_workbench(tmp_path, port=9001) as app:
        assert app.openapi() == openapi_contract()


def test_offline_contract_does_not_start_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3
    from threading import Thread

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("离线导出不得打开数据库或启动线程")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    monkeypatch.setattr(Thread, "start", forbidden)
    schema = openapi_contract()
    assert schema["paths"]["/api/workbench/events"]["get"]["responses"]["200"]["content"]["text/event-stream"]


def test_official_assembly_has_builtin_formulas_but_no_account_evidence(tmp_path: Path) -> None:
    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        assert http.get("/openapi.json").json() == openapi_contract()
        assert http.get("/api/workbench/formulas").json()["total"] == 23
        result = http.get("/api/workbench/account")
        assert result.status_code == 503
        assert result.json()["code"] == "read_failed"


def test_framework_errors_return_problem(tmp_path: Path) -> None:
    base = "http://127.0.0.1:9001"
    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3230),
            headers={"Origin": base, "Idempotency-Key": "framework-errors"},
        ) as http,
    ):
        undecodable = http.post(
            "workflows", content=b'{"name":"\xd6\xd0"}', headers={"Content-Type": "application/json"}
        )
        assert undecodable.status_code == 400
        assert undecodable.json()["code"] == "invalid" and "detail" not in undecodable.json()
        method = http.delete("status")
        assert method.status_code == 405
        assert method.json()["code"] == "unsupported" and "GET" in method.headers["allow"]
        assert http.get("workflows").json()["total"] == 0


def test_backup_restores_settings_and_unit_to_separate_store(tmp_path: Path) -> None:
    live, restored = tmp_path / "live", tmp_path / "restored"
    base = "http://127.0.0.1:9001"

    def client(app):
        return TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3222),
            headers={"Origin": base, "Idempotency-Key": "first"},
        )

    with open_workbench(live, port=9001) as app, client(app) as http:
        reply = http.put("connections/gushi/credential", json={"secret": "offline-only"})
        assert reply.status_code == 200 and "offline-only" not in reply.text
        unit = http.post("units", json={"name": "第一单元", "max_holdings": 2, "allocation": "equal_batch"}).json()
        backup = http.post("backups").json()["backup_id"]
        assert http.post("backups").json()["backup_id"] == backup
        assert http.post(f"backups/{backup}/verify").is_success
        assert http.post(f"backups/{backup}/restore", json={"directory": str(restored)}).is_success
        assert http.post(f"backups/{backup}/restore", json={"directory": str(live)}).status_code == 409
    with open_workbench(restored, port=9001) as app, client(app) as http:
        assert http.get("units").json()["items"] == [unit]
        assert http.get("connections").json()[0]["credential_configured"] is True


def test_backup_restore_locked_directory_returns_busy_and_can_retry(tmp_path: Path) -> None:
    live, target = tmp_path / "live", tmp_path / "restored"
    base = "http://127.0.0.1:9001"
    with (
        open_workbench(live, port=9001) as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3222),
            headers={"Origin": base, "Idempotency-Key": "locked-restore"},
            raise_server_exceptions=False,
        ) as http,
    ):
        backup = http.post("backups").json()["backup_id"]
        with DataDirectory(target):
            response = http.post(f"backups/{backup}/restore", json={"directory": str(target)})
            assert response.status_code == 409
            assert response.json()["code"] == "busy"
            assert response.json()["message"] == "隔离目录不能取得本机独占锁"
            assert str(target) not in response.text and not any(target.iterdir())
        assert http.post(f"backups/{backup}/restore", json={"directory": str(target)}).is_success


def test_tracking_is_idle_without_work_and_resumes_after_sqlite_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    逐次触发后台核对，验证空闲、锁错误及下一周期恢复的状态。
    """
    import sqlite3
    from threading import Event, Semaphore, current_thread

    from execution_rules import WorkbenchExecution
    from tests.test_workbench_workflows_lifecycle import _wait

    original = WorkbenchExecution.track_open
    locked, resumed = Event(), Event()
    cycles = Semaphore(0)

    class ControlledStop(Event):
        """
        核对周期由用例放行，停止时仍唤醒线程以完成正常收尾。
        """

        def wait(self, timeout: float | None = None) -> bool:
            if current_thread().name == "workbench-reconciliation":
                cycles.acquire()
                return self.is_set()
            return super().wait(timeout)

        def set(self) -> None:
            super().set()
            cycles.release()

    def track(service):
        # recover() 在启动时先核对一次；只让首个周期读取碰到真实 SQLite 错误码。
        if current_thread().name.startswith("workbench-"):
            if not locked.is_set():
                locked.set()
                exc = sqlite3.OperationalError("database is locked")
                exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
                raise exc
            resumed.set()
        return original(service)

    monkeypatch.setattr("app.host.Event", ControlledStop)
    monkeypatch.setattr(WorkbenchExecution, "track_open", track)
    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):

        def reconciliation_status() -> dict[str, str | None]:
            return next(s for s in http.get("/api/workbench/status").json() if s["service"] == "reconciliation")

        cycles.release()
        _wait(lambda: reconciliation_status()["state"] == "idle")
        assert reconciliation_status() == {
            "service": "reconciliation",
            "state": "idle",
            "reason": "暂无核对任务",
            "checked_at": None,
        }
        assert not locked.is_set()
        created = http.post(
            "/api/workbench/workflows",
            json={"name": "采集测试"},
            headers={"Idempotency-Key": "create", "Origin": "http://127.0.0.1:9001"},
        ).json()
        http.post(
            f"/api/workbench/workflows/{created['workflow_id']}/resume",
            headers={"Idempotency-Key": "resume", "Origin": "http://127.0.0.1:9001"},
        )
        cycles.release()
        assert locked.wait(2)
        _wait(lambda: reconciliation_status()["reason"] == "数据库暂时被锁，下周期读取最新状态")
        cycles.release()
        assert resumed.wait(2)
        _wait(lambda: reconciliation_status()["reason"] == "终端插件不可用，请检查插件设置并连接")
        status = reconciliation_status()
        assert status["state"] == "limited" and status["checked_at"] is None
