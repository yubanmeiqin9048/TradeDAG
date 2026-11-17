"""
BaoStock 0.9.4 不复权日线与显式上交所日历适配，全局会话串行。
"""

import socket
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import date, timedelta, timezone
from threading import Lock
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from contracts.common import Clock, Deadline, Security
from contracts.market import BaoStockQuota, CalendarDay, DailyBar, DailyField, FieldEvidence, FieldValue, MarketIssue
from market.adapters.base import SourceCalendar, SourceHistory
from market.adapters.resource import SerialResource
from market.validation import decimal_value, validate_bar

_SESSION_GATE = Lock()
_FIELDS = "date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus,pctChg,isST"
_BEIJING = timezone(timedelta(hours=8))


class _QuotaExhausted(RuntimeError):
    pass


class _QuotaMissing(RuntimeError):
    pass


class _QuotaRequired:
    def consume_baostock_quota(self, day: date, *, requests: int = 1) -> bool:
        raise _QuotaMissing("正式 BaoStock 请求必须注入持久额度")


class _DeadlineSocket(socket.socket):
    def __init__(self, family: int, kind: int, clock: Clock, deadline: Deadline) -> None:
        super().__init__(family, kind)
        self.clock = clock
        self.deadline = deadline

    def _limit(self) -> None:
        self.deadline.check(self.clock)
        self.settimeout(self.deadline.remaining(self.clock))

    def connect(self, address: Any) -> None:
        self._limit()
        super().connect(address)

    def send(self, data: Any, flags: int = 0) -> int:
        self._limit()
        return super().send(data, flags)

    def recv(self, bufsize: int, flags: int = 0) -> bytes:
        self._limit()
        data = super().recv(bufsize, flags)
        if not data:
            raise ConnectionError("BaoStock 连接已关闭，响应未完整接收。")
        return data


