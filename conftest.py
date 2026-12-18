"""
后端测试并行配置：`-n auto` 使用的 worker 数按本机可用 CPU 数的一半计算，至少 1 个。
"""

from __future__ import annotations

import os

import pytest


def _available_parallelism() -> int:
    process_cpu_count = getattr(os, "process_cpu_count", None)
    if process_cpu_count is not None and (count := process_cpu_count()):
        return count
    sched_getaffinity = getattr(os, "sched_getaffinity", None)
    if sched_getaffinity is not None:
        return len(sched_getaffinity(0))
    return os.cpu_count() or 1


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    """
    将 pytest-xdist 自动并行数限制为可用 CPU 数的一半，避免与前端等其他任务争抢全部核心。
    """
    return max(1, _available_parallelism() // 2)
