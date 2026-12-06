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

_FINANCE_FIELDS = {"circulating_shares", "total_shares"}


def _indexed(records: Any) -> dict[Security, Any]:
    return {Security(raw.exchange.upper(), raw.code): raw for raw in records}


def _missing(security: Security) -> Problem:
    return Problem("missing_input", "来源未返回该证券的数据。", subject=security)


def _one(records: Any, security: Security) -> Any:
    if len(records) == 0:
        raise Rejected(Problem("missing_input", "来源未返回该证券的数据。", subject=security))
    check_identity(records[0], security)
    return records[0]


def _levels(rows: Any) -> tuple[BookLevel, ...]:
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
        self._history = SeriesReader(client, clock)
        self._directory = Cache[tuple[str, date], dict[str, list[Any]]](capacity=4)
        self._facts = Cache[Security, SecurityFacts]()
        self._financial_facts = Cache[Security, SecurityFacts](2048)
        self._quotes = Cache[Security, Quote]()
        self._factor_quotes = Cache[tuple[Security, bool], Quote](2048)
        self._named_facts = Cache[Security, SecurityFacts](2048)
        self._fixed = Cache[tuple[Security, date], Prices]()

    def _ensure_deadline(self, deadline: datetime) -> None:
        if deadline <= self.clock.now():
            raise Rejected(Problem("timeout", "数据读取已截止。"))

    def _cached_quotes(
        self, securities: tuple[Security, ...], limits: bool
    ) -> tuple[dict[Security, Quote | Problem], list[Security]]:
        result: dict[Security, Quote | Problem] = {}
        needed: list[Security] = []
        for security in securities:
            cached = self._quotes.get(security)
            if cached is None or not fresh(self.clock, cached.stamp):
                cached = self._factor_quotes.get((security, limits))
            if cached is not None and fresh(self.clock, cached.stamp):
                result[security] = cached
            else:
                needed.append(security)
        return result, needed

    def _cached_facts(
        self, securities: tuple[Security, ...], *, financial: bool, need_name: bool
    ) -> dict[Security, SecurityFacts | Problem] | None:
        day = self.clock.now().astimezone(BEIJING).date()
        result: dict[Security, SecurityFacts | Problem] = {}
        for security in securities:
            if financial:
                prior = self._financial_facts.get(security)
                if prior is None or prior.finance_stamp is None or prior.finance_stamp.trading_date != day:
                    return None
                facts = prior
            else:
                facts = SecurityFacts(security, stamp(self.clock), None, None, None, None)
            if need_name:
                named = self._named_facts.get(security)
                if named is None or named.stamp.trading_date != day:
                    return None
                facts = (
                    replace(facts, stamp=named.stamp, name=named.name, ordinary_a_share=named.ordinary_a_share)
                    if financial
                    else named
                )
            result[security] = facts
        return result

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        """
        批量读取因子快照，每批最多 80 股；仅涨停价依赖读取证券目录，不读取五档。
        缓存保留实际接收时点和字段失败；公共异常不交付已读前缀。
        """
        securities = tuple(dict.fromkeys(securities))
        for security in securities:
            symbol(security)
        if not securities:
            return {}
        self._ensure_deadline(deadline)
        limits = "upper_limit" in fields
        cached_result, missing = self._cached_quotes(securities, limits)
        if not missing:
            return cached_result

        def collect(budget: Budget) -> dict[Security, Quote | Problem]:
            day = self.clock.now().astimezone(BEIJING).date()
            result, needed = self._cached_quotes(securities, limits)
            for offset in range(0, len(needed), 80):
                batch = tuple(needed[offset : offset + 80])
                names = {security: self._quote_name(security, day, budget) for security in batch} if limits else {}
                codes = [symbol(security) for security in batch]
                response = budget.read(lambda codes=codes: self._client.quotes.get_snapshots(codes, on_missing="skip"))
                received_at = self.clock.now()
                records = _indexed(response)
                for security in batch:
                    if security not in records:
                        result[security] = _missing(security)
                        continue
                    name, ordinary, issues = names.get(security, (None, None, []))
                    quote = self._snapshot(security, records[security], name, ordinary, issues, received_at)
                    result[security] = quote
                    self._fixed.put((security, day), (quote.open, quote.previous_close))
                    self._factor_quotes.put((security, limits), quote)
            for security, quote in result.items():
                if isinstance(quote, Quote) and not fresh(self.clock, quote.stamp):
                    result[security] = Problem("expired", "批量读取完成时该证券报价已过期。", subject=security)
            return result

        return self._slot.run(deadline, collect)

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        名称使用当日证券目录，股本按最多 80 股合批并当日复用；不读取无依赖的停牌位。
        """
        securities = tuple(dict.fromkeys(securities))
        for security in securities:
            symbol(security)
        if not securities:
            return {}
        self._ensure_deadline(deadline)
        financial = bool(set(fields) & _FINANCE_FIELDS)
        need_name = "name" in fields
        if (cached := self._cached_facts(securities, financial=financial, need_name=need_name)) is not None:
            return cached

        def collect(budget: Budget) -> dict[Security, SecurityFacts | Problem]:
            day = self.clock.now().astimezone(BEIJING).date()
            result: dict[Security, SecurityFacts | Problem] = {}
            needed = []
            for security in securities:
                if financial:
                    prior = self._financial_facts.get(security)
                    if prior and prior.finance_stamp and prior.finance_stamp.trading_date == day:
                        result[security] = prior
                        continue
                    needed.append(security)
                else:
                    result[security] = SecurityFacts(security, stamp(self.clock), None, None, None, None)
            for offset in range(0, len(needed), 80):
                batch = tuple(needed[offset : offset + 80])
                codes = [symbol(security) for security in batch]
                page = budget.read(lambda codes=codes: self._client.corporate.finance_batch(codes, on_missing="skip"))
                records = _indexed(page.records)
                for security in batch:
                    if security not in records:
                        result[security] = _missing(security)
                        continue
                    raw = records[security]
                    evidence = stamp(self.clock)
                    facts = SecurityFacts(
                        security,
                        evidence,
                        None,
                        None,
                        None,
                        None,
                        circulating_shares=number(raw.circulating_shares, price=True),
                        total_shares=number(raw.total_shares, price=True),
                        finance_stamp=evidence,
                    )
                    self._financial_facts.put(security, facts)
                    result[security] = facts
            if need_name:
                for security, facts in result.items():
                    if isinstance(facts, SecurityFacts):
                        named = self._named_facts.get(security)
                        if named is None or named.stamp.trading_date != day:
                            name, ordinary = self._security_info(security, day, budget)
                            named = SecurityFacts(security, stamp(self.clock), name, ordinary, None, None)
                            self._named_facts.put(security, named)
                        result[security] = (
                            replace(facts, stamp=named.stamp, name=named.name, ordinary_a_share=named.ordinary_a_share)
                            if financial
                            else named
                        )
            return result

        return self._slot.run(deadline, collect)

    def _quote_name(
        self, security: Security, day: date, budget: Budget
    ) -> tuple[str | None, bool | None, list[Problem]]:
        try:
            name, ordinary = self._security_info(security, day, budget)
            return name, ordinary, []
        except (Rejected, EltdxError, TypeError, ValueError, AttributeError, ArithmeticError):
            budget.remaining()
            return (
                None,
                None,
                [
                    Problem("read_failed", "涨跌停边界读取失败。", subject=security, field=field)
                    for field in ("upper_limit", "lower_limit")
                ],
            )

    def _snapshot(
        self,
        security: Security,
        raw: Any,
        name: str | None,
        ordinary: bool | None,
        issues: list[Problem],
        received_at: datetime | None = None,
    ) -> Quote:
        evidence = stamp(self.clock, getattr(raw, "source_time", None))
        if received_at is not None:
            evidence = replace(evidence, received_at=received_at, trading_date=received_at.astimezone(BEIJING).date())
        key = (security, evidence.trading_date)
        opening, previous = self._fixed.get(key) or (None, None)
        actual_open = number(getattr(raw, "open_price", None), price=True)
        reference = number(getattr(raw, "pre_close_price", None), price=True)
        if evidence.received_at.astimezone(BEIJING).time() >= time(9, 25):
            opening = opening or actual_open
        previous = previous or reference
        last = number(getattr(raw, "last_price", None), price=True)
        pct = (last / previous - 1) * 100 if previous and last else None
        upper, lower = _derived(security, name, ordinary, previous)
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
            (),
            (),
            None,
            high=number(getattr(raw, "high_price", None), price=True),
            low=number(getattr(raw, "low_price", None), price=True),
            volume_shares=lots * 100 if lots is not None else None,
            amount=number(getattr(raw, "amount", None)),
            problems=tuple(issues),
        )
        return result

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
        symbol(security)
        self._ensure_deadline(deadline)
        if not refresh and (cached := self._history.cached(security, spec, as_of)) is not None:
            return cached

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
        while page := budget.read(
            lambda start=offset: self._client.codes.list(market.lower(), start=start, limit=1600)
        ):
            for row in page:
                rows.setdefault(row.code, []).append(row)
            offset += len(page)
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
        self._ensure_deadline(deadline)
        if not financial:
            cached = self._facts.get(security)
            if cached and fresh(self.clock, cached.stamp):
                return cached

        def collect(budget: Budget) -> SecurityFacts:
            cached = self._facts.get(security)
            if not financial and cached and fresh(self.clock, cached.stamp):
                return cached
            day = self.clock.now().astimezone(BEIJING).date()
            name, ordinary = self._security_info(security, day, budget)
            rows = budget.read(lambda: self._client.quotes.legacy([code]))
            raw = _one(rows, security) if rows else None
            bits = getattr(raw, "trading_status_raw", None)
            evidence = stamp(self.clock, getattr(raw, "source_time", None))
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
        self._ensure_deadline(deadline)
        cached = self._quotes.get(security)
        if cached and cached.book_stamp and fresh(self.clock, cached.stamp) and fresh(self.clock, cached.book_stamp):
            return cached

        def collect(budget: Budget) -> Quote:
            cached = self._quotes.get(security)
            if (
                cached
                and cached.book_stamp
                and fresh(self.clock, cached.stamp)
                and fresh(self.clock, cached.book_stamp)
            ):
                return cached
            day = self.clock.now().astimezone(BEIJING).date()
            name, ordinary, issues = self._quote_name(security, day, budget)
            raw = _one(budget.read(lambda: self._client.quotes.get_snapshots([code])), security)
            result = self._snapshot(security, raw, name, ordinary, issues)
            issues = list(result.problems)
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
            result = replace(result, bids=bids, asks=asks, book_stamp=book, problems=tuple(issues))
            if not fresh(self.clock, result.stamp):
                raise Rejected(Problem("expired", "本次读取的报价在盘口返回前已过期。", subject=security))
            self._fixed.put((security, day), (result.open, result.previous_close))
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
