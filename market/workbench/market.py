"""
工作台 eltdx 单源适配器。调用方注入配置好的同步客户端，不启动连接或终端。
"""

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from eltdx.exceptions import EltdxError

from contracts.common import Clock
from contracts.workbench.common import Problem, Rejected, Security
from contracts.workbench.data import BookLevel, History, InputSpec, Quote, SecurityFacts

from .calendar import XshgCalendar
from .history import SeriesReader
from .requests import Budget, RequestSlot
from .sources import BEIJING
from .values import Cache, check_identity, fresh, number, stamp, symbol


def _one(records: Any, security: Security) -> Any:
    if len(records) != 1:
        raise ValueError("单证券响应缺失或重复。")
    check_identity(records[0], security)
    return records[0]


def _levels(rows: Any) -> tuple[BookLevel, ...]:
    if len(rows) > 5:
        raise ValueError("盘口超出五档。")
    result = []
    for rank, row in enumerate(rows, 1):
        price = number(row.price, price=True)
        lots = number(row.volume)
        if not price and not lots:
            continue
        if not price or not lots:
            raise ValueError("档位价量不完整。")
        result.append(BookLevel(rank, price, lots * 100))
    return tuple(result)


type Prices = tuple[Decimal | None, Decimal | None]


class EltdxMarket(XshgCalendar):
    """
    只对指定候选或持仓读取行情；同一实例的所有 SDK 调用共用一个实际槽。
    """

    def __init__(self, clock: Clock, *, client: Any) -> None:
        self.clock = clock
        self._client = client
        self._slot = RequestSlot(clock)
        self.quote_issues: tuple[Problem, ...] = ()
        self._history = SeriesReader(client, clock)
        self._metadata = Cache[tuple[Security, date], tuple[str | None, bool | None]]()
        self._facts = Cache[Security, SecurityFacts]()
        self._quotes = Cache[Security, Quote]()
        self._fixed = Cache[tuple[Security, date], Prices]()
        self._limits = Cache[tuple[Security, date], Prices]()

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
        previous_close: bool = False,
    ) -> History:
        """
        读取实际窗口；refresh 强制重新固定全部所需记录，不改变已交付输入。
        """

        def collect(budget: Budget) -> History:
            history = self._history.collect(security, spec, as_of, refresh, budget)
            return self._history.with_references(history, budget) if previous_close else history

        return self._slot.run(deadline, collect)

    def _security_info(self, security: Security, day: date, budget: Budget) -> tuple[str | None, bool | None]:
        key = (security, day)
        cached = self._metadata.get(key)
        if cached is not None:
            return cached
        offset = 0
        while offset <= 65535:
            rows = budget.read(
                lambda start=offset: self._client.codes.list(security.market.lower(), start=start, limit=1600)
            )
            if not isinstance(rows, (list, tuple)) or len(rows) > 1600:
                raise ValueError("证券表分页无效。")
            matches = [r for r in rows if r.code == security.code]
            if matches:
                row = _one(matches, security)
                name = row.name.strip() if row.name else None
                category = getattr(row, "category", None)
                result = (name or None, category == "a_share" if category and category != "unknown" else None)
                break
            if not rows:
                result = (None, None)
                break
            offset += len(rows)
        else:
            raise ValueError("证券表超出可寻址范围。")
        self._metadata.put(key, result)
        return result

    def facts(self, security: Security, deadline: datetime) -> SecurityFacts:
        """
        名称及分类当日复用，停牌位按单股读取；缺记录不能证明正常或非 ST。
        """
        code = symbol(security)

        def collect(budget: Budget) -> SecurityFacts:
            cached = self._facts.get(security)
            if cached and fresh(self.clock, cached.stamp):
                return cached
            day = self.clock.now().astimezone(BEIJING).date()
            name, ordinary = self._security_info(security, day, budget)
            rows = budget.read(lambda: self._client.quotes.legacy([code]))
            raw = _one(rows, security) if rows else None
            bits = getattr(raw, "trading_status_raw", None)
            if bits is not None and (type(bits) is not int or bits < 0):
                raise ValueError("停牌位无效。")
            evidence = stamp(self.clock, getattr(raw, "source_time", None))
            if evidence.trading_date != day:
                raise Rejected(Problem("expired", "辅助事实已跨日。"))
            st = name.upper().startswith(("ST", "*ST", "SST", "S*ST")) if name else None
            result = SecurityFacts(
                security, evidence, name, ordinary, st, bool(bits & 0x20) if bits is not None else None
            )
            self._facts.put(security, result)
            return result

        return self._slot.run(deadline, collect)

    def _price_limits(self, security: Security, budget: Budget) -> Prices:
        key = (security, self.clock.now().astimezone(BEIJING).date())
        cached = self._limits.get(key)
        if cached is not None:
            return cached
        start = 0
        while start <= 65535:
            page = budget.read(lambda offset=start: self._client.limits.special(start_index=offset))
            if page.start_index != start or page.count != len(page.records):
                raise ValueError("涨跌停分页不完整。")
            matches = [r for r in page.records if (r.exchange, r.code) == (security.market.lower(), security.code)]
            if matches:
                row = _one(matches, security)
                # 原生限制表为 float32，沪深普通股票的价格步长为一分。
                result = tuple(
                    p.quantize(Decimal("0.01")) if p else None
                    for p in (number(row.limit_up_price, price=True), number(row.limit_down_price, price=True))
                )
                prices = (result[0], result[1])
                break
            if not page.count:
                prices = (None, None)
                break
            start += page.count
        else:
            raise ValueError("涨跌停表超出可寻址范围。")
        self._limits.put(key, prices)
        return prices

    def quote(self, security: Security, deadline: datetime) -> Quote:
        """
        快照及五档分别留据，均未超过五秒才可复用；实际开盘与昨收按当日固定。
        """
        code = symbol(security)

        def collect(budget: Budget) -> Quote:
            cached = self._quotes.get(security)
            if (
                cached
                and cached.book_stamp
                and fresh(self.clock, cached.stamp)
                and fresh(self.clock, cached.book_stamp)
            ):
                return cached
            issues: list[Problem] = []
            day = self.clock.now().astimezone(BEIJING).date()
            try:
                upper, lower = self._price_limits(security, budget)
            except (Rejected, EltdxError, TypeError, ValueError, AttributeError, ArithmeticError):
                budget.remaining()
                upper, lower = None, None
                issues.append(Problem("read_failed", "涨跌停参考表读取失败。", subject=security, field="limits"))
            raw = _one(budget.read(lambda: self._client.quotes.get_snapshots([code])), security)
            evidence = stamp(self.clock, getattr(raw, "source_time", None))
            key = (security, evidence.trading_date)
            opening, previous = self._fixed.get(key) or (None, None)
            if day != evidence.trading_date:
                raise Rejected(Problem("expired", "报价已跨日。", subject=security))
            actual_open = number(getattr(raw, "open_price", None), price=True)
            reference = number(getattr(raw, "pre_close_price", None), price=True)
            if evidence.received_at.astimezone(BEIJING).time() >= time(9, 25):
                opening = opening or actual_open
            previous = previous or reference
            last = number(getattr(raw, "last_price", None), price=True)
            pct = (last / previous - 1) * 100 if previous and last else None
            try:
                page = budget.read(lambda: self._client.quotes.get_depth([code]))
                depth = _one(page.records, security)
                book = stamp(self.clock, getattr(depth, "source_time", None))
                bids, asks = _levels(depth.buy_levels), _levels(depth.sell_levels)
            except (Rejected, EltdxError, TypeError, ValueError, AttributeError, ArithmeticError):
                budget.remaining()
                bids, asks, book = (), (), None
                issues.append(Problem("read_failed", "五档盘口不可用。", subject=security, field="book"))
            result = Quote(security, evidence, last, opening, previous, pct, upper, lower, bids, asks, book)
            if not fresh(self.clock, evidence):
                raise Rejected(Problem("expired", "本次读取的报价在盘口返回前已过期。", subject=security))
            self.quote_issues = tuple(issues)
            self._fixed.put(key, (opening, previous))
            self._quotes.put(security, result)
            return result

        return self._slot.run(deadline, collect)

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回最近完成的读取时间和结果，未读取时为未知。
        """
        return self._slot.observation

    def drain(self) -> None:
        """
        关闭 SDK 之前等候仍在执行的原生读取。
        """
        self._slot.drain()
