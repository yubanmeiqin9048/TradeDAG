"""
选股来源原始读取协议与观测数据结构；不依赖存储、网络传输或具体来源实现。
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal, Protocol

from contracts.common import Problem, Security
from contracts.data import Strategy


@dataclass(frozen=True)
class ObservedMember:
    """
    来源累计的一只证券及其最初成功观测时刻；重复读取不改写首次时间。
    """

    security: Security
    first_seen_at: datetime
    name: str | None = None


@dataclass(frozen=True)
class SourceObservation:
    """
    单个外部策略与交易日的一次原始观测结果。

    status 明确区分三种情形，不把等待或失败合并成空名单：
    - complete：本次观测已构成完整发布，允许 members 为空以表达合法空名单；
    - pending：发布尚未完整，由宿主保留累计观测并按 next_check_at 推进下次检查；
    - failed：本次读取失败，由宿主保留既有观测并记录脱敏后的 problem，按 next_check_at 重试。

    cutoff 为来源自身声明的发布截止时刻；为空时沿用当日自然日截止。
    replace 为真时，宿主以本次观测成员替换先前未完成的累计成员，而非合并。
    """

    status: Literal["complete", "pending", "failed"]
    members: tuple[Security, ...] = ()
    names: dict[Security, str] = field(default_factory=dict)
    received_at: datetime | None = None
    next_check_at: datetime | None = None
    cutoff: datetime | None = None
    problem: Problem | None = None
    replace: bool = False


class SourceReader(Protocol):
    """
    选股来源原始读取契约：只提供策略目录与单次原始观测读取，不持有数据库或共享发布进度。
    """

    def strategies(self) -> tuple[Strategy, ...]:
        """
        返回来源支持的外部策略目录；调用不发起网络请求。

        :return: 外部策略目录元组。
        """
        ...

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
    ) -> SourceObservation:
        """
        按策略与交易日执行一次外部观测读取，返回当前观测、完整状态与建议下次检查时刻。

        :param strategy_id: 外部策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param deadline: 宿主允许本次共享读取的最晚截止时刻。
        :param observed: 宿主已持久化的先前累计观测成员，供来源判断分批发布是否完整。
        :return: 本次原始观测结果。
        """
        ...
