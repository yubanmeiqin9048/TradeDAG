"""
新工作台的依赖注入合同。跨职责写入传同一 Connection；事务不跨网络、SDK 或终端等待。
"""

from contextlib import AbstractContextManager
from datetime import date, datetime
from sqlite3 import Connection
from typing import Protocol

from contracts.workflows import Run


class UnitOfWork(Protocol):
    """
    write 在校验前取得写权限并于退出时提交或回滚；read 提供一致只读快照。
    """

    def read(self) -> AbstractContextManager[Connection]: ...
    def write(self) -> AbstractContextManager[Connection]: ...


class WorkflowControl(Protocol):
    """
    供宿主接纳入口轮次、检查期限和恢复控制。请求重试沿用 trigger_id。
    """

    def trigger(self, workflow_id: str, entry_id: str, revision_id: str, trigger_id: str) -> Run: ...
    def tick(self, now: datetime) -> None: ...
    def recover(self, trading_date: date) -> None: ...
