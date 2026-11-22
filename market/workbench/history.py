"""
按请求时点从 eltdx 原生分页读取实际 K 线；仅按已知交易时段判定完成，不依赖日历覆盖。
"""

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from contracts.common import Clock
from contracts.workbench.common import Problem, Rejected, Security
from contracts.workbench.data import Bar, History, InputSpec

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
        None,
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

    def __init__(self, client: Any, clock: Clock) -> None:
        self._client = client
        self._clock = clock
        self._ranges = Cache[tuple[Security, InputSpec, date, int, bool], History](32)
        self._latest = Cache[tuple[Security, InputSpec], tuple[datetime, History]](32)

        self._referenced = Cache[str, History](16)

    def with_references(self, history: History, budget: Budget) -> History:
        """
        仅显式要求时按日期补原生有效昨收；不把不复权参考价拼进复权窗口。
        """
        if history.spec.adjustment != "none":
            raise Rejected(Problem("unsupported", "复权序列不拼入实际有效昨收。"))
        cached = self._referenced.get(history.stamp.input_id)
        if cached is not None:
            return cached
        security = history.security
        rows = history.bars
        code = symbol(security)
        refs: dict[date, Decimal | None] = {}
        today = self._clock.now().astimezone(BEIJING).date()
        for row in rows:
            day = row.start.date()
            if day in refs:
                continue
            if day == today:
                response = budget.read(lambda: self._client.quotes.get_snapshots([code]))
                if len(response) > 1:
                    raise ValueError("当日参考价响应重复。")
                if response:
                    check_identity(response[0], security)
                refs[day] = number(getattr(response[0], "pre_close_price", None), price=True) if response else None
            else:
                page = budget.read(lambda d=day: self._client.trades.history(code, d, start=0, count=1))
                check_identity(page, security)
                if page.trading_date != day:
                    raise ValueError("历史有效昨收日期不符。")
                price = number(getattr(page, "price_base_raw_f32", None), price=True)
                refs[day] = price.quantize(Decimal("0.001")) if price else None
        if not rows[-1].complete and not fresh(self._clock, history.stamp):
            raise Rejected(Problem("expired", "进行中 K 线在读取昨收时已过期。", subject=security))
        result = replace(
            history,
            stamp=replace(history.stamp, input_id=uuid4().hex),
            bars=tuple(replace(row, previous_close=refs[row.start.date()]) for row in rows),
        )
        if len(rows) <= 4096:
            self._referenced.put(history.stamp.input_id, result)
        return result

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
        key = (security, spec, as_of.date(), bucket, active)
        cached = self._ranges.get(key)
        day = self._clock.now().astimezone(BEIJING).date()
        if (
            not refresh
            and cached
            and cached.stamp.trading_date == day
            and (not active or fresh(self._clock, cached.stamp))
        ):
            return cached
        prefix: tuple[Bar, ...] = ()
        boundary = None
        target = spec.window
        prior = self._latest.get((security, spec))
        if prior and not refresh and spec.adjustment == "none" and not spec.include_in_progress:
            cutoff, previous = prior
            if previous.stamp.trading_date == day and cutoff.date() == as_of.date() and cutoff < as_of:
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
        if spec.window <= 4096:
            self._ranges.put(key, result)
            self._latest.put((security, spec), (as_of, result))
        return result
