"""
新生命周期在隔离新库与可控外部资源边界验证退出保护。
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.workbench import WorkbenchRuntime
from contracts.common import Deadline
from contracts.errors import StorageUnavailable
from contracts.workbench import ConnectionState, ExternalServices
from management.workbench import create_app


class PendingResource:
    """
    替身代表尚未实际退出的来源请求；不创建真实连接。
    """

    finished = False

    def status(self) -> ConnectionState:
        return ConnectionState.UNCONFIGURED

    def close(self, deadline: Deadline) -> bool:
        return self.finished


def test_unconfigured_status_and_real_resource_exit_protect_directory(tmp_path: Path) -> None:
    source = PendingResource()
    runtime = WorkbenchRuntime(tmp_path, services=ExternalServices(source=source))
    app = create_app(runtime)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        status = client.get("/api/status").json()
        assert status["state"] == "running"
        assert status["connections"]["source"]["state"] == "unconfigured"
        assert status["connections"]["market"]["state"] == "unconfigured"
        assert status["connections"]["terminal"]["state"] == "unconfigured"
        assert status["account_state"] == "unknown"
        assert status["connections"]["source"]["message"]
        try:
            assert runtime.close(Deadline(runtime.clock.monotonic())) is False
            with pytest.raises(StorageUnavailable, match="占用"):
                WorkbenchRuntime(tmp_path).start()
            assert client.get("/api/workflows").status_code == 503
        finally:
            source.finished = True
        assert runtime.close(Deadline(runtime.clock.monotonic() + 1)) is True
    reopened = WorkbenchRuntime(tmp_path)
    reopened.start()
    assert reopened.close(Deadline(reopened.clock.monotonic() + 1)) is True


def test_shutdown_waits_for_admitted_management_requests(tmp_path: Path) -> None:
    runtime = WorkbenchRuntime(tmp_path)
    runtime.start()
    try:
        with runtime.management_request() as admitted:
            assert admitted
            assert not runtime.close()
            with pytest.raises(StorageUnavailable, match="占用"):
                WorkbenchRuntime(tmp_path).start()
        assert runtime.close()
    finally:
        runtime.close()