class BaoStockAdapter:
    """
    显式注入 SDK；构造不登录，start 才登录，离线夹具可直接提供已就绪会话。

    cleanup 用于装配提供全局 socket 的确定释放，避免 SDK logout 空响应早退泄漏。
    正式 SDK 装配必须注入持久额度；未注入的离线 SDK 替身仅保实例内每日计数。
    """

    source_id = "baostock"

    def __init__(
        self, sdk: Any, clock: Clock, cleanup: Callable[[], None] | None = None, *, quota: BaoStockQuota | None = None
    ) -> None:
        self.sdk = sdk
        self.clock = clock
        self.cleanup = cleanup
        self.quota = quota
        self._requests: dict[date, int] = {}
        self.resource = SerialResource(clock, _SESSION_GATE)
        self._socket_util: Any = None
        self._sdk_context: Any = None
        self._logged_in = False

    @classmethod
    def from_sdk(cls, clock: Clock, *, quota: BaoStockQuota | None = None) -> "BaoStockAdapter":
        """
        绑定正式 SDK 与退出清理；未注入持久额度可构造，但不能放行请求。
        """
        import baostock
        from baostock.common import context
        from baostock.util import socketutil

        def cleanup() -> None:
            connection = getattr(context, "default_socket", None)
            if connection is not None:
                connection.close()
                setattr(context, "default_socket", None)  # noqa: B010 — SDK 动态全局属性没有静态声明。

        adapter = cls(baostock, clock, cleanup, quota=quota if quota is not None else _QuotaRequired())
        adapter._socket_util = socketutil
        adapter._sdk_context = context
        return adapter

    def _sdk_call[T](self, work: Callable[[], T], deadline: Deadline, *, ensure_login: bool = True) -> T:
        if self._socket_util is None:
            return work()
        connection = getattr(self._sdk_context, "default_socket", None)
        if isinstance(connection, _DeadlineSocket):
            connection.deadline = deadline
        original = self._socket_util.socket
        # 只替换 BaoStock 模块的工厂；调用由全局会话锁保护，不修改 Python 全局 socket。
        self._socket_util.socket = SimpleNamespace(
            AF_INET=socket.AF_INET,
            SOCK_STREAM=socket.SOCK_STREAM,
            socket=lambda family, kind: _DeadlineSocket(family, kind, self.clock, deadline),
        )
        try:
            if ensure_login and not self._logged_in:
                self._login(deadline)
            return work()
        finally:
            self._socket_util.socket = original

    def _login(self, deadline: Deadline) -> None:
        self._consume(deadline)
        if self.sdk.login().error_code != "0":
            raise RuntimeError("补充来源登录失败")
        self._logged_in = True

    def _consume(self, deadline: Deadline) -> None:
        deadline.check(self.clock)
        day = self.clock.now().astimezone(_BEIJING).date()
        if self.quota is not None:
            allowed = self.quota.consume_baostock_quota(day)
        else:
            used = self._requests.get(day, 0)
            allowed = used < 50000
            if allowed:
                self._requests[day] = used + 1
        if not allowed:
            raise _QuotaExhausted("BaoStock 今日五万次请求额度已耗尽")
        deadline.check(self.clock)

    def start(self, deadline: Deadline) -> None:
        """
        显式登录；超时仍由资源托管实际在途工作，异常信息不回显 SDK 凭据。
        """

        def login() -> None:
            self._login(deadline)

        try:
            self.resource.run(lambda: self._sdk_call(login, deadline, ensure_login=False), deadline)
        except TimeoutError:
            raise TimeoutError("补充来源登录超时，资源仍在途") from None
        except _QuotaExhausted:
            raise RuntimeError("BaoStock 今日五万次请求额度已耗尽，登录未放行") from None
        except _QuotaMissing:
            raise RuntimeError("正式 BaoStock 登录未放行，请注入持久额度") from None
        except Exception:  # noqa: BLE001 — SDK 边界统一脱敏，不暴露服务端错误及凭据。
            raise RuntimeError("补充来源登录失败") from None

    def _rows(self, result: Any, deadline: Deadline) -> Iterator[dict[str, str]]:
        if result is None or result.error_code != "0":
            raise ValueError("补充来源响应失败")
        fields = tuple(result.fields)
        if len(set(fields)) != len(fields):
            raise ValueError("补充来源字段重复")
        while True:
            deadline.check(self.clock)
            data = getattr(result, "data", ())
            paging = len(data) == 2000 and getattr(result, "cur_row_num", 0) >= 2000
            page = getattr(result, "cur_page_num", None)
            if paging:
                self._consume(deadline)
            more = result.next()
            deadline.check(self.clock)
            if result.error_code != "0":
                raise ValueError("补充来源分页失败")
            # SDK 的 None/EOF 会保留成功码并返回 False，只有页码推进才证明收到后页。
            if paging and (page is None or int(result.cur_page_num) != int(page) + 1):
                raise ValueError("补充来源后页响应未确认，不能视为完整")
            if more is None:
                raise ValueError("补充来源分页终止未确认")
            if not more:
                return
            values = result.get_row_data()
            if len(values) != len(fields):
                raise ValueError("补充来源字段长度非法")
            yield dict(zip(fields, values, strict=True))

    def _stamp(self, trading_date: date, version: str) -> FieldEvidence:
        return FieldEvidence(self.source_id, trading_date, self.clock.now(), self.clock.monotonic(), version, "0.9.4")

    def _history(self, security: Security, start: date, end: date, deadline: Deadline) -> SourceHistory:
        code = f"{security.exchange.value.lower()}.{security.code}"
        self._consume(deadline)
        result = self.sdk.query_history_k_data_plus(
            code, _FIELDS, start_date=start.isoformat(), end_date=end.isoformat(), frequency="d", adjustflag="3"
        )
        bars: list[DailyBar] = []
        issues: list[MarketIssue] = []
        version = uuid4().hex
        for raw in self._rows(result, deadline):
            trading_date = None
            try:
                trading_date = date.fromisoformat(raw["date"])
                if raw["code"] != code or raw["adjustflag"] != "3" or not start <= trading_date <= end:
                    raise ValueError("补充来源身份日期或口径非法")
                stamp = self._stamp(trading_date, version)
                fields: list[FieldValue] = []
                for field, key in (
                    (DailyField.OPEN, "open"),
                    (DailyField.HIGH, "high"),
                    (DailyField.LOW, "low"),
                    (DailyField.CLOSE, "close"),
                    (DailyField.PRECLOSE, "preclose"),
                    (DailyField.VOLUME, "volume"),
                    (DailyField.AMOUNT, "amount"),
                    (DailyField.CHANGE_PCT, "pctChg"),
                ):
                    fields.append(FieldValue(field, decimal_value(raw.get(key)), (stamp,)))
                for field, key in ((DailyField.TRADING, "tradestatus"), (DailyField.IS_ST, "isST")):
                    value = raw.get(key, "")
                    if value not in ("", "0", "1"):
                        raise ValueError("补充来源状态非法")
                    fields.append(FieldValue(field, None if value == "" else value == "1", (stamp,)))
                bar = DailyBar(security, trading_date, tuple(fields))
                if not validate_bar(bar):
                    raise ValueError("补充来源日线内部不一致")
                bars.append(bar)
            except (KeyError, ValueError, TypeError):
                issues.append(MarketIssue("invalid_record", self.source_id, "已丢弃非法补充来源记录", trading_date))
        return SourceHistory(tuple(bars), tuple(issues))

    def history(self, security: Security, start: date, end: date, deadline: Deadline) -> SourceHistory:
        """
        逐行读取并检查分页错误；不调用依赖已移除 pandas.append 的 get_data。
        """
        if security.exchange.value == "BJ":
            return SourceHistory(issues=(MarketIssue("unsupported", self.source_id, "北交所日线支持未确认"),))
        try:
            return self.resource.run(
                lambda: self._sdk_call(lambda: self._history(security, start, end, deadline), deadline), deadline
            )
        except Exception as error:  # noqa: BLE001 — SDK 异常类型不封闭，边界保留失败而非回显原文。
            code = (
                "quota_exhausted"
                if isinstance(error, _QuotaExhausted)
                else "timeout"
                if isinstance(error, TimeoutError)
                else "source_failure"
            )
            reason = "BaoStock 今日五万次请求额度已耗尽" if code == "quota_exhausted" else "补充来源日线查询未完成"
            return SourceHistory(issues=(MarketIssue(code, self.source_id, reason),))

    def calendar(self, start: date, end: date, deadline: Deadline) -> SourceCalendar:
        """
        只接受返回的显式自然日状态；1990 年至当年的文档范围不冒充实际覆盖。
        """

        def query() -> SourceCalendar:
            self._consume(deadline)
            result = self.sdk.query_trade_dates(start_date=start.isoformat(), end_date=end.isoformat())
            days: list[CalendarDay] = []
            issues: list[MarketIssue] = []
            version = uuid4().hex
            for raw in self._rows(result, deadline):
                trading_date = None
                try:
                    trading_date = date.fromisoformat(raw["calendar_date"])
                    state = raw["is_trading_day"]
                    if not start <= trading_date <= end or state not in ("0", "1"):
                        raise ValueError("日历日期或状态非法")
                    stamp = replace(self._stamp(trading_date, version), date_basis="上交所显式自然日记录，共用口径")
                    days.append(CalendarDay(trading_date, state == "1", (stamp,)))
                except (KeyError, ValueError, TypeError):
                    issues.append(
                        MarketIssue("invalid_record", self.source_id, "日历记录非法，日期未确认", trading_date)
                    )
            return SourceCalendar(tuple(days), tuple(issues))

        try:
            return self.resource.run(lambda: self._sdk_call(query, deadline), deadline)
        except Exception as error:  # noqa: BLE001 — 同上，显式日历失败不能伪装为休市。
            code = (
                "quota_exhausted"
                if isinstance(error, _QuotaExhausted)
                else "timeout"
                if isinstance(error, TimeoutError)
                else "source_failure"
            )
            reason = "BaoStock 今日五万次请求额度已耗尽" if code == "quota_exhausted" else "显式日历查询未完成"
            return SourceCalendar(issues=(MarketIssue(code, self.source_id, reason),))

    def close(self, deadline: Deadline) -> bool:
        """
        登出后确定释放全局 socket；仍在途或 SDK 关闭失败均返回假。
        """

        def finish() -> None:
            try:
                self.sdk.logout()
            finally:
                if self.cleanup is not None:
                    self.cleanup()

        return self.resource.close(lambda: self._sdk_call(finish, deadline, ensure_login=False), deadline)
