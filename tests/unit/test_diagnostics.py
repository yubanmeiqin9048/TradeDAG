import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from tradedag_sdk import logger
from tradedag_sdk import logger as plugin_logger
from tradedag_sdk._logger import capture_logs

from tradedag.platform.logging import _Writer, workbench_logs
from tradedag.runtime.workbench import open_workbench


def _read(directory: Path, name: str = "tradedag.log") -> list[dict[str, Any]]:
    return [json.loads(line) for line in (directory / "logs" / name).read_text(encoding="utf-8").splitlines()]


def test_single_logger_reopens_with_host_and_drains_on_failure(tmp_path: Path, monkeypatch, capsys) -> None:
    assert logger is plugin_logger
    monkeypatch.delenv("TRADEDAG_LOG_LEVEL", raising=False)
    with open_workbench(tmp_path, plugins=(), port=9001, synchronous="OFF"):
        logger.debug("test.hidden")
        try:
            raise ValueError("private-content")
        except ValueError:
            plugin_logger.exception(
                "plugin.failed",
                plugin_id="offline",
                token="private-content",
                account_id="private-content",
                status="https://private-content",
                body=object(),
            )
    records = _read(tmp_path)
    assert records[0]["event"] == "workbench.starting" and records[-1]["event"] == "workbench.stopped"
    assert all(r["event"] != "test.hidden" for r in records)
    errors = _read(tmp_path, "error.log")
    assert errors == [r for r in records if r["level"] == "ERROR"]
    error = next(r for r in errors if r["event"] == "plugin.failed")
    assert error["error_type"] == "ValueError" and error["plugin_id"] == "offline"
    assert error["stack"][-1][0] == "test_diagnostics.py" and error["timestamp"].endswith("+08:00")
    assert "private-content" not in str(records) + capsys.readouterr().err
    monkeypatch.setenv("TRADEDAG_LOG_LEVEL", "DEBUG")
    with pytest.raises(RuntimeError, match="startup"), workbench_logs(tmp_path):
        logger.debug("test.visible")
        raise RuntimeError("startup")
    assert [r["event"] for r in _read(tmp_path)[len(records) :]] == [
        "workbench.starting",
        "test.visible",
        "workbench.failed",
        "workbench.stopped",
    ]


def test_concurrent_workflow_context_and_thread_handoff(tmp_path: Path) -> None:
    def publish(index: int) -> None:
        for sequence in range(100):
            logger.info("test.publish", node_id=f"node-{index}", input_total=sequence)

    with workbench_logs(tmp_path), ThreadPoolExecutor(max_workers=8) as pool:
        tasks = []
        for index in range(16):
            with logger.bind(run_id=f"run-{index}"):
                tasks.append(pool.submit(logger.wrap(publish), index))
        for task in tasks:
            task.result()
        pool.submit(logger.info, "test.unbound").result()
    records = _read(tmp_path)
    assert "run_id" not in records[-2]
    assert [(r["run_id"], r["node_id"], r["input_total"]) for r in records[1:-2] if r["run_id"] == "run-0"] == [
        ("run-0", "node-0", i) for i in range(100)
    ]
    assert len(records) == 1603
    assert all(r["run_id"][4:] == r["node_id"][5:] for r in records[1:-2])


@pytest.mark.parametrize("level", ["warning", "error"])
def test_alert_wakes_writer_waiting_for_more_info(tmp_path: Path, monkeypatch, level: str) -> None:
    monkeypatch.setattr("tradedag.platform.logging._BATCH_WAIT_SECONDS", 60.0)
    writer = _Writer(tmp_path / "logs")
    waiting, written = Event(), Event()
    wait = writer._condition.wait
    write = writer.main.write

    def signal_wait(timeout: float | None = None) -> bool:
        if timeout is not None:
            waiting.set()
        return wait(timeout)

    def signal_write(data: bytes) -> None:
        write(data)
        written.set()

    monkeypatch.setattr(writer._condition, "wait", signal_wait)
    monkeypatch.setattr(writer.main, "write", signal_write)
    writer.start()
    try:
        with capture_logs(writer.submit, debug=False):
            logger.info("test.first")
            assert waiting.wait(3)
            getattr(logger, level)("test.alert")
            assert written.wait(3)
            assert [entry["event"] for entry in _read(tmp_path)] == ["test.first", "test.alert"]
    finally:
        writer.close()


