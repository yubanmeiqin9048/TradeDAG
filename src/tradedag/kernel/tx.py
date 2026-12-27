from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Protocol


class TransactionError(RuntimeError):
    """
    非法的事务生命周期、读写模式、嵌套或提交操作。
    """


class ReadTx(Protocol):
    """
    只读短事务句柄；不能写入、不能独立提交或整体回滚。
    """

    @property
    def read_only(self) -> bool:
        """
        当前事务句柄是否仅允许只读访问。
        """
        ...


class WriteTx(ReadTx, Protocol):
    """
    可写短事务句柄；可在外层事务内创建局部回滚保存点，不能独立提交或整体回滚。
    """

    def savepoint(self, name: str) -> AbstractContextManager[None]:
        """
        在当前写事务内创建局部保存点；异常退出仅撤销保存点范围内的变更与通知。

        :param name: 仅含字母、数字与下划线且以字母或下划线开头的保存点标识。
        :raises TransactionError: 事务已结束或保存点名称非法时抛出。
        """
        ...


class UnitOfWork(Protocol):
    """
    write 在校验前取得写权限并于退出时提交或回滚；read 提供一致只读快照。
    """

    def read(self) -> AbstractContextManager[ReadTx]:
        """
        返回一致只读快照的受限只读短事务上下文。
        """
        ...

    def write(self) -> AbstractContextManager[WriteTx]:
        """
        取得写入权并返回受限可写短事务上下文；正常退出提交，异常回滚。
        """
        ...


__all__ = [
    "ReadTx",
    "TransactionError",
    "UnitOfWork",
    "WriteTx",
]
