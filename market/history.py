"""
宿主 K 线窗口缓存：按实际交易时段切桶复用更大窗口，并对不复权已完成 K 线做增量补读。
"""

from dataclasses import dataclass, replace
from datetime import date, datetime

from contracts.common import Clock, Security
from contracts.data import Bar, History, InputSpec

from .source_service import BEIJING
from .values import Cache, fresh


def cutoff_bucket(at: datetime, spec: InputSpec) -> tuple[int, bool]:
    """
    按已结束的实际交易分钟切桶；午休时间不产生新的已完成窗口。

    :param at: 已转换为北京时间的截止时刻。
    :param spec: K 线周期与是否包含进行中 K 线的规格。
    :return: (已完成桶序号, 当前时刻是否处于活跃交易时段且包含进行中 K 线)。
    """
    minute = at.hour * 60 + at.minute
    elapsed = min(120, max(0, minute - 570)) + min(120, max(0, minute - 780))
    if spec.period == "day":
        return int(minute >= 900), spec.include_in_progress and 570 <= minute < 900
    return elapsed // int(spec.period[:-1]), spec.include_in_progress and (570 <= minute < 690 or 780 <= minute < 900)


@dataclass(frozen=True)
class HistoryPlan:
    """
    一次未命中完整缓存时的读取计划，携带实际请求规格及可复用的已完成前缀。
    """

    security: Security
    spec: InputSpec
    request_spec: InputSpec
    as_of: datetime
    range_key: tuple[Security, InputSpec, date, int, bool]
    latest_key: tuple[Security, InputSpec]
    prefix: tuple[Bar, ...]
    boundary: datetime | None


class HistoryCache:
    """
    宿主持有的 K 线窗口缓存；按条目数与估算内存占用淘汰最久未用项。
    """

    def __init__(self, clock: Clock, *, cache_bytes: int = 64 * 1024 * 1024) -> None:
        self._clock = clock
        self._ranges = Cache[tuple[Security, InputSpec, date, int, bool], History](
            4096, max_weight=cache_bytes * 3 // 4, weight=lambda h: 512 + len(h.bars) * 1024
        )
        self._latest = Cache[tuple[Security, InputSpec], tuple[datetime, History]](
            4096, max_weight=cache_bytes // 4, weight=lambda item: 512 + len(item[1].bars) * 1024
        )

    def cached(self, security: Security, spec: InputSpec, as_of: datetime) -> History | None:
        """
        查询当日有效缓存；命中且已有窗口不小于所需根数时返回裁剪后的副本，保留原采集依据。
        """
        as_of_bj = as_of.astimezone(BEIJING)
        bucket, active = cutoff_bucket(as_of_bj, spec)
        scope = replace(spec, window=0)
        key = (security, scope, as_of_bj.date(), bucket, active)
        found = self._ranges.get(key)
        day = self._clock.now().astimezone(BEIJING).date()
        if (
            found is not None
            and len(found.bars) >= spec.window
            and found.stamp.trading_date == day
            and (not active or fresh(self._clock, found.stamp))
        ):
            return found if found.spec == spec else replace(found, spec=spec, bars=found.bars[-spec.window :])
        return None

    def plan(self, security: Security, spec: InputSpec, as_of: datetime, *, refresh: bool) -> HistoryPlan:
        """
        生成本次原始读取计划；不复权且不含进行中 K 线时尽量只增量读取新增桶数。
        """
        as_of_bj = as_of.astimezone(BEIJING)
        bucket, active = cutoff_bucket(as_of_bj, spec)
        scope = replace(spec, window=0)
        range_key = (security, scope, as_of_bj.date(), bucket, active)
        latest_key = (security, scope)
        day = self._clock.now().astimezone(BEIJING).date()
        prefix: tuple[Bar, ...] = ()
        boundary: datetime | None = None
        request_spec = spec
        prior = self._latest.get(latest_key)
        if prior is not None and not refresh and spec.adjustment == "none" and not spec.include_in_progress:
            cutoff, previous = prior
            if (
                previous.stamp.trading_date == day
                and cutoff.date() == as_of_bj.date()
                and cutoff < as_of_bj
                and len(previous.bars) >= spec.window
            ):
                delta = bucket - cutoff_bucket(cutoff, spec)[0]
                if 0 < delta < spec.window:
                    prefix = previous.bars
                    boundary = cutoff
                    request_spec = replace(spec, window=delta)
        return HistoryPlan(
            security=security,
            spec=spec,
            request_spec=request_spec,
            as_of=as_of_bj,
            range_key=range_key,
            latest_key=latest_key,
            prefix=prefix,
            boundary=boundary,
        )

    def merge(self, plan: HistoryPlan, fetched: History) -> History:
        """
        将增量或全量原始读取结果合并为调用方请求的固定窗口。
        """
        if plan.boundary is None:
            return replace(fetched, spec=plan.spec, bars=fetched.bars[-plan.spec.window :])
        added = tuple(bar for bar in fetched.bars if bar.end > plan.boundary)
        return History(plan.security, plan.spec, fetched.stamp, (plan.prefix + added)[-plan.spec.window :])

    def store(self, plan: HistoryPlan, result: History) -> None:
        """
        将通过截止与新鲜度校验的结果写入范围缓存与最新增量起点缓存。
        """
        self._ranges.put(plan.range_key, result)
        self._latest.put(plan.latest_key, (plan.as_of, result))
