"""
工作台 eltdx 单源适配器。调用方注入配置好的同步客户端，不启动连接或终端。
"""

from dataclasses import replace
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from eltdx.exceptions import EltdxError

from contracts.common import Clock, Problem, Rejected, Security
from contracts.data import BookLevel, History, InputSpec, Quote, SecurityFacts

from .calendar import XshgCalendar
from .history import SeriesReader
from .requests import Budget, RequestSlot
from .sources import BEIJING
from .values import Cache, check_identity, fresh, number, stamp, symbol


def _one(records: Any, security: Security) -> Any:
    if len(records) == 0:
        raise Rejected(Problem("missing_input", "来源未返回该证券的数据。", subject=security))
    if len(records) != 1:
        raise ValueError("单证券响应重复。")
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

_CENT = Decimal("0.01")


def _cents(value: Decimal) -> Decimal:
    return value.quantize(_CENT, ROUND_HALF_UP)


def _derived(security: Security, name: str | None, ordinary: bool | None, previous: Decimal | None) -> Prices:
    """
    普通 A 股按交易所昨收参考价与板块幅度计算，ST 同板块幅度；新股、未股改或名称未知不推算。
    名称含“退”的证券全程不推算，不区分退市整理首日与后续日期；名称筛查不保证识别所有特殊交易日。
    仅使用已有证券目录与快照，不读取特殊品种涨跌停表。
    """
    label = (name or "").strip().upper()
    risk = label.startswith(("ST", "*ST"))
    if (
        previous is None
        or ordinary is not True
        or not label
        or "退" in label
        or (not risk and label.startswith(("N", "C", "S")))
    ):
        return None, None
    ratio = Decimal(20 if security.code.startswith(("688", "300", "301")) else 10)
    return _cents(previous * (100 + ratio) / 100), _cents(previous * (100 - ratio) / 100)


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
        self._directory = Cache[tuple[str, date], dict[str, list[Any]]](capacity=4)
        self._facts = Cache[Security, SecurityFacts]()
        self._financial_facts = Cache[Security, SecurityFacts]()
        self._quotes = Cache[Security, Quote]()
        self._fixed = Cache[tuple[Security, date], Prices]()

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
    ) -> History:
        """
        读取实际窗口；refresh 强制重新固定全部所需记录，不改变已交付输入。
        """

        def collect(budget: Budget) -> History:
            return self._history.collect(security, spec, as_of, refresh, budget)

        return self._slot.run(deadline, collect)

    def _codes(self, market: str, day: date, budget: Budget) -> dict[str, list[Any]]:
        """
        证券表按市场整表读取、当日复用；读到空页才算完整，中途失败不留下残表。
        """
        key = (market, day)
        cached = self._directory.get(key)
        if cached is not None:
            return cached
        rows: dict[str, list[Any]] = {}
        offset = 0
        while offset <= 65535:
            page = budget.read(lambda start=offset: self._client.codes.list(market.lower(), start=start, limit=1600))
            if not isinstance(page, (list, tuple)) or len(page) > 1600:
                raise ValueError("证券表分页无效。")
            if not page:
                break
            for row in page:
                rows.setdefault(row.code, []).append(row)
            offset += len(page)
        else:
            raise ValueError("证券表超出可寻址范围。")
        self._directory.put(key, rows)
        return rows

    def _security_info(self, security: Security, day: date, budget: Budget) -> tuple[str | None, bool | None]:
        matches = self._codes(security.market, day, budget).get(security.code)
        if not matches:
            return None, None
        row = _one(matches, security)
        name = row.name.strip() if row.name else None
        category = getattr(row, "category", None)
        return name or None, category == "a_share" if category and category != "unknown" else None

    def cached_name(self, security: Security) -> str | None:
        """
        从当日已缓存在内存的证券表或辅助事实里读取名称，不发起网络请求。
        """
        day = self.clock.now().astimezone(BEIJING).date()
        rows = self._directory.get((security.market, day))
        if rows:
            matches = rows.get(security.code)
            if matches and len(matches) == 1:
                name = getattr(matches[0], "name", None)
                if isinstance(name, str) and name.strip():
                    return name.strip()
        cached = self._facts.get(security)
        if cached and cached.name:
            return cached.name
        return None

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        """
        名称及分类当日复用，停牌位按单股读取；financial 按需附加股本（股）。
        财务事实当日缓存，缺记录或未知字段不补零；失败保留原有中文脱敏错误语义。
        """
        code = symbol(security)

        def collect(budget: Budget) -> SecurityFacts:
            cached = self._facts.get(security)
            if not financial and cached and fresh(self.clock, cached.stamp):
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
            if financial:
                prior = self._financial_facts.get(security)
                if prior is None or prior.finance_stamp is None or prior.finance_stamp.trading_date != day:
                    page = budget.read(lambda: self._client.corporate.finance_batch([code]))
                    finance = _one(page.records, security)
                    prior = replace(
                        result,
                        circulating_shares=number(finance.circulating_shares, price=True),
                        total_shares=number(finance.total_shares, price=True),
                        finance_stamp=stamp(self.clock),
                    )
                    if prior.finance_stamp is None or prior.finance_stamp.trading_date != day:
                        raise Rejected(Problem("expired", "财务事实已跨日。"))
                    self._financial_facts.put(security, prior)
                result = replace(
                    prior, stamp=result.stamp, name=name, ordinary_a_share=ordinary, st=st, suspended=result.suspended
                )
            self._facts.put(security, result)
            return result

        return self._slot.run(deadline, collect)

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
                self.quote_issues = cached.problems
                return cached
            issues: list[Problem] = []
            day = self.clock.now().astimezone(BEIJING).date()
            # 目录分页先于快照，避免冷缓存加载消耗报价的五秒有效期。
            try:
                name, ordinary = self._security_info(security, day, budget)
            except (Rejected, EltdxError, TypeError, ValueError, AttributeError, ArithmeticError):
                budget.remaining()
                name, ordinary = None, None
                issues.extend(
                    Problem("read_failed", "涨跌停边界读取失败。", subject=security, field=field)
                    for field in ("upper_limit", "lower_limit")
                )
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
                upper, lower = _derived(security, name, ordinary, previous)
            except (Rejected, EltdxError, TypeError, ValueError, AttributeError, ArithmeticError):
                budget.remaining()
                upper, lower = None, None
                issues.extend(
                    Problem("read_failed", "涨跌停边界读取失败。", subject=security, field=field)
                    for field in ("upper_limit", "lower_limit")
                )
            try:
                page = budget.read(lambda: self._client.quotes.get_depth([code]))
                depth = _one(page.records, security)
                book = stamp(self.clock, getattr(depth, "source_time", None))
                bids, asks = _levels(depth.buy_levels), _levels(depth.sell_levels)
            except (Rejected, EltdxError, TypeError, ValueError, AttributeError, ArithmeticError):
                budget.remaining()
                bids, asks, book = (), (), None
                issues.extend(
                    Problem("read_failed", "五档盘口不可用。", subject=security, field=field)
                    for field in ("bids", "asks")
                )
            lots = number(getattr(raw, "total_hand", None))
            result = Quote(
                security,
                evidence,
                last,
                opening,
                previous,
                pct,
                upper,
                lower,
                bids,
                asks,
                book,
                high=number(getattr(raw, "high_price", None), price=True),
                low=number(getattr(raw, "low_price", None), price=True),
                volume_shares=lots * 100 if lots is not None else None,
                amount=number(getattr(raw, "amount", None)),
                problems=tuple(issues),
            )
            if not fresh(self.clock, evidence):
                raise Rejected(Problem("expired", "本次读取的报价在盘口返回前已过期。", subject=security))
            self.quote_issues = result.problems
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
