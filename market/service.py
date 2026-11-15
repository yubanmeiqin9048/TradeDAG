"""
组合历史日线与共用日历，保留逐项来源、已知冲突和不可变获取版本。
"""

from dataclasses import replace
from datetime import date, timedelta, timezone

from contracts.common import Clock, Deadline
from contracts.market import (
    CalendarDay,
    CalendarRequest,
    CalendarResult,
    DailyBar,
    DailyField,
    FieldValue,
    HistoryRequest,
    HistoryResult,
    MarketIssue,
    ResultStatus,
)
from market.adapters.base import HistorySource
from market.validation import equivalent, validate_bar

_BEIJING = timezone(timedelta(hours=8))


def _dates(start: date, end: date) -> tuple[date, ...]:
    return tuple(start + timedelta(days=offset) for offset in range((end - start).days + 1))


def _status(available: int, total: int) -> ResultStatus:
    if total and available == total:
        return ResultStatus.AVAILABLE
    return ResultStatus.PARTIAL if available else ResultStatus.UNAVAILABLE


class MarketService:
    """
    仅实现历史与日历合同；来源显式注入，构造不启动工作或连接。

    历史缓存键包含请求字段、证券、窗口和截止日；refresh 发布新版本，不改旧输入。
    """

    def __init__(self, primary: HistorySource, supplement: HistorySource, clock: Clock) -> None:
        self.primary = primary
        self.supplement = supplement
        self.clock = clock
        self._histories: dict[tuple[HistoryRequest, date], HistoryResult] = {}
        self._calendars: dict[CalendarRequest, CalendarResult] = {}
        self._calendar_conflicts: dict[date, CalendarDay] = {}
        self._calendar_observed: dict[date, CalendarDay] = {}
        self._field_conflicts: dict[tuple[object, date, DailyField], FieldValue] = {}

    def _today(self) -> date:
        return self.clock.now().astimezone(_BEIJING).date()

    def _fresh(self, result: CalendarResult, *, daily: bool) -> bool:
        evidence = [item for day in result.days for item in day.evidence]
        if not evidence:
            return False
        now = self.clock.now()
        monotonic = self.clock.monotonic()
        return all(
            0 <= (now - item.fetched_at).total_seconds() <= 86400
            and 0 <= monotonic - item.fetched_monotonic <= 86400
            and (not daily or item.fetched_at.astimezone(_BEIJING).date() == self._today())
            for item in evidence
        )

    def calendar(self, request: CalendarRequest, deadline: Deadline, *, refresh: bool = False) -> CalendarResult:
        """
        自然日完整性只由实际返回事实确认；刷新失败可复用仍在二十四小时内的证据。
        """
        if request.start > request.end:
            raise ValueError("日历起始日期不能晚于结束日期")
        old = self._calendars.get(request)
        if (
            not refresh
            and old is not None
            and self._fresh(old, daily=True)
            and not any(day.trading_date in self._calendar_conflicts for day in old.days)
        ):
            return old
        primary = self.primary.calendar(request.start, request.end, deadline)
        supplement = self.supplement.calendar(request.start, request.end, deadline)
        issues = list(primary.issues + supplement.issues)
        days: list[CalendarDay] = []
        for trading_date in _dates(request.start, request.end):
            observations = [day for day in primary.days + supplement.days if day.trading_date == trading_date]
            states = {day.is_trading_day for day in observations if day.is_trading_day is not None}
            evidence = tuple(item for day in observations for item in day.evidence)
            previous_observation = self._calendar_observed.get(trading_date)
            if (
                states
                and previous_observation is not None
                and previous_observation.is_trading_day is not None
                and previous_observation.is_trading_day not in states
            ):
                states.add(previous_observation.is_trading_day)
                evidence = previous_observation.evidence + evidence
            if len(states) > 1:
                previous = self._calendar_conflicts.get(trading_date)
                if previous is not None:
                    evidence = previous.evidence + evidence
                self._calendar_conflicts[trading_date] = CalendarDay(trading_date, None, evidence, "日历来源冲突")
            conflict = self._calendar_conflicts.get(trading_date)
            if conflict is not None:
                day = conflict
                issues.append(MarketIssue("conflict", "combined", "日期冲突持续，不能视为休市", trading_date))
            elif states:
                day = CalendarDay(trading_date, next(iter(states)), evidence)
                self._calendar_observed[trading_date] = day
            else:
                previous_day = (
                    next((day for day in old.days if day.trading_date == trading_date), None) if old else None
                )
                if old is not None and self._fresh(old, daily=False) and previous_day is not None:
                    day = previous_day
                else:
                    day = CalendarDay(trading_date, None, reason="日期未确认：无显式记录或实际覆盖不足")
                issues.append(MarketIssue("date_unconfirmed", "combined", "本次未取得日期确认记录", trading_date))
            days.append(day)
        result = CalendarResult(
            request, tuple(days), _status(sum(day.is_trading_day is not None for day in days), len(days)), tuple(issues)
        )
        self._calendars[request] = result
        return result

    def _merge(self, primary: DailyBar | None, supplement: DailyBar | None, issues: list[MarketIssue]) -> DailyBar:
        base = primary if primary is not None else supplement
        assert base is not None
        fields: list[FieldValue] = []
        for field in DailyField:
            left = primary.get(field) if primary else FieldValue(field, None)
            right = supplement.get(field) if supplement else FieldValue(field, None)
            key = (base.security, base.trading_date, field)
            if left.value is not None and right.value is not None:
                evidence = left.evidence + right.evidence
                if not equivalent(left, right):
                    value = FieldValue(field, None, evidence, "字段来源冲突", (left.value, right.value))
                    self._field_conflicts[key] = value
                else:
                    value = replace(left, evidence=evidence, observations=(left.value, right.value))
            else:
                value = left if left.value is not None else right
            if key in self._field_conflicts:
                value = self._field_conflicts[key]
                issues.append(MarketIssue("conflict", "combined", "历史字段来源冲突", base.trading_date, field))
            fields.append(value)
        merged = replace(base, fields=tuple(fields))
        if not validate_bar(merged):
            issues.append(MarketIssue("invalid_combination", "combined", "补充后记录内部不一致", base.trading_date))
            merged = replace(
                merged, fields=tuple(replace(item, value=None, reason="补充后记录内部不一致") for item in fields)
            )
        return merged

    def history(self, request: HistoryRequest, deadline: Deadline, *, refresh: bool = False) -> HistoryResult:
        """
        严格截止昨日，交易日由完整日历确定，停牌和上市不足不向前填补。
        """
        if request.window <= 0 or not request.fields:
            raise ValueError("历史窗口及所需字段不能为空")
        security = request.security
        if (
            not security.confirmed
            or len(security.code) != 6
            or not security.code.isascii()
            or not security.code.isdigit()
        ):
            raise ValueError("历史请求证券身份未确认或代码非法")
        cutoff = min(self._today() - timedelta(days=1), request.as_of - timedelta(days=1), request.end or date.max)
        if request.calendar_start > cutoff:
            raise ValueError("历史日历证明下界晚于截止日期")
        key = (request, cutoff)
        calendar = self.calendar(
            CalendarRequest(security.exchange, request.calendar_start, cutoff), deadline, refresh=refresh
        )
        if calendar.status != ResultStatus.AVAILABLE:
            return HistoryResult(request, cutoff, (), (), calendar, ResultStatus.UNAVAILABLE, calendar.issues)
        old = self._histories.get(key)
        if (
            not refresh
            and old is not None
            and not any(
                (bar.security, bar.trading_date, field) in self._field_conflicts
                and bar.get(field) != self._field_conflicts[(bar.security, bar.trading_date, field)]
                for bar in old.bars
                for field in DailyField
            )
            and tuple((day.trading_date, day.is_trading_day) for day in old.calendar.days)
            == tuple((day.trading_date, day.is_trading_day) for day in calendar.days)
        ):
            result = replace(
                old,
                calendar=calendar,
                issues=tuple(issue for issue in old.issues if issue not in old.calendar.issues) + calendar.issues,
            )
            self._histories[key] = result
            return result
        expected = tuple(day.trading_date for day in calendar.days if day.is_trading_day is True)[-request.window :]
        issues = list(calendar.issues)
        if len(expected) < request.window:
            issues.append(MarketIssue("coverage", "combined", "日历证明范围内交易日不足"))
        if not expected:
            return HistoryResult(request, cutoff, (), (), calendar, ResultStatus.UNAVAILABLE, tuple(issues))
        primary = self.primary.history(security, expected[0], cutoff, deadline)
        issues.extend(primary.issues)
        primary_rows = self._aligned(primary.bars, request, issues)
        needs_supplement = any(
            trading_date not in primary_rows
            or any(primary_rows[trading_date].get(field).value is None for field in request.fields)
            for trading_date in expected
        )
        supplement_rows: dict[date, DailyBar] = {}
        if needs_supplement:
            supplement = self.supplement.history(security, expected[0], cutoff, deadline)
            issues.extend(supplement.issues)
            supplement_rows = self._aligned(supplement.bars, request, issues)
        bars: list[DailyBar] = []
        complete = 0
        for trading_date in expected:
            left, right = primary_rows.get(trading_date), supplement_rows.get(trading_date)
            if left is None:
                issues.append(
                    MarketIssue("missing_day", self.primary.source_id, "主来源缺日或记录已丢弃", trading_date)
                )
            if left is None and right is None:
                issues.append(
                    MarketIssue("missing_day", "combined", "历史缺日，可能停牌或上市历史不足，不能猜测", trading_date)
                )
                continue
            merged = self._merge(left, right, issues)
            bars.append(merged)
            usable = all(merged.get(field).value is not None for field in request.fields)
            if merged.get(DailyField.TRADING).value is False:
                usable = False
                issues.append(
                    MarketIssue("suspended", "combined", "所需窗口含停牌，保留事实且不凑交易日", trading_date)
                )
            issues.extend(
                MarketIssue("missing_field", "combined", merged.get(field).reason or "缺字段", trading_date, field)
                for field in request.fields
                if merged.get(field).value is None
            )
            complete += int(usable)
        status = _status(complete, request.window)
        if calendar.status != ResultStatus.AVAILABLE and status == ResultStatus.AVAILABLE:
            status = ResultStatus.PARTIAL
        result = HistoryResult(request, cutoff, expected, tuple(bars), calendar, status, tuple(issues))
        self._histories[key] = result
        return result

    def _aligned(
        self, rows: tuple[DailyBar, ...], request: HistoryRequest, issues: list[MarketIssue]
    ) -> dict[date, DailyBar]:
        result: dict[date, DailyBar] = {}
        for bar in rows:
            if bar.security != request.security or not validate_bar(bar):
                issues.append(MarketIssue("invalid_record", "combined", "来源证券身份或记录非法", bar.trading_date))
                continue
            previous = result.get(bar.trading_date)
            result[bar.trading_date] = self._merge(previous, bar, issues) if previous else bar
        return result

    def close(self, deadline: Deadline) -> bool:
        """
        尝试两源关闭，共用截止时间；任一在途或失败都不报告整体关闭。
        """
        primary = self.primary.close(deadline)
        supplement = self.supplement.close(deadline)
        return primary and supplement