def test_console_groups_repeated_summaries_without_losing_file_records(tmp_path: Path, monkeypatch) -> None:
    messages: list[str] = []
    monkeypatch.setattr("tradedag.platform.logging._console", messages.append)
    writer = _Writer(tmp_path / "logs")
    with capture_logs(writer.submit, debug=False):
        for index in range(130):
            logger.error("test.failed", order_id="first", token="private-content")
            if index == 0:
                logger.warning("test.failed", order_id="first")
                logger.error("test.failed", order_id="second")
    writer.start()
    writer.close()
    records = _read(tmp_path)
    assert len(records) == 132
    assert _read(tmp_path, "error.log") == [record for record in records if record["level"] == "ERROR"]
    assert len(messages) == 2
    assert len(messages[0].splitlines()) == 3
    assert "count=126" in messages[0] and "count=4" in messages[1]
    assert "order_id=second" in messages[0] and "level=WARNING" in messages[0]
    assert "private-content" not in str(messages) + str(records)


def test_deep_exception_keeps_innermost_frames_and_redacts_cause(tmp_path: Path) -> None:
    def descend(depth: int) -> None:
        if depth:
            descend(depth - 1)
        else:
            raise ValueError("private-cause")

    with workbench_logs(tmp_path):
        try:
            try:
                descend(80)
            except ValueError as cause:
                raise RuntimeError("private-message") from cause
        except RuntimeError:
            logger.exception("test.deep")
    (record,) = _read(tmp_path, "error.log")
    assert record["error_type"] == "RuntimeError" and record["cause"]["error_type"] == "ValueError"
    frames = record["cause"]["stack"]
    assert len(frames) == 32
    assert all(frame[:2] == ["test_diagnostics.py", "descend"] for frame in frames)
    assert frames[-1][2] != frames[-2][2]
    assert "private-" not in str(record)


def test_saturated_queue_reserves_errors_and_drains_without_sentinel(tmp_path: Path) -> None:
    writer = _Writer(tmp_path / "logs", capacity=4)
    entered, release = Event(), Event()
    write = writer.main.write

    def blocked(data: bytes) -> None:
        entered.set()
        release.wait(5)
        write(data)

    writer.main.write = blocked
    writer.start()
    try:
        with capture_logs(writer.submit, debug=False):
            logger.info("test.blocked")
            assert entered.wait(3)
            for _ in range(5):
                logger.info("test.normal")
            logger.error("test.retained")
            logger.error("test.overflow")
    finally:
        release.set()
        writer.close()
    records = _read(tmp_path)
    assert [r["event"] for r in records] == ["test.blocked", *["test.normal"] * 3, "test.retained", "logs.dropped"]
    assert records[-1]["dropped"] == 3 and records[-1]["lost_errors"] == 1
    assert _read(tmp_path, "error.log") == records[-2:]


def test_file_failure_isolated_and_reopen_rotates(tmp_path: Path, capsys) -> None:
    directory = tmp_path / "logs"
    directory.mkdir()
    (directory / "tradedag.log").mkdir()
    with workbench_logs(tmp_path):
        logger.error("test.fallback")
    assert "日志写入失败" in capsys.readouterr().err
    assert _read(tmp_path, "error.log")[0]["event"] == "test.fallback"
    (directory / "tradedag.log").rmdir()
    writer = _Writer(directory)
    writer.errors.limit = 1
    writer.start()
    try:
        with capture_logs(writer.submit, debug=False):
            logger.error("test.recovered")
    finally:
        writer.close()
    assert _read(tmp_path, "error.log.1")[0]["event"] == "test.fallback"
    assert _read(tmp_path) == _read(tmp_path, "error.log")
