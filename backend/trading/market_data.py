import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from threading import RLock
from typing import Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from trading.models import CalendarCache, HistoryCache, SourceState, TradingPause

SHANGHAI = ZoneInfo("Asia/Shanghai")
SOURCE = "BaoStock"
Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


class SourceError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class CalendarSession:
    day: date
    is_trading_day: bool


class CalendarSource(Protocol):
    def query_trade_dates(self, start: date, end: date) -> list[CalendarSession]: ...


@dataclass(frozen=True)
class CalendarResult:
    state: str
    sessions: tuple[CalendarSession, ...] = ()
    message: str = ""
    cached: bool = False


@dataclass(frozen=True)
class TradingDate:
    state: str
    day: date | None = None
    message: str = ""


class CalendarService:
    def __init__(
        self, engine: Engine, source: CalendarSource, *, clock: Clock = utc_now
    ) -> None:
        self.engine = engine
        self.source = source
        self.clock = clock
        self._lock = RLock()
        self._refreshed: set[tuple[date, date]] = set()
        self._refresh_day: date | None = None

    def today(self) -> date:
        return self.clock().astimezone(SHANGHAI).date()

    def calendar(
        self,
        start: date,
        end: date,
        *,
        refresh: bool = False,
        accept_changes: bool = False,
    ) -> CalendarResult:
        if end < start:
            raise ValueError("日历结束日期不能早于开始日期。")
        with self._lock, Session(self.engine) as session:
            today = self.today()
            if self._refresh_day != today:
                self._refreshed.clear()
                self._refresh_day = today
            now = self.clock()
            rows = list(
                session.scalars(
                    select(CalendarCache)
                    .where(
                        CalendarCache.day >= start.isoformat(),
                        CalendarCache.day <= end.isoformat(),
                    )
                    .order_by(CalendarCache.day)
                )
            )
            state = session.get(SourceState, "calendar")
            if state is None:
                state = SourceState(
                    name="calendar", message="日历尚未获取。", conflict=False
                )
                session.add(state)
            expected = {
                start + timedelta(days=i) for i in range((end - start).days + 1)
            }
            complete = {date.fromisoformat(row.day) for row in rows} == expected
            fresh = complete and all(
                timedelta(0)
                <= now - datetime.fromisoformat(row.fetched_at)
                <= timedelta(hours=24)
                for row in rows
            )
            if refresh or (start, end) not in self._refreshed or not fresh:
                state.last_attempt = now.isoformat()
                try:
                    received = self.source.query_trade_dates(start, end)
                    days = [item.day for item in received]
                    if len(days) != len(set(days)) or set(days) != expected:
                        raise SourceError(
                            "missing_dates", "日历响应为空或缺日，不能推定休市。"
                        )
                    old = {
                        date.fromisoformat(row.day): row.is_trading_day for row in rows
                    }
                    if not accept_changes and any(
                        item.day in old and old[item.day] != item.is_trading_day
                        for item in received
                    ):
                        state.conflict = True
                        session.merge(
                            TradingPause(
                                scope="calendar",
                                message="交易日期与缓存冲突，请核对来源覆盖后明确恢复。",
                                updated_at=now.isoformat(),
                            )
                        )
                        raise SourceError(
                            "date_conflict", "交易日期与缓存冲突，请核对后明确恢复。"
                        )
                    for item in received:
                        session.merge(
                            CalendarCache(
                                day=item.day.isoformat(),
                                is_trading_day=item.is_trading_day,
                                source=SOURCE,
                                fetched_at=now.isoformat(),
                            )
                        )
                    if accept_changes:
                        state.conflict = False
                    state.last_success = now.isoformat()
                    state.error_code = None
                    state.message = "日历所需日期完整。"
                    session.commit()
                    self._refreshed.add((start, end))
                    if state.conflict:
                        return CalendarResult(
                            "conflict", message="日期冲突尚未人工核对恢复。"
                        )
                    return CalendarResult(
                        "valid", tuple(sorted(received, key=lambda item: item.day))
                    )
                except SourceError as exc:
                    state.error_code = exc.code
                    state.message = str(exc)
                    session.commit()
            if state.conflict:
                return CalendarResult("conflict", message=state.message)
            if not complete:
                return CalendarResult("missing_dates", message=state.message)
            if not fresh:
                return CalendarResult(
                    "stale", message="日历缓存超过 24 小时或系统时间异常。"
                )
            return CalendarResult(
                "valid",
                tuple(
                    CalendarSession(date.fromisoformat(row.day), row.is_trading_day)
                    for row in rows
                ),
                state.message,
                cached=True,
            )

    def reconcile(self) -> CalendarResult:
        """
        明确核对时重新获取全部已有日历覆盖，允许采纳经核对的日期调整。
        """
        with Session(self.engine) as session:
            days = [
                date.fromisoformat(row.day)
                for row in session.scalars(select(CalendarCache))
            ]
        days.append(self.today())
        return self.calendar(min(days), max(days), refresh=True, accept_changes=True)

    def current_trading_date(self, day: date | None = None) -> TradingDate:
        day = day or self.today()
        result = self.calendar(day, day)
        if result.state != "valid":
            return TradingDate(result.state, message=result.message)
        if not result.sessions[0].is_trading_day:
            return TradingDate(
                "not_trading_day",
                message="当前北京时间日期为非交易日，不回退最近交易日下单。",
            )
        return TradingDate("valid", day)

    def history_window(self, count: int, as_of: date | None = None) -> "TradingWindow":
        if count <= 0:
            raise ValueError("历史窗口交易日数必须为正整数。")
        end = (as_of or self.today()) - timedelta(days=1)
        span = max(32, count * 2)
        while True:
            start = max(date(1990, 12, 19), end - timedelta(days=span))
            result = self.calendar(start, end)
            if result.state != "valid":
                return TradingWindow(result.state, message=result.message)
            days = tuple(item.day for item in result.sessions if item.is_trading_day)
            if len(days) >= count:
                return TradingWindow("valid", days[-count:])
            if start == date(1990, 12, 19):
                return TradingWindow(
                    "insufficient_history", message="交易日历历史不足。"
                )
            span *= 2

    def previous_trading_date(self, as_of: date | None = None) -> TradingDate:
        window = self.history_window(1, as_of)
        return TradingDate(
            window.state, window.days[-1] if window.days else None, window.message
        )

    def holding_days(
        self, filled_on: date | None, as_of: date | None = None
    ) -> "HoldingDays":
        end = as_of or self.today()
        if filled_on is None or filled_on > end:
            return HoldingDays(
                "unknown", message="成交日期未知或晚于判定日，持有交易日数未知。"
            )
        result = self.calendar(filled_on, end)
        if result.state != "valid":
            return HoldingDays(result.state, message=result.message)
        if not result.sessions[0].is_trading_day:
            return HoldingDays("unknown", message="成交日期未被确认为交易日。")
        return HoldingDays(
            "valid",
            sum(
                item.is_trading_day for item in result.sessions if item.day > filled_on
            ),
        )


