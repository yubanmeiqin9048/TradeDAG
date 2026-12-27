from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Self

type UntrustedFailure = Exception | SystemExit


class StorageUnavailable(RuntimeError):
    """
    存储提交失败、目录无法锁定或结果无法确认，禁止据此继续发送。
    """


class FormatError(ValueError):
    """
    目录未初始化、身份不配对或格式不受支持；调用方不得自动重建。
    """


@dataclass(frozen=True)
class UntrustedOutcome[T]:
    """
    非受信任代码边界执行结果；成功时携带返回值，失败时保留脱敏待处理的异常对象。
    """

    value: T | None = None
    failure: UntrustedFailure | None = None


class UntrustedBoundary:
    """
    隔离插件或外部回调抛出的异常及可选 `SystemExit`，防止非受信任代码直接击穿宿主控制流。
    """

    def __init__(
        self,
        on_failure: Callable[[UntrustedFailure], None] | None = None,
        *,
        catch_system_exit: bool = True,
    ) -> None:
        self.failure: UntrustedFailure | None = None
        self._on_failure = on_failure
        self._catch_system_exit = catch_system_exit

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        if exc is None or not isinstance(exc, (Exception, SystemExit)):
            return False
        if isinstance(exc, SystemExit) and not self._catch_system_exit:
            return False
        self.failure = exc
        if self._on_failure is not None:
            self._on_failure(exc)
        return True


def capture_untrusted[T](
    action: Callable[[], T],
    *,
    on_failure: Callable[[UntrustedFailure], None] | None = None,
    catch_system_exit: bool = True,
) -> UntrustedOutcome[T]:
    """
    在隔离边界内执行非受信任回调并返回统一结果对象。

    :param action: 待执行的无参回调。
    :param on_failure: 捕获异常后的可选副作用回调。
    :param catch_system_exit: 是否同时拦截 `SystemExit`。
    :return: 包含返回值或捕获异常的结果对象。
    """
    value: T | None = None
    with UntrustedBoundary(on_failure=on_failure, catch_system_exit=catch_system_exit) as boundary:
        value = action()
    return UntrustedOutcome(value=value, failure=boundary.failure)


__all__ = [
    "FormatError",
    "StorageUnavailable",
    "UntrustedBoundary",
    "UntrustedFailure",
    "UntrustedOutcome",
    "capture_untrusted",
]
