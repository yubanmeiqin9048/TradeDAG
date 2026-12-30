"""
仓位建议能力 v1 公开契约；插件仅提供无状态的单次仓位建议观测读取，不持有数据库、本地缓存或共享进度。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from .plugin import StopSignal
from .types import Problem

ADVICE_CAPABILITY_ID = "advice"
ADVICE_API_VERSION = 1

type AdviceReadMode = Literal["live", "replay"]


@dataclass(frozen=True)
class PositionAdviceObservation:
    """
    单个交易日的一次仓位建议原始观测结果。

    status 明确区分三种情形：
    - complete：本次观测已获得有效仓位建议，`position_pct` 须为 `[0, 1]` 闭区间有限 `Decimal`
      （如 `Decimal("0.6")` 表示六成仓位），`available_at` 须为带时区时间且按北京时间解释的日期
      不晚于 `trading_date`；
    - pending：当日仓位建议尚未发布完成，由宿主按 `next_check_at` 推进下次检查；
    - failed：本次读取失败或上游缺失该交易日数据，由宿主记录脱敏后的 `problem` 并按 `next_check_at` 重试。

    `cutoff` 为来源声明的发布截止时刻；为空时沿用当日自然日截止。
    """

    status: Literal["complete", "pending", "failed"]
    position_pct: Decimal | None = None
    received_at: datetime | None = None
    available_at: datetime | None = None
    next_check_at: datetime | None = None
    cutoff: datetime | None = None
    problem: Problem | None = None


class AdviceCapability(ABC):
    """
    由插件 `Plugin.capability("advice")` 返回的仓位建议能力对象契约（v1）。

    不负责共享在途读取、快照持久化或插件级资源关闭；资源释放由宿主排空受管包装后调用 `Plugin.close()` 完成。
    """

    @property
    def point_in_time(self) -> bool:
        """
        标识该插件是否支持按 `trading_date` 与 `as_of` 还原历史当日仓位建议；仅返回当前最新建议的插件须重写为 False。
        """
        return True

    @abstractmethod
    def read(
        self,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        mode: AdviceReadMode = "live",
        stop: StopSignal | None = None,
    ) -> PositionAdviceObservation:
        """
        按交易日与业务评估时点执行一次仓位建议读取，返回当前观测、完整状态与建议下次检查时刻。

        :param trading_date: 本次交易日（北京时间自然日）。
        :param as_of: 业务评估时点（带时区北京时间）；用于判断当日发布窗口、截止时刻与下次检查时刻，与真实墙钟超时 `deadline` 解耦。
        :param deadline: 宿主允许本次读取的最晚墙钟截止时刻。
        :param mode: 读取模式；`"live"` 表示实时或试运行，`"replay"` 表示历史回测或画布回放。
        :param stop: 可选协作停止信号。
        :return: 明确区分 complete、pending 与 failed 的单次仓位建议观测结果。
        """
        ...


__all__ = [
    "ADVICE_API_VERSION",
    "ADVICE_CAPABILITY_ID",
    "AdviceCapability",
    "AdviceReadMode",
    "PositionAdviceObservation",
    "StopSignal",
]
