"""
新工作台的唯一装配与生命周期；不启动旧后台生产者。
"""

import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock

from app.data_directory import DataDirectory
from app.permissions import restrict_to_current_user
from contracts.common import Clock, Deadline
from contracts.errors import StorageUnavailable
from contracts.trading_units import AccountReader
from contracts.workbench import ConnectionState, ExternalServices
from core.formulas import FormulaService
from core.trading_units import TradingUnitService
from core.workflows import WorkflowService
from storage.workbench import WorkbenchStore


class SystemClock:
    """
    生产墙钟带 UTC 时区，期限由同一单调时钟判断。
    """

    def now(self) -> datetime:
        """
        返回当前 UTC 时刻。
        """
        return datetime.now(UTC)

    def monotonic(self) -> float:
        """
        返回单调秒数。
        """
        return time.monotonic()


class WorkbenchRuntime:
    """
    持有新存储和业务服务；同一实例只能启动一次，可重复关闭。
    """

    def __init__(
        self, directory: Path, *, clock: Clock | None = None, services: ExternalServices | None = None
    ) -> None:
        self.directory = DataDirectory(directory)
        self.clock = clock or SystemClock()
        self.services = services or ExternalServices()
        self.state = "new"
        self._requests = 0
        self._gate = RLock()
        self.store: WorkbenchStore | None = None
        self.workflows: WorkflowService | None = None
        self.trading_units: TradingUnitService | None = None
        self.formulas: FormulaService | None = None

    def start(self) -> None:
        """
        先取得目录锁和新库，再开放业务服务；失败释放已取得资源。
        """
        if self.state == "running":
            return
        if self.state != "new":
            raise StorageUnavailable("运行实例已停止，请创建新的生命周期。")
        self.directory.acquire()
        try:
            self.store = WorkbenchStore.open(self.directory.path)
            restrict_to_current_user(self.directory.path)
            self.workflows = WorkflowService(self.store, self.clock)
            self.trading_units = TradingUnitService(
                self.store,
                self.clock,
                self.services.terminal if isinstance(self.services.terminal, AccountReader) else None,
            )
            self.formulas = FormulaService(self.store, self.clock)
            self.state = "running"
        except BaseException:
            self.close()
            raise

    def status(self) -> dict[str, object]:
        """
        仅返回本地状态及固定说明；空库不证明账户为空。
        """
        messages = {
            ConnectionState.UNCONFIGURED: "尚未配置连接，相关能力不可用。",
            ConnectionState.AVAILABLE: "连接可用，业务操作仍须逐次校验。",
            ConnectionState.LIMITED: "连接能力受限，请检查本机配置。",
            ConnectionState.FAILED: "连接失败，请检查本机配置。",
        }
        connections = {}
        for name in ("source", "market", "terminal"):
            resource = getattr(self.services, name)
            try:
                state = resource.status() if resource else ConnectionState.UNCONFIGURED
                message = messages[state]
            # 适配器可能抛出带凭据的 SDK 异常，状态边界只返回固定说明。
            except Exception:  # noqa: BLE001
                state, message = ConnectionState.FAILED, messages[ConnectionState.FAILED]
            connections[name] = {"state": state, "message": message}
        return {
            "state": self.state,
            "connections": connections,
            "account_state": "unknown",
            "updated_at": self.clock.now(),
        }

    @contextmanager
    def management_request(self) -> Generator[bool]:
        """
        关停先停止接纳；已接纳请求实际结束前保留数据库和目录锁。
        """
        with self._gate:
            admitted = self.state == "running"
            if admitted:
                self._requests += 1
        try:
            yield admitted
        finally:
            if admitted:
                with self._gate:
                    self._requests -= 1

    def close(self, deadline: Deadline | None = None) -> bool:
        """
        实际资源退出后才关库和释放锁；失败可重试，不以逻辑超时冒充退出。
        """
        if self.state == "closed":
            return True
        with self._gate:
            self.state = "stopping"
            if self._requests:
                return False
        deadline = deadline or Deadline(self.clock.monotonic() + 5)
        finished = True
        for resource in (self.services.source, self.services.market, self.services.terminal):
            if resource is not None:
                try:
                    finished = resource.close(deadline) and finished
                # 任一资源退出异常都保留锁；不能因其他资源成功就提前释放。
                except Exception:  # noqa: BLE001
                    finished = False
        if not finished:
            return False
        if self.store is not None:
            self.store.close()
            self.store = None
        self.workflows = None
        self.trading_units = None
        self.formulas = None
        self.directory.close()
        self.state = "closed"
        return True
