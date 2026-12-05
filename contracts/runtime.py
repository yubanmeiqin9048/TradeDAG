"""
新工作台的依赖注入合同。跨职责写入传同一 Connection；事务不跨网络、SDK 或终端等待。
"""

from contextlib import AbstractContextManager
from sqlite3 import Connection
from typing import Protocol


class UnitOfWork(Protocol):
    """
    write 在校验前取得写权限并于退出时提交或回滚；read 提供一致只读快照。
    """

    def read(self) -> AbstractContextManager[Connection]: ...
    def write(self) -> AbstractContextManager[Connection]: ...