@dataclass(frozen=True)
class TradingWindow:
    state: str
    days: tuple[date, ...] = ()
    message: str = ""


@dataclass(frozen=True)
class HoldingDays:
    state: str
    count: int | None = None
    message: str = ""


@dataclass(frozen=True)
class DailyBar:
    code: str
    day: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    preclose: Decimal
    volume: int
    amount: Decimal
    tradestatus: str
    fetched_at: datetime
    source: str = SOURCE


@dataclass(frozen=True)
class HistoryResult:
    state: str
    bars: tuple[DailyBar, ...] = ()
    message: str = ""
    missing_dates: tuple[date, ...] = ()
    units: dict[str, str] = field(
        default_factory=lambda: {"price": "元", "volume": "股", "amount": "元"}
    )


class HistorySource(Protocol):
    def query_history(
        self, code: str, start: date, end: date
    ) -> list[dict[str, str]]: ...


def parse_daily_bar(row: dict[str, str], code: str, fetched_at: datetime) -> DailyBar:
    try:
        if (
            row["code"] != code
            or row["adjustflag"] != "3"
            or row["tradestatus"] not in {"0", "1"}
        ):
            raise ValueError
        values = {
            name: Decimal(row[name])
            for name in ("open", "high", "low", "close", "preclose", "volume", "amount")
        }
        if any(not value.is_finite() or value < 0 for value in values.values()):
            raise ValueError
        if any(
            values[name] <= 0 for name in ("open", "high", "low", "close", "preclose")
        ):
            raise ValueError
        if values["high"] < max(
            values["open"], values["close"], values["low"]
        ) or values["low"] > min(values["open"], values["close"]):
            raise ValueError
        if values["volume"] != values["volume"].to_integral_value():
            raise ValueError
        if "pctChg" in row and row["tradestatus"] == "1":
            published = Decimal(row["pctChg"])
            calculated = (values["close"] / values["preclose"] - 1) * 100
            if not published.is_finite() or abs(calculated - published) > Decimal(
                "0.0001"
            ):
                raise ValueError
        return DailyBar(
            code,
            date.fromisoformat(row["date"]),
            values["open"],
            values["high"],
            values["low"],
            values["close"],
            values["preclose"],
            int(values["volume"]),
            values["amount"],
            row["tradestatus"],
            fetched_at,
        )
    except (ValueError, KeyError, InvalidOperation):
        raise SourceError(
            "invalid_data", "BaoStock 日线身份、复权值、交易状态或价格量额无效。"
        ) from None


