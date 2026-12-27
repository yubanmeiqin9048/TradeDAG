"""
工作台与插件共享的结构化日志入口。只传递诊断字段，导入时不启动线程或打开文件。
"""

from __future__ import annotations

import logging
import re
import sys
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import PurePath
from threading import Lock
from time import time_ns
from traceback import walk_tb
from types import TracebackType
from typing import Self

type Record = dict[str, object]
type Sink = Callable[[Record], None]

_IDENTIFIERS = frozenset(
    [
        "workflow_id",
        "run_id",
        "revision_id",
        "entry_id",
        "node_id",
        "plugin_id",
        "strategy_id",
        "snapshot_id",
        "batch_id",
        "plan_id",
        "order_id",
        "request_id",
        "status",
        "phase",
        "error_code",
        "worker",
        "operation",
    ]
)
_COUNTS = frozenset(["input_total", "output_total", "skipped_total", "duration_ms", "http_status", "attempt"])
_NAME = re.compile(r"[\w.-]{1,128}")
_context: ContextVar[Record] = ContextVar("diagnostic_fields")
_lifecycle = Lock()
_active_sink: Sink | None = None
_debug = False


def _fields(values: Record) -> Record:
    result: Record = {}
    for key, value in values.items():
        if (key in _IDENTIFIERS and type(value) is str and _NAME.fullmatch(value)) or (
            key in _COUNTS and type(value) is int and 0 <= value < 2**63
        ):
            result[key] = value
        elif key == "ports" and type(value) is dict:
            result[key] = {
                port: count
                for port, count in value.items()
                if type(port) is str and _NAME.fullmatch(port) and type(count) is int and 0 <= count < 2**63
            }
    return result


def _detach_exception(exc: BaseException) -> Record:
    frames = []
    for frame, line in deque(walk_tb(exc.__traceback__), maxlen=32):
        code = frame.f_code
        filename = PurePath(code.co_filename).name
        frames.append(
            (
                filename if _NAME.fullmatch(filename) else "unknown",
                code.co_name if _NAME.fullmatch(code.co_name) else "unknown",
                line,
            )
        )
    name = type(exc).__name__
    result: Record = {"error_type": name if _NAME.fullmatch(name) else "Exception", "stack": frames}
    sqlite_code = getattr(exc, "sqlite_errorcode", None)
    if type(sqlite_code) is int and 0 <= sqlite_code < 2**63:
        result["sqlite_code"] = sqlite_code
    return result


class _DiagnosticOutputBoundary:
    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        return exc is not None and isinstance(exc, Exception)


class _Logger:
    @contextmanager
    def bind(self, **fields: object) -> Generator[None]:
        """
        为当前调用链临时绑定诊断身份，退出时恢复外层字段。
        """
        token = _context.set(_context.get({}) | _fields(fields))
        try:
            yield
        finally:
            _context.reset(token)

    def wrap[**P, T](self, action: Callable[P, T]) -> Callable[P, T]:
        """
        捕获当前日志字段供异步任务使用，避免跨线程传播事务等其他上下文。
        """
        fields = _context.get({})

        def run(*args: P.args, **kwargs: P.kwargs) -> T:
            token = _context.set(fields)
            try:
                return action(*args, **kwargs)
            finally:
                _context.reset(token)

        return run

    def debug(self, event: str, **fields: object) -> None:
        """
        仅在调试模式记录高频事件。
        """
        if _debug:
            self._emit("DEBUG", event, fields)

    def info(self, event: str, **fields: object) -> None:
        """
        记录关键业务阶段及结果。
        """
        self._emit("INFO", event, fields)

    def warning(self, event: str, **fields: object) -> None:
        """
        记录可恢复故障或降级。
        """
        self._emit("WARNING", event, fields)

    def error(self, event: str, **fields: object) -> None:
        """
        记录失败事件，另写入错误日志。
        """
        self._emit("ERROR", event, fields)

    def exception(self, event: str, **fields: object) -> None:
        """
        在异常处理块内记录错误及脱敏调用栈。
        """
        self._emit("ERROR", event, fields, sys.exception())

    def _emit(self, level: str, event: str, fields: Record, exc: BaseException | None = None) -> None:
        sink = _active_sink
        if sink is None and level not in ("WARNING", "ERROR"):
            return
        with _DiagnosticOutputBoundary():
            if type(event) is not str or not _NAME.fullmatch(event):
                return
            module = sys._getframe(2).f_globals.get("__name__", "unknown")
            if type(module) is not str or not _NAME.fullmatch(module):
                module = "unknown"
            record = _context.get({}) | _fields(fields)
            record.update(level=level, event=event, module=module, time_ms=time_ns() // 1_000_000)
            if exc is not None:
                record.update(_detach_exception(exc))
                if exc.__cause__ is not None:
                    record["cause"] = _detach_exception(exc.__cause__)
            if sink is not None:
                sink(record)
            else:
                severity = logging.ERROR if level == "ERROR" else logging.WARNING
                logging.getLogger("tradedag").log(severity, "%s", record)


logger = _Logger()


def configure_sink(sink: Sink | None, *, debug: bool = False) -> None:
    """
    绑定或清除当前进程的全局结构化日志出口，并设置调试事件开关。
    """
    global _active_sink, _debug
    with _lifecycle:
        _active_sink = sink
        _debug = debug


def configure(sink: Sink | None, *, debug: bool = False) -> None:
    """
    `configure_sink` 的等价入口，供宿主日志后端绑定与解绑全局出口。
    """
    configure_sink(sink, debug=debug)


@contextmanager
def capture_logs(sink: Sink, *, debug: bool) -> Generator[None]:
    """
    在宿主生命周期内独占全局日志出口，禁止并行工作台混写数据目录。
    """
    global _active_sink, _debug
    with _lifecycle:
        if _active_sink is not None:
            raise RuntimeError("当前进程已有工作台日志出口")
        _active_sink, _debug = sink, debug
    try:
        yield
    finally:
        with _lifecycle:
            _active_sink, _debug = None, False


__all__ = [
    "Record",
    "Sink",
    "capture_logs",
    "configure",
    "configure_sink",
    "logger",
]
