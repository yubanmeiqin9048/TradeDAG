"""
eltdx 3.3.5 日线分页与指数日期适配，不使用本页上一收盘冒充有效昨收。
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

from contracts.common import Clock, Deadline, Exchange, Security
from contracts.market import CalendarDay, DailyBar, DailyField, FieldEvidence, FieldValue, MarketIssue
from market.adapters.base import SourceCalendar, SourceHistory
from market.adapters.resource import SerialResource
from market.validation import decimal_value, validate_bar


class EltdxAdapter:
    """
    注入已配置且未联网的 SDK client；装配须关闭主机探测，构造不连接。

    本票仅消费 bars.get；历史参考价由 BaoStock 补充，未声称成交基准覆盖已验。
    """

    source_id = "eltdx"

    def __init__(self, client: Any, clock: Clock) -> None:
        self.client = client
        self.clock = clock
        self.resource = SerialResource(clock)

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