class HistoryService:
    def __init__(
        self,
        engine: Engine,
        calendar: CalendarService,
        source: HistorySource,
        *,
        clock: Clock = utc_now,
    ) -> None:
        self.engine = engine
        self.calendar = calendar
        self.source = source
        self.clock = clock
        self._lock = RLock()

    def window(self, code: str, count: int, as_of: date | None = None) -> HistoryResult:
        window = self.calendar.history_window(count, as_of)
        if window.state != "valid":
            return HistoryResult(window.state, message=window.message)
        return self.for_dates(code, window.days)

    def for_dates(self, code: str, days: tuple[date, ...]) -> HistoryResult:
        if not re.fullmatch(r"(?:sh|sz|bj)\.\d{6}", code):
            raise ValueError("证券代码必须包含市场及六位代码。")
        if (
            not days
            or days != tuple(sorted(set(days)))
            or any(day >= self.calendar.today() for day in days)
        ):
            raise ValueError("历史日期必须升序、唯一且早于当前北京时间日期。")
        with self._lock, Session(self.engine) as session:
            rows = list(
                session.scalars(
                    select(HistoryCache)
                    .where(
                        HistoryCache.code == code,
                        HistoryCache.day.in_([day.isoformat() for day in days]),
                    )
                    .order_by(HistoryCache.day)
                )
            )
            missing = set(days) - {date.fromisoformat(row.day) for row in rows}
            state = session.get(SourceState, "history")
            if state is None:
                state = SourceState(
                    name="history", message="历史日线尚未获取。", conflict=False
                )
                session.add(state)
            if missing:
                now = self.clock()
                state.last_attempt = now.isoformat()
                try:
                    received = self.source.query_history(
                        code, min(missing), max(missing)
                    )
                    parsed = [parse_daily_bar(row, code, now) for row in received]
                    received_days = [bar.day for bar in parsed]
                    if received_days != sorted(set(received_days)) or any(
                        day < min(missing) or day > max(missing)
                        for day in received_days
                    ):
                        raise SourceError(
                            "invalid_data",
                            "BaoStock 日线日期重复、乱序或超出请求窗口。",
                        )
                    for raw, bar in zip(received, parsed, strict=True):
                        session.merge(
                            HistoryCache(
                                code=code,
                                day=bar.day.isoformat(),
                                payload=json.dumps(raw),
                                source=SOURCE,
                                fetched_at=now.isoformat(),
                            )
                        )
                    missing -= set(received_days)
                    state.error_code = "missing_dates" if missing else None
                    state.message = (
                        "历史不足或窗口缺日，不向前凑实际成交日。"
                        if missing
                        else "历史日线窗口已获取。"
                    )
                    if not missing:
                        state.last_success = now.isoformat()
                    session.commit()
                except SourceError as exc:
                    state.error_code = exc.code
                    state.message = str(exc)
                    session.commit()
                    return HistoryResult(
                        exc.code, message=str(exc), missing_dates=tuple(sorted(missing))
                    )
                rows = list(
                    session.scalars(
                        select(HistoryCache)
                        .where(
                            HistoryCache.code == code,
                            HistoryCache.day.in_([day.isoformat() for day in days]),
                        )
                        .order_by(HistoryCache.day)
                    )
                )
            bars = tuple(
                parse_daily_bar(
                    json.loads(row.payload),
                    code,
                    datetime.fromisoformat(row.fetched_at),
                )
                for row in rows
            )
            if missing:
                return HistoryResult(
                    "missing_dates", bars, state.message, tuple(sorted(missing))
                )
            if any(bar.tradestatus == "0" for bar in bars):
                return HistoryResult(
                    "suspended", bars, "窗口含停牌占位日线，相关因子不可计算。"
                )
            return HistoryResult("valid", bars)


