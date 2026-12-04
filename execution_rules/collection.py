"""
账户采集的兼容调度入口：保留五秒冷却、重连触发及统一核对接线。
"""

from datetime import datetime
from sqlite3 import Connection
from threading import Lock

from contracts.execution import Order, Plan
from portfolio.ledger import WorkbenchLedger

from .reconciliation import AccountReconciliation
from .service import WorkbenchExecution
from .terminal import WorkbenchTerminal


class AccountCollection:
    """
    多个业务消费者共用一个冷却周期；一次核对由同一账户核对器完成。
    """

    def __init__(self, execution: WorkbenchExecution, ledger: WorkbenchLedger, terminal: WorkbenchTerminal) -> None:
        self.execution, self.terminal = execution, terminal
        self.clock = execution.clock
        self.reconciliation = AccountReconciliation(execution, ledger, terminal)
        self._lock = Lock()
        self._finished: datetime | None = None

    def require_submission(self, tx: Connection, plan: Plan) -> None:
        """
        沿用统一核对的连续覆盖、差异范围及十五秒准入规则。
        """
        self.reconciliation.require_submission(tx, plan)

    def reconnect(self) -> tuple[Order, ...]:
        """
        重连清除旧覆盖确认并立即核对，不能沿用上一轮的冷却期。
        """
        with self._lock:
            self._finished = None
            self.reconciliation.invalidate()
        return self.execution.track_open()

    def collect(self) -> tuple[Order, ...]:
        """
        上轮结束满五秒才再次核对；在途调用及冷却内的消费者使用已保存结果。
        """
        if not self._lock.acquire(blocking=False):
            return ()
        started = False
        try:
            if self._finished is not None and (self.clock.now() - self._finished).total_seconds() < 5:
                return ()
            started = True
            return self.reconciliation.reconcile()
        finally:
            if started:
                self._finished = self.clock.now()
            self._lock.release()
