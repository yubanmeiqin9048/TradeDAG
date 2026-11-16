"""
eltdx 3.3.5 日线、逐响应快照与盘口适配；未验证的逐股日期不推导。
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

from contracts.common import Clock, Deadline, Exchange, Security
from contracts.market import (
    BookLevel,
    CalendarDay,
    DailyBar,
    DailyField,
    FieldEvidence,
    FieldValue,
    MarketIssue,
    OrderBook,
    QuoteEvidence,
    QuoteField,
    QuoteValue,
)
from market.adapters.base import MomentResolver, SourceCalendar, SourceHistory, SourceMoment, SourceQuote
from market.adapters.resource import SerialResource
from market.validation import decimal_value, validate_bar


class EltdxAdapter:
    """
    注入已配置且未联网的 SDK client；装配须关闭主机探测，构造不连接。

    历史参考价由 BaoStock 补充；moments 默认无已验日期路径，构造不赋予现场验收。
    """

    source_id = "eltdx"

    def __init__(self, client: Any, clock: Clock, moments: MomentResolver | None = None) -> None:
        self.client = client
        self.clock = clock
        self.resource = SerialResource(clock)
        self.moments = moments

    def _quote_stamp(self, endpoint: str, security: Security, raw: Any) -> QuoteEvidence:
        moment = self.moments(endpoint, security, raw) if self.moments is not None else SourceMoment()
        return QuoteEvidence(
            self.source_id,
            moment.trading_date,
            moment.source_time,
            self.clock.now(),
            self.clock.monotonic(),
            uuid4().hex,
            "3.3.5",
            moment.date_basis,
            moment.phase,
            moment.opening_formed,
        )

    def _record(self, records: Any, security: Security) -> Any:
        matches = [
            raw for raw in records if raw.exchange == security.exchange.value.lower() and raw.code == security.code
        ]
        if len(matches) != 1:
            raise ValueError("逐证券响应缺失或重复")
        raw = matches[0]
        if raw.market_id != {Exchange.SH: 1, Exchange.SZ: 0, Exchange.BJ: 2}[security.exchange]:
            raise ValueError("逐证券市场身份冲突")
        return raw

    def _levels(self, levels: Any, depth: int) -> tuple[BookLevel, ...]:
        result: list[BookLevel] = []
        for rank, raw in enumerate(levels[:depth], 1):
            price, quantity = decimal_value(raw.price), decimal_value(raw.volume)
            if price is None or quantity is None or price < 0 or quantity < 0 or (price == 0) != (quantity == 0):
                raise ValueError("盘口档位数值非法")
            result.append(BookLevel(rank, price if price else None, quantity * 100, price == 0))
        return tuple(result)

    def _book(self, raw: Any, depth: int, evidence: QuoteEvidence) -> OrderBook:
        return OrderBook(depth, self._levels(raw.buy_levels, depth), self._levels(raw.sell_levels, depth), (evidence,))

    def _snapshot(self, security: Security, depth: int, deadline: Deadline) -> SourceQuote:
        raw = self._record(
            self.client.quotes.get_snapshots([f"{security.exchange.value.lower()}{security.code}"]), security
        )
        deadline.check(self.clock)
        stamp = self._quote_stamp("snapshot", security, raw)
        fields: list[QuoteValue] = []
        for field, value in (
            (QuoteField.LAST, raw.last_price),
            (QuoteField.OPEN, raw.open_price),
            (QuoteField.PRECLOSE, raw.pre_close_price),
            (QuoteField.HIGH, raw.high_price),
            (QuoteField.LOW, raw.low_price),
            (QuoteField.VOLUME, raw.total_hand),
            (QuoteField.AMOUNT, raw.amount),
        ):
            number = decimal_value(value)
            if number is not None and number < 0:
                raise ValueError("快照数值非法")
            if field in (QuoteField.VOLUME, QuoteField.AMOUNT):
                if number is not None and field == QuoteField.VOLUME:
                    number *= 100
            elif number == 0:
                number = None
            fields.append(QuoteValue(field, number, (stamp,)))
        book = None
        issues = ()
        if depth:
            try:
                book = self._book(raw, depth, stamp)
            except (ValueError, TypeError, AttributeError):
                issues = (MarketIssue("invalid_record", self.source_id, "快照盘口非法，价格字段独立保留"),)
        return SourceQuote(tuple(fields), book, issues)

    def quote(self, security: Security, depth: int, status: bool, deadline: Deadline) -> SourceQuote:
        """
        分别取得价格、深度和当前状态；后续失败保留已完成响应，所有调用共享总预算。
        """
        fields: tuple[QuoteValue, ...] = ()
        book = None
        issues: list[MarketIssue] = []
        try:
            snapshot = self.resource.run(lambda: self._snapshot(security, depth, deadline), deadline)
            fields, book = snapshot.fields, snapshot.book
            issues.extend(snapshot.issues)
        except Exception as error:  # noqa: BLE001 — SDK 边界脱敏，不能把失败当空行情。
            issues.append(
                MarketIssue(
                    "timeout" if isinstance(error, TimeoutError) else "source_failure",
                    self.source_id,
                    "逐证券快照未完成",
                )
            )
        if depth > 1:

            def read_depth() -> OrderBook:
                page = self.client.quotes.get_depth([f"{security.exchange.value.lower()}{security.code}"])
                deadline.check(self.clock)
                raw = self._record(page.records, security)
                return self._book(raw, depth, self._quote_stamp("depth", security, raw))

            try:
                book = self.resource.run(read_depth, deadline)
            except Exception as error:  # noqa: BLE001 — 保留原一档及其证据，不假装已取得五档。
                issues.append(
                    MarketIssue(
                        "timeout" if isinstance(error, TimeoutError) else "coverage",
                        self.source_id,
                        "独立深度未完成，保留已取得档位",
                    )
                )
        if status:

            def read_status() -> QuoteValue:
                raw = self._record(
                    self.client.quotes.legacy([f"{security.exchange.value.lower()}{security.code}"]), security
                )
                deadline.check(self.clock)
                if not isinstance(raw.trading_status_raw, int) or raw.trading_status_raw < 0:
                    raise ValueError("当前状态数值非法")
                stamp = self._quote_stamp("status", security, raw)
                return QuoteValue(QuoteField.TRADING, not bool(raw.trading_status_raw & 0x20), (stamp,))

            try:
                fields += (self.resource.run(read_status, deadline),)
            except Exception as error:  # noqa: BLE001 — 状态空响应不证明正常交易。
                issues.append(
                    MarketIssue(
                        "timeout" if isinstance(error, TimeoutError) else "source_failure",
                        self.source_id,
                        "逐证券当前状态未确认",
                    )
                )
        return SourceQuote(fields, book, tuple(issues))

    def _read(
        self, code: str, start: date, end: date, deadline: Deadline, progress: list[SourceHistory]
    ) -> SourceHistory:
        rows: list[DailyBar] = []
        issues: list[MarketIssue] = []
        offset = 0
        for _ in range(200):
            deadline.check(self.clock)
            page = self.client.bars.get(code, period="day", adjust="none", start=offset, count=800, all_pages=False)
            deadline.check(self.clock)
            stamp = FieldEvidence(self.source_id, start, self.clock.now(), self.clock.monotonic(), uuid4().hex, "3.3.5")
            if (
                page.exchange != code[:2]
                or page.code != code[2:]
                or page.adjust_mode != "none"
                or page.period_name != "day"
            ):
                issues.append(MarketIssue("invalid_record", self.source_id, "主来源身份或不复权日线口径非法"))
                return SourceHistory(tuple(rows), tuple(issues))
            if page.count != len(page.bars):
                raise ValueError("主来源分页数量非法")
            if not page.bars:
                return SourceHistory(tuple(rows), tuple(issues))
            dates: list[date] = []
            for raw in page.bars:
                trading_date = None
                try:
                    trading_date = raw.time.date()
                    dates.append(trading_date)
                    if not start <= trading_date <= end:
                        continue
                    fields: list[FieldValue] = []
                    for field, value in (
                        (DailyField.OPEN, raw.open),
                        (DailyField.HIGH, raw.high),
                        (DailyField.LOW, raw.low),
                        (DailyField.CLOSE, raw.close),
                        (DailyField.VOLUME, raw.volume_lots),
                        (DailyField.AMOUNT, raw.amount),
                    ):
                        number = decimal_value(value)
                        if number is not None and field == DailyField.VOLUME:
                            number *= Decimal(100)
                        fields.append(FieldValue(field, number, (replace(stamp, trading_date=trading_date),)))
                    security = Security(Exchange(code[:2].upper()), code[2:], True)
                    bar = DailyBar(security, trading_date, tuple(fields))
                    if not validate_bar(bar):
                        raise ValueError("主来源日线数值非法")
                    rows.append(bar)
                except (ValueError, TypeError, AttributeError):
                    issues.append(MarketIssue("invalid_record", self.source_id, "已丢弃非法主来源记录", trading_date))
            offset += page.count
            deadline.check(self.clock)
            progress.append(SourceHistory(tuple(rows), tuple(issues)))
            if dates and min(dates) <= start:
                return SourceHistory(tuple(rows), tuple(issues))
        issues.append(MarketIssue("coverage", self.source_id, "主来源分页达到上限，历史覆盖不足"))
        return SourceHistory(tuple(rows), tuple(issues))

    def history(self, security: Security, start: date, end: date, deadline: Deadline) -> SourceHistory:
        """
        手转股保留小数，不读取 volume_raw、amount_raw 或 last_close_price_milli。
        """
        code = f"{security.exchange.value.lower()}{security.code}"
        progress: list[SourceHistory] = []
        try:
            result = self.resource.run(lambda: self._read(code, start, end, deadline, progress), deadline)
            return replace(result, bars=tuple(replace(bar, security=security) for bar in result.bars))
        except Exception as error:  # noqa: BLE001 — SDK 边界统一脱敏，保留来源失败类别。
            code = "timeout" if isinstance(error, TimeoutError) else "source_failure"
            completed = progress[-1] if progress else SourceHistory()
            return SourceHistory(
                tuple(replace(bar, security=security) for bar in completed.bars),
                completed.issues + (MarketIssue(code, self.source_id, "主来源日线查询未完成"),),
            )

    def calendar(self, start: date, end: date, deadline: Deadline) -> SourceCalendar:
        """
        上证指数日线只提供存在证明；缺日绝不产生休市状态。
        """
        progress: list[SourceHistory] = []
        try:
            result = self.resource.run(lambda: self._read("sh000001", start, end, deadline, progress), deadline)
        except Exception as error:  # noqa: BLE001 — SDK 日历错误不能当作合法空响应。
            code = "timeout" if isinstance(error, TimeoutError) else "source_failure"
            completed = progress[-1] if progress else SourceHistory()
            result = replace(
                completed, issues=completed.issues + (MarketIssue(code, self.source_id, "指数日期查询未完成"),)
            )
        days = tuple(
            CalendarDay(
                bar.trading_date,
                True,
                tuple(
                    replace(item, date_basis="上证指数原生日期的交易存在证明，共用口径")
                    for item in bar.get(DailyField.CLOSE).evidence
                ),
            )
            for bar in result.bars
            if bar.get(DailyField.CLOSE).value is not None
        )
        return SourceCalendar(days, result.issues)

    def close(self, deadline: Deadline) -> bool:
        """
        关闭实际完成才返回真；SDK CloseTimeout 不被伪装成成功。
        """
        return self.resource.close(self.client.close, deadline)