class MarketDataSource(CalendarSource, HistorySource, Protocol):
    def close(self) -> None: ...


def market_data_status(engine: Engine, clock: Clock = utc_now) -> dict[str, object]:
    with Session(engine) as session:
        result: dict[str, object] = {}
        now = clock()
        for name, model in (("calendar", CalendarCache), ("history", HistoryCache)):
            rows = list(session.scalars(select(model)))
            state = session.get(SourceState, name)
            days = sorted({row.day for row in rows})
            fetched = sorted(row.fetched_at for row in rows)
            missing: list[str] = []
            if name == "calendar" and days:
                start, end = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
                missing = [
                    (start + timedelta(days=i)).isoformat()
                    for i in range((end - start).days + 1)
                    if (start + timedelta(days=i)).isoformat() not in days
                ]
            valid = bool(rows) and not missing
            current = "valid" if valid else "missing_dates"
            if (
                name == "calendar"
                and rows
                and any(
                    not timedelta(0)
                    <= now - datetime.fromisoformat(row.fetched_at)
                    <= timedelta(hours=24)
                    for row in rows
                )
            ):
                current = "stale"
            if state and state.conflict:
                current = "conflict"
            if state and state.error_code:
                if name == "calendar" and current == "valid":
                    current = "cached"
                elif current != "stale":
                    current = state.error_code if rows else "missing_dates"
            result[name] = {
                "state": current,
                "source": SOURCE,
                "cached_rows": len(rows),
                "coverage_start": days[0] if days else None,
                "coverage_end": days[-1] if days else None,
                "missing_dates": missing,
                "fetched_at": fetched[-1] if fetched else None,
                "last_attempt": state.last_attempt if state else None,
                "last_success": state.last_success if state else None,
                "error_code": state.error_code if state else None,
                "message": state.message if state else "来源尚未获取，等待后台刷新。",
            }
        result["acceptance"] = {
            "state": "unverified",
            "available": False,
            "message": (
                "真实来源覆盖、独立除权样例及北交所历史数据尚未验收，"
                "依赖这些能力的交易保持阻止。"
            ),
            "pending": [
                "真实日期及近期完整性",
                "独立现金分红、送转和配股样例",
                "北交所历史覆盖",
            ],
        }
        result["calendar_contract"] = (
            "BaoStock 合同为上交所日历；项目共用作 A 股日期依据，"
            "不代表三所独立覆盖承诺。"
        )
        result["units"] = {"price": "元", "volume": "股", "amount": "元"}
        return result
