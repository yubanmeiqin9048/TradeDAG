"""
验证诊断出口的并发隔离、故障降级、轮转与退出排空。
"""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from app.diagnostics import _Writer, workbench_logs
from app.host import open_workbench
from app.plugin_api import logger as plugin_logger
from contracts.diagnostics import capture_logs, logger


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
