from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Self

type UntrustedFailure = Exception | SystemExit


@dataclass(frozen=True)
class UntrustedOutcome[T]:
    value: T | None = None
    failure: UntrustedFailure | None = None


class UntrustedBoundary:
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
    value: T | None = None
    with UntrustedBoundary(on_failure=on_failure, catch_system_exit=catch_system_exit) as boundary:
        value = action()
    return UntrustedOutcome(value=value, failure=boundary.failure)
