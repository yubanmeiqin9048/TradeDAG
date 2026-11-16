"""
仅在 SQLite 驱动边界制造实际提交错误，存储实现没有测试故障开关。
"""

import sqlite3
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch

from contracts.storage import CommitOutcome

_CONNECT = sqlite3.dbapi2.connect


@dataclass
class CommitFaults:
    """
    在指定次实际提交处出错；UNKNOWN 分别模拟断连和提交后回执丢失。
    """

    after: int | None = None
    outcome: CommitOutcome = CommitOutcome.COMMITTED
    persist: bool = False

    def fail_next_commit(self, outcome: CommitOutcome, *, persist: bool = False) -> None:
        """
        控制下一次驱动 COMMIT，不替换仓储或事务实现。
        """
        self.fail_commit_after(0, outcome, persist=persist)

    def fail_commit_after(self, count: int, outcome: CommitOutcome, *, persist: bool = False) -> None:
        """
        跳过指定次提交，再于驱动层注入一次故障。
        """
        self.after, self.outcome, self.persist = count, outcome, persist

    def connection_patch(self) -> Any:
        """
        返回进程内驱动替换上下文，退出后恢复真实连接工厂。
        """
        faults = self

        class FaultConnection(sqlite3.Connection):
            def commit(self) -> None:
                if faults.after is None:
                    return super().commit()
                if faults.after > 0:
                    faults.after -= 1
                    return super().commit()
                faults.after = None
                if faults.outcome == CommitOutcome.FAILED:
                    raise sqlite3.OperationalError("隔离测试：提交前失败")
                if faults.persist:
                    super().commit()
                else:
                    self.close()
                raise sqlite3.OperationalError("隔离测试：连接或提交回执丢失")

        def factory(*args: Any, **kwargs: Any) -> sqlite3.Connection:
            return _CONNECT(*args, **kwargs, factory=FaultConnection)

        return patch("sqlite3.dbapi2.connect", factory)
