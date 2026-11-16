"""
统一历史、日历、实时与固定开盘，保留逐项来源、已知冲突和不可变获取版本。
"""

from dataclasses import replace
from datetime import date, timedelta, timezone
from decimal import Decimal
from math import isfinite
from uuid import uuid4

from contracts.common import Clock, Deadline, Security, current_deadline
from contracts.errors import ContractViolation
from contracts.market import (
    CalendarDay,
    CalendarDayStatus,
    CalendarRequest,
    CalendarResult,
    DailyBar,
    DailyField,
    FieldEvidence,
    FieldValue,
    HistoryRequest,
    HistoryResult,
    InputEvidence,
    MarketCacheReader,
    MarketCacheWriter,
    MarketIssue,
    MarketSnapshot,
    OpeningRequest,
    OpeningResult,
    PhaseResolver,
    QuoteEvidence,
    QuoteField,
    QuoteRequest,
    QuoteResult,
    QuoteValue,
    ResultStatus,
)
from market.adapters.base import HistorySource, MarketSource, SourceQuote
from market.cache import MarketCache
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
    一个服务组合两源；阶段由规则能力注入，缺少阶段或日期证据时实时不可交易。

    历史缓存键包含请求字段、证券、窗口和截止日；refresh 发布新版本，不改旧输入。
    """

    def __init__(
        self,
        primary: MarketSource,
        supplement: HistorySource,
        clock: Clock,
        phases: PhaseResolver | None = None,
        *,
        cache_reader: MarketCacheReader | None = None,
        cache_writer: MarketCacheWriter | None = None,
    ) -> None:
        self.primary = primary
        self.supplement = supplement
        self.clock = clock
        self.phases = phases
        self._quotes: dict[QuoteRequest, SourceQuote] = {}
        self._openings: dict[OpeningRequest, OpeningResult] = {}
        self.cache = MarketCache(cache_reader, cache_writer)
        self._histories = self.cache.histories
        self._calendars = self.cache.calendars
        self._calendar_conflicts = self.cache.calendar_conflicts
        self._calendar_observed = self.cache.calendar_observed
        self._field_conflicts = self.cache.field_conflicts

    def _identity(self, security: Security) -> None:
        if (
            not security.confirmed
            or len(security.code) != 6
            or not security.code.isascii()
            or not security.code.isdigit()
        ):
            raise ValueError("行情请求证券身份未确认或代码非法")

    def _evidence_reason(
        self, evidence: tuple[QuoteEvidence, ...], security: Security, trading_date: date, *, fixed: bool = False
    ) -> str:
        if self._today() != trading_date:
            return "日期未确认：已跨本次北京时间交易日"
        if not evidence or any(item.trading_date != trading_date or not item.date_basis for item in evidence):
            return "日期未确认：逐证券日期推导待实际验证或不属于本次交易日"
        now, mono = self.clock.now(), self.clock.monotonic()
        for item in evidence:
            if item.fetched_at.utcoffset() is None or not isfinite(item.fetched_monotonic):
                return "获取时刻非法"
            wall_age, mono_age = (now - item.fetched_at).total_seconds(), mono - item.fetched_monotonic
            if wall_age < 0 or mono_age < 0:
                return "获取时刻来自未来"
            if item.source_time is not None and (
                item.source_time.utcoffset() is None
                or item.source_time > now
                or item.source_time.astimezone(_BEIJING).date() != trading_date
            ):
                return "源时刻来自未来或日期不一致"
            if fixed:
                continue
            source = item.source_time
            if source is None or source.utcoffset() is None:
                return "源时刻未确认"
            if source.astimezone(_BEIJING).date() != trading_date:
                return "源时刻日期不一致"
            if not all(0 <= age <= 5 for age in ((now - source).total_seconds(), wall_age, mono_age)):
                return "三路年龄过期或来自未来，须均在闭区间零至五秒"
            if (
                self.phases is None
                or item.phase is None
                or self.phases.phase(security, source) != item.phase
                or self.phases.phase(security, now) != item.phase
            ):
                return "交易阶段未确认或不一致"
        return ""

    def quote(self, request: QuoteRequest, deadline: Deadline, *, refresh: bool = False) -> QuoteResult:
        """
        对缓存和新响应执行同一三路年龄检查；不向 BaoStock 或候选来源回退实时报价。
        """
        self._identity(request.security)
        if not 0 <= request.depth <= 5 or not (request.fields or request.depth):
            raise ValueError("实时请求须有字段或零至五档盘口需求")
        raw = self._quotes.get(request)
        if refresh or raw is None:
            raw = self.primary.quote(request.security, request.depth, QuoteField.TRADING in request.fields, deadline)
            self._quotes[request] = raw
            self._observe_opening(OpeningRequest(request.security, request.trading_date), raw)
        issues = list(raw.issues)
        fields: list[QuoteValue] = []
        for item in raw.fields:
            reason = item.reason or self._evidence_reason(item.evidence, request.security, request.trading_date)
            if item.value is None:
                reason = item.reason or "缺字段或无有效价格"
            fields.append(replace(item, usable=not reason, reason=reason))
        for field in request.fields:
            item = next((item for item in fields if item.field == field), QuoteValue(field, None, reason="缺字段"))
            if not item.usable:
                issues.append(
                    MarketIssue("unusable_field", "combined", f"{field.value}：{item.reason}", request.trading_date)
                )
        book = raw.book
        if book is not None:
            reason = self._evidence_reason(book.evidence, request.security, request.trading_date)
            if book.missing_bids or book.missing_asks:
                reason = f"{reason}；盘口覆盖不足" if reason else "盘口覆盖不足"
            book = replace(book, usable=not reason, reason=reason)
        if request.depth and (book is None or not book.usable):
            issues.append(
                MarketIssue("coverage", "combined", book.reason if book else "未返回盘口", request.trading_date)
            )
        count = sum(any(item.field == field and item.usable for item in fields) for field in request.fields)
        count += int(bool(request.depth and book is not None and book.usable))
        return QuoteResult(
            request, tuple(fields), book, _status(count, len(request.fields) + bool(request.depth)), tuple(issues)
        )

    def _fixed_value(self, item: QuoteValue, request: OpeningRequest) -> QuoteValue:
        reason = item.reason or self._evidence_reason(item.evidence, request.security, request.trading_date, fixed=True)
        if not isinstance(item.value, Decimal) or not item.value.is_finite() or item.value <= 0:
            reason = item.reason or "缺少有效价格"
        if item.field == QuoteField.OPEN and not all(e.opening_formed for e in item.evidence):
            reason = "实际开盘尚未确认形成"
        return replace(item, usable=not reason, reason=reason)

    def _observe_opening(self, request: OpeningRequest, raw: SourceQuote) -> None:
        previous = self._openings.get(request)
        values = []
        issues = list(raw.issues)
        for field in (QuoteField.OPEN, QuoteField.PRECLOSE):
            incoming = next((x for x in raw.fields if x.field == field), QuoteValue(field, None))
            incoming = self._fixed_value(incoming, request)
            old = (previous.opening if field == QuoteField.OPEN else previous.preclose) if previous else None
            # 未确认日期的响应不能修订已有同日证据；已知冲突则持续保留。
            if old is not None and (old.observations or not incoming.usable):
                incoming = old
            elif old is not None and old.usable and incoming.usable:
                sources = {e.source_id for e in old.evidence}
                if sources != {e.source_id for e in incoming.evidence} and not self._opening_equivalent(old, incoming):
                    incoming = self._opening_conflict(old, incoming)
                    issues.append(MarketIssue("conflict", "combined", incoming.reason, request.trading_date))
            values.append(incoming)
        opening, preclose = values
        if previous is not None:
            issues.extend(issue for issue in previous.issues if issue.code == "conflict")
        unique_issues = tuple(dict.fromkeys(issues))
        percent = None
        if opening.usable and preclose.usable:
            assert isinstance(opening.value, Decimal) and isinstance(preclose.value, Decimal)
            percent = (opening.value / preclose.value - 1) * 100
        status = _status(int(opening.usable) + int(preclose.usable), 2)
        result = OpeningResult(request, opening, preclose, percent, uuid4().hex, status, unique_issues)
        if previous is not None and (previous.opening, previous.preclose, previous.issues) == (
            opening,
            preclose,
            unique_issues,
        ):
            result = previous
        self._openings[request] = result

    def _opening_equivalent(self, left: QuoteValue, right: QuoteValue) -> bool:
        def as_daily(item: QuoteValue) -> FieldValue:
            evidence = tuple(
                FieldEvidence(
                    e.source_id,
                    e.trading_date,
                    e.fetched_at,
                    e.fetched_monotonic,
                    e.version,
                    e.sdk_version,
                    quantum=e.quantum,
                    rounding=e.rounding,
                )
                for e in item.evidence
                if e.trading_date is not None
            )
            return FieldValue(DailyField(item.field.value), item.value, evidence)

        return equivalent(as_daily(left), as_daily(right))

    def _opening_conflict(self, left: QuoteValue, right: QuoteValue) -> QuoteValue:
        assert left.value is not None and right.value is not None
        return QuoteValue(
            left.field, None, left.evidence + right.evidence, False, "同日开盘字段来源冲突", (left.value, right.value)
        )

    def opening(self, request: OpeningRequest, deadline: Deadline, *, refresh: bool = False) -> OpeningResult:
        """
        实际开盘与同日有效昨收计算百分数；只补已发布同日字段，固定证据不套五秒。
        """
        self._identity(request.security)
        old = self._openings.get(request)
        if old is None or refresh:
            self.quote(
                QuoteRequest(request.security, request.trading_date, (QuoteField.OPEN, QuoteField.PRECLOSE)),
                deadline,
                refresh=refresh,
            )
            old = self._openings.get(request)
        if old is None:
            old = OpeningResult(
                request,
                QuoteValue(QuoteField.OPEN, None),
                QuoteValue(QuoteField.PRECLOSE, None),
                None,
                uuid4().hex,
                ResultStatus.UNAVAILABLE,
            )
        opening, preclose = self._fixed_value(old.opening, request), self._fixed_value(old.preclose, request)
        issues = list(old.issues)
        if refresh or not (opening.usable and preclose.usable):
            supplement = self.supplement.history(request.security, request.trading_date, request.trading_date, deadline)
            issues.extend(supplement.issues)
            for bar in supplement.bars:
                if (
                    bar.security != request.security
                    or bar.trading_date != request.trading_date
                    or not validate_bar(bar)
                ):
                    issues.append(
                        MarketIssue("invalid_record", self.supplement.source_id, "开盘补充记录身份、日期或数值非法")
                    )
                    continue
                for field in (DailyField.OPEN, DailyField.PRECLOSE):
                    value = bar.get(field)
                    evidence = tuple(
                        QuoteEvidence(
                            e.source_id,
                            e.trading_date,
                            e.source_time,
                            e.fetched_at,
                            e.fetched_monotonic,
                            e.version,
                            e.sdk_version,
                            e.date_basis,
                            opening_formed=True,
                            quantum=e.quantum,
                            rounding=e.rounding,
                        )
                        for e in value.evidence
                    )
                    incoming = self._fixed_value(QuoteValue(QuoteField(field.value), value.value, evidence), request)
                    if field == DailyField.OPEN and bar.get(DailyField.TRADING).value is not True:
                        incoming = replace(incoming, usable=False, reason="补充记录未确认已形成实际开盘")
                    current = opening if field == DailyField.OPEN else preclose
                    if current.observations:
                        continue
                    if incoming.usable:
                        if current.usable and not self._opening_equivalent(current, incoming):
                            current = self._opening_conflict(current, incoming)
                            issues.append(
                                MarketIssue("conflict", "combined", current.reason, request.trading_date, field)
                            )
                        elif current.usable:
                            current = replace(current, evidence=current.evidence + incoming.evidence)
                        elif not current.usable:
                            current = incoming
                    if field == DailyField.OPEN:
                        opening = current
                    else:
                        preclose = current
        percent = None
        if opening.usable and preclose.usable:
            assert isinstance(opening.value, Decimal) and isinstance(preclose.value, Decimal)
            percent = (opening.value / preclose.value - 1) * 100
        issues.extend(
            MarketIssue("opening_unavailable", "combined", item.reason or "缺字段", request.trading_date)
            for item in (opening, preclose)
            if not item.usable
        )
        result = OpeningResult(
            request,
            opening,
            preclose,
            percent,
            uuid4().hex,
            _status(int(opening.usable) + int(preclose.usable), 2),
            tuple(dict.fromkeys(issues)),
        )
        if (old.opening, old.preclose, old.issues) == (opening, preclose, result.issues):
            result = old
        self._openings[request] = result
        return result

    def is_trading_date(self, trading_date: date) -> bool:
        """
        最小核心合同沿用同一日历服务，绝不按星期或最近交易日推定。
        """
        from contracts.common import Exchange

        result = self.calendar(CalendarRequest(Exchange.SH, trading_date, trading_date), current_deadline(self.clock))
        return self._today() == trading_date and any(day.is_trading_day is True for day in result.days)

    def snapshot(self, security: Security, trading_date: date, deadline: Deadline | None = None) -> MarketSnapshot:
        """
        最小核心视图由统一实时及固定开盘结果投影；详细消费方使用相同结果及版本。
        """
        budget = deadline or current_deadline(self.clock)
        quote = self.quote(
            QuoteRequest(security, trading_date, (QuoteField.LAST, QuoteField.TRADING), 1), budget, refresh=True
        )
        opening = self.opening(OpeningRequest(security, trading_date), budget)
        quote = self.quote(quote.request, budget)
        book = quote.book
        ask = next((level.price for level in book.asks if level.rank == 1), None) if book else None
        valid = (
            quote.status == ResultStatus.AVAILABLE and quote.get(QuoteField.TRADING).value is True and ask is not None
        )
        inputs = tuple(e for item in quote.fields if item.field in quote.request.fields for e in item.evidence)
        inputs += book.evidence if book is not None else ()
        evidence = tuple(
            InputEvidence(e.source_id, trading_date, e.source_time, e.fetched_at, e.fetched_monotonic, e.version, True)
            for e in inputs
            if e.source_time is not None and valid
        )
        return MarketSnapshot(
            security,
            trading_date,
            ask,
            opening.percent,
            evidence,
            valid,
            "" if valid else "实时价格、盘口或当前状态证据不足",
            quote,
            opening,
        )

    def _today(self) -> date:
        return self.clock.now().astimezone(_BEIJING).date()

    def _fresh(self, result: CalendarResult, *, daily: bool) -> bool:
        evidence = [item for day in result.days for item in day.evidence]
        if not evidence:
            return False
        now = self.clock.now()
        monotonic = self.clock.monotonic()
        return all(
            item.fetched_at.utcoffset() is not None
            and isfinite(item.fetched_monotonic)
            and 0 <= (now - item.fetched_at).total_seconds() <= 86400
            and (item.version in self.cache.restored_versions or 0 <= monotonic - item.fetched_monotonic <= 86400)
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
                self._calendar_conflicts[trading_date] = CalendarDay(
                    trading_date, None, evidence, "日历来源冲突", CalendarDayStatus.CONFLICT
                )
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
        self.cache.put_calendar(result)
        return result

    def reconcile_calendars(
        self, requests: tuple[CalendarRequest, ...], deadline: Deadline
    ) -> tuple[CalendarResult, ...]:
        """
        全覆盖直接重取，不用旧缓存补缺；全部验证后才原子替换冲突。
        """
        results = []
        for request in requests:
            primary = self.primary.calendar(request.start, request.end, deadline)
            supplement = self.supplement.calendar(request.start, request.end, deadline)
            days = []
            for trading_date in _dates(request.start, request.end):
                observations = tuple(
                    day for day in (*primary.days, *supplement.days) if day.trading_date == trading_date
                )
                states = {day.is_trading_day for day in observations if day.is_trading_day is not None}
                evidence = tuple(item for day in observations for item in day.evidence)
                if (
                    len(states) != 1
                    or not evidence
                    or any(not 0 <= (self.clock.now() - item.fetched_at).total_seconds() <= 86400 for item in evidence)
                ):
                    raise ContractViolation("完整日历重取存在缺口、冲突或无效原始获取时间。")
                days.append(CalendarDay(trading_date, next(iter(states)), evidence))
            results.append(CalendarResult(request, tuple(days), ResultStatus.AVAILABLE))
        frozen = tuple(results)
        by_date: dict[date, bool] = {}
        for result in frozen:
            for day in result.days:
                assert day.is_trading_day is not None
                if day.trading_date in by_date and by_date[day.trading_date] != day.is_trading_day:
                    raise ContractViolation("重取的日历覆盖之间存在冲突。")
                by_date[day.trading_date] = day.is_trading_day
        if by_date.get(self._today()) is not True:
            raise ContractViolation("当前北京自然日未确认交易日，不能解除日历暂停。")
        if self.cache.writer is not None:
            self.cache.writer.reconcile_calendar_cache(frozen)
        for result in frozen:
            self._calendars[result.request] = result
            for day in result.days:
                self._calendar_conflicts.pop(day.trading_date, None)
                self._calendar_observed[day.trading_date] = day
        return frozen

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
            self.cache.put_history(result)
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
        self.cache.put_history(result)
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
