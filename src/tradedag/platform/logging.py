from __future__ import annotations

import json
import os
import sys
from collections.abc import Generator
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path
from threading import Condition, Thread
from time import time_ns
from typing import BinaryIO

from tradedag_sdk._logger import Record, capture_logs, configure_sink, logger

from tradedag.kernel.types import BEIJING

_BACKUPS = 10
_BATCH_SIZE = 128
_BATCH_WAIT_SECONDS = 0.01


def _console(message: str) -> None:
    with suppress(OSError, ValueError, AttributeError, RuntimeError):
        print(message, file=sys.stderr, flush=True)


class _LogFile:
    def __init__(self, path: Path, limit: int) -> None:
        self.path = path
        self.limit = limit
        self.stream: BinaryIO | None = None
        self.failed = False

    def close(self) -> None:
        if self.stream is not None:
            stream, self.stream = self.stream, None
            with suppress(OSError):
                stream.close()

    def write(self, data: bytes) -> None:
        if not data:
            return
        try:
            if self.stream is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.stream = self.path.open("ab")
            size = self.stream.tell()
            if size and size + len(data) > self.limit:
                self.close()
                for index in range(_BACKUPS, 0, -1):
                    older = self.path.with_suffix(f".log.{index}")
                    newer = self.path.with_suffix(f".log.{index - 1}") if index > 1 else self.path
                    if newer.exists():
                        newer.replace(older)
                self.stream = self.path.open("ab")
            self.stream.write(data)
            self.stream.flush()
            self.failed = False
        except OSError as exc:
            self.close()
            if not self.failed:
                _console(f"日志写入失败 {self.path.name} {type(exc).__name__}")
                self.failed = True


class _Writer:
    def __init__(self, directory: Path, capacity: int = 8192) -> None:
        self.main = _LogFile(directory / "tradedag.log", 20 * 1024**2)
        self.errors = _LogFile(directory / "error.log", 10 * 1024**2)
        self._capacity = capacity
        self._regular_limit = capacity - max(1, capacity // 16)
        self._condition = Condition()
        self._pending: list[Record] = []
        self._urgent = False
        self._dropped = self._lost_errors = 0
        self._closing = False
        self._thread = Thread(target=self._run, name="workbench-logs", daemon=True)

    def submit(self, record: Record) -> None:
        error = record["level"] == "ERROR"
        with self._condition:
            if self._closing:
                return
            if len(self._pending) >= (self._capacity if error else self._regular_limit):
                self._dropped += 1
                self._lost_errors += int(error)
                return
            self._pending.append(record)
            if not self._urgent and record["level"] in ("WARNING", "ERROR"):
                self._urgent = True
                self._condition.notify()
            elif len(self._pending) in (1, _BATCH_SIZE):
                self._condition.notify()

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        with self._condition:
            self._closing = True
            self._condition.notify()
        self._thread.join()

    def _run(self) -> None:
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._pending or self._closing)
                    if not self._pending:
                        return
                    self._condition.wait_for(
                        lambda: self._closing or self._urgent or len(self._pending) >= _BATCH_SIZE,
                        timeout=_BATCH_WAIT_SECONDS,
                    )
                    batch, self._pending = self._pending, []
                    self._urgent = False
                    dropped, lost_errors = self._dropped, self._lost_errors
                    self._dropped = self._lost_errors = 0
                if dropped:
                    batch.append(
                        {
                            "event": "logs.dropped",
                            "module": __name__,
                            "level": "ERROR" if lost_errors else "WARNING",
                            "time_ms": time_ns() // 1_000_000,
                            "dropped": dropped,
                            "lost_errors": lost_errors,
                        }
                    )
                for offset in range(0, len(batch), _BATCH_SIZE):
                    self._write(batch[offset : offset + _BATCH_SIZE])
        finally:
            self.main.close()
            self.errors.close()

    def _write(self, batch: list[Record]) -> None:
        lines, errors = [], []
        summaries: dict[str, tuple[str, int]] = {}
        for record in batch:
            millis = record.pop("time_ms")
            assert isinstance(millis, int)
            timestamp = datetime.fromtimestamp(millis / 1000, BEIJING).isoformat(timespec="milliseconds")
            if record["level"] in ("WARNING", "ERROR"):
                summary = " ".join(
                    f"{key}={value}" for key, value in record.items() if key not in ("stack", "cause", "ports")
                )
                first, count = summaries.get(summary, (timestamp, 0))
                summaries[summary] = first, count + 1
            record["timestamp"] = timestamp
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            lines.append(line)
            if record["level"] == "ERROR":
                errors.append(line)
        self.main.write("".join(lines).encode("utf-8", "backslashreplace"))
        self.errors.write("".join(errors).encode("utf-8", "backslashreplace"))
        if summaries:
            _console(
                "\n".join(
                    f"{summary} timestamp={first}" + (f" count={count}" if count > 1 else "")
                    for summary, (first, count) in summaries.items()
                )
            )


@contextmanager
def workbench_logs(directory: Path) -> Generator[None]:
    """
    为已通过校验的工作台数据目录启动异步轮转 JSONL 日志出口，关闭时等全部已接收事件写完。
    """
    writer = _Writer(directory / "logs")
    writer.start()
    try:
        with capture_logs(writer.submit, debug=os.getenv("TRADEDAG_LOG_LEVEL", "").upper() == "DEBUG"):
            logger.info("workbench.starting")
            try:
                yield
            except Exception:
                logger.exception("workbench.failed")
                raise
            finally:
                logger.info("workbench.stopped")
    finally:
        writer.close()


__all__ = [
    "Record",
    "capture_logs",
    "configure_sink",
    "logger",
    "workbench_logs",
]
