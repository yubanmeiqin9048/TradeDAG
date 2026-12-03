"""
按请求时点从 eltdx 原生分页读取实际 K 线；仅按已知交易时段判定完成，不依赖日历覆盖。
"""

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any

from contracts.common import Clock, Problem, Rejected, Security
from contracts.data import Bar, History, InputSpec

from .requests import Budget
from .sources import BEIJING
from .values import Cache, check_identity, fresh, number, stamp, symbol

_PERIOD = {"day": 4, "1m": 7, "5m": 0, "15m": 1, "30m": 2, "60m": 3}
_ADJUST = {"none": "none", "forward": "qfq", "backward": "hfq"}


def _interval(raw: Any, period: str) -> tuple[datetime, datetime]:
    if not isinstance(raw.time, datetime) or raw.time.utcoffset() is None:
        raise ValueError("K 线时间缺少时区。")
    at = raw.time.astimezone(BEIJING)
    if period == "day":
        return datetime.combine(at.date(), time(9, 30), BEIJING), datetime.combine(at.date(), time(15), BEIJING)
    duration = int(period[:-1])
    end = at + timedelta(minutes=duration)
    for start_time, end_time in ((time(9, 30), time(11, 30)), (time(13), time(15))):
        start = datetime.combine(at.date(), start_time, BEIJING)
        if (
            start <= at
            and end <= datetime.combine(at.date(), end_time, BEIJING)
            and not (at - start).total_seconds() % (duration * 60)
        ):
            return at, end
    raise ValueError("分钟 K 线超出周期交易区间。")


def _bar(raw: Any, start: datetime, end: datetime, complete: bool) -> Bar:
    opening, high, low, close = (number(getattr(raw, k, None), price=True) for k in ("open", "high", "low", "close"))
    if (high is not None and any(v > high for v in (opening, low, close) if v is not None)) or (
        low is not None and any(v < low for v in (opening, close) if v is not None)
    ):
        raise ValueError("K 线高低价矛盾。")
    lots = number(getattr(raw, "volume_lots", None))
    return Bar(
        start,
        end,
        complete,
        opening,
        high,
        low,
        close,
        lots * 100 if lots is not None else None,
        number(getattr(raw, "amount", None)),
    )


def _cutoff(at: datetime, spec: InputSpec) -> tuple[int, bool]:
    # 按已结束的实际交易分钟切桶；午休时间不产生新的已完成窗口。
    minute = at.hour * 60 + at.minute
    elapsed = min(120, max(0, minute - 570)) + min(120, max(0, minute - 780))
    if spec.period == "day":
        return int(minute >= 900), spec.include_in_progress and 570 <= minute < 900
    return elapsed // int(spec.period[:-1]), spec.include_in_progress and (570 <= minute < 690 or 780 <= minute < 900)


class SeriesReader:
    """
    在行情请求槽内调用，按完整所需窗口读取或拒绝，不能返回半页当作计算成功。
    """

    def __init__(self, client: Any, clock: Clock, *, cache_bytes: int = 64 * 1024 * 1024) -> None:
        self._client = client
        self._clock = clock
        # 每根按 1 KiB 保守估算 Decimal、日期和容器成本；两处引用也分别计入预算。
        self._ranges = Cache[tuple[Security, InputSpec, date, int, bool], History](
            4096, max_weight=cache_bytes * 3 // 4, weight=lambda h: 512 + len(h.bars) * 1024
        )
        self._latest = Cache[tuple[Security, InputSpec], tuple[datetime, History]](
            4096, max_weight=cache_bytes // 4, weight=lambda item: 512 + len(item[1].bars) * 1024
        )

    def collect(self, security: Security, spec: InputSpec, as_of: datetime, refresh: bool, budget: Budget) -> History:
        """
        按 SDK 开始时间请求；只有实际空页表示取尽。进行中的记录不当作完成历史。
        """
        code = symbol(security)
        if (
            spec.period not in _PERIOD
            or spec.adjustment not in _ADJUST
            or type(spec.window) is not int
            or spec.window < 1
            or as_of.utcoffset() is None
            or as_of > self._clock.now()
        ):
            raise Rejected(Problem("invalid", "K 线输入规范或截止时点无效。", subject=security))
        as_of = as_of.astimezone(BEIJING)
        bucket, active = _cutoff(as_of, spec)
        # 同口径、同截止桶只保存最大已读窗口；交付时仍使用调用方原来的 InputSpec。
        scope = replace(spec, window=0)
        key = (security, scope, as_of.date(), bucket, active)
        cached = self._ranges.get(key)
        day = self._clock.now().astimezone(BEIJING).date()
        if (
            not refresh
            and cached
            and len(cached.bars) >= spec.window
            and cached.stamp.trading_date == day
            and (not active or fresh(self._clock, cached.stamp))
        ):
            return cached if cached.spec == spec else replace(cached, spec=spec, bars=cached.bars[-spec.window :])
        prefix: tuple[Bar, ...] = ()
        boundary = None
        target = spec.window
        prior = self._latest.get((security, scope))
        if prior and not refresh and spec.adjustment == "none" and not spec.include_in_progress:
            cutoff, previous = prior
            if (
                previous.stamp.trading_date == day
                and cutoff.date() == as_of.date()
                and cutoff < as_of
                and len(previous.bars) >= spec.window
            ):
                delta = bucket - _cutoff(cutoff, spec)[0]
                if 0 < delta < spec.window:
                    prefix, boundary, target = previous.bars, cutoff, delta
        rows: list[Bar] = []
        offset = 0
        oldest = None
        live_stamp = None
        while len(rows) < target:
            if offset > 65535:
                raise Rejected(Problem("read_failed", "超出 K 线可寻址范围。", subject=security))
            # 首次只取所需根数。历史截止早于主站最新页时按原生页长回溯，而非逐根请求。
            count = min(800, target - len(rows)) if not offset or rows else 800
            page = budget.read(
                lambda start=offset, n=count: self._client.bars.get(
                    code,
                    period=spec.period,
                    adjust=_ADJUST[spec.adjustment],
                    start=start,
                    count=n,
                    all_pages=False,
                    bar_time="start",
                )
            )
            received = stamp(self._clock)
            check_identity(page, security)
            if (
                (page.start, page.request_count, page.period_raw, page.period_param_raw, page.adjust_mode)
                != (offset, count, _PERIOD[spec.period], 1, _ADJUST[spec.adjustment])
                or page.count != len(page.bars)
                or page.count > count
            ):
                raise ValueError("K 线响应口径或数量不符。")
            if not page.count:
                raise Rejected(Problem("history_short", "实际 K 线根数不足。", subject=security))
            for raw in reversed(page.bars):
                start, end = _interval(raw, spec.period)
                if oldest is not None and end > oldest:
                    raise ValueError("K 线分页重叠或顺序非法。")
                oldest = start
                if boundary is not None and end <= boundary:
                    target = len(rows)
                    break
                complete = end <= as_of
                if complete or (spec.include_in_progress and start <= as_of < end and self._clock.now() < end):
                    if not complete:
                        live_stamp = received
                    rows.append(_bar(raw, start, end, complete))
                    if len(rows) == target:
                        break
            offset += page.count
        evidence = live_stamp or stamp(self._clock)
        rows.reverse()
        if rows and not rows[-1].complete and not fresh(self._clock, evidence):
            raise Rejected(Problem("expired", "进行中 K 线已过期。", subject=security))
        result = History(security, spec, evidence, (prefix + tuple(rows))[-spec.window :])
        self._ranges.put(key, result)
        self._latest.put((security, scope), (as_of, result))
        return result
