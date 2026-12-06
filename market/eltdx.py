"""
Eltdx 原生行情读取器：负责分批、分页、涨跌停推算、串行请求槽与网络错误重试，返回标准数据模型。
"""

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from eltdx.exceptions import EltdxError

from contracts.common import Clock, Problem, Rejected, Security
from contracts.data import Bar, BookLevel, History, InputSpec, Quote, SecurityFacts, Stamp

from .reader import StopSignal
from .requests import Budget, RequestSlot
from .source_service import BEIJING
from .values import Cache, check_identity, number, stamp, symbol

type Prices = tuple[Decimal | None, Decimal | None]

_FINANCE_FIELDS = {"circulating_shares", "total_shares"}
_LIMIT_FIELDS = {"upper_limit", "lower_limit"}
_ADJUST = {"none": "none", "forward": "qfq", "backward": "hfq"}
_CENT = Decimal("0.01")


def _indexed(records: Any) -> dict[Security, Any]:
    return {Security(raw.exchange.upper(), raw.code): raw for raw in records}


def _missing(security: Security) -> Problem:
    return Problem("missing_input", "来源未返回该证券的数据。", subject=security)


def _one(records: Any, security: Security) -> Any:
    if len(records) == 0:
        raise Rejected(_missing(security))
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


def _interval(raw: Any, period: str) -> tuple[datetime, datetime]:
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
    )


class EltdxReader:
    """
    基于 eltdx 同步客户端的行情原始读取实现；所有 SDK 调用在同一请求槽内串行执行并按预算重试一次。
    """

    def __init__(self, clock: Clock, *, client: Any, source: str = "eltdx") -> None:
        self.clock = clock
        self._client = client
        self._source = source
        self._slot = RequestSlot(clock)
        self._directory = Cache[tuple[str, date], dict[str, list[Any]]](capacity=4)

    def _stamp(self, source_time: datetime | None = None) -> Stamp:
        return stamp(self.clock, source_time, source=self._source)

    def _codes(self, market: str, day: date, budget: Budget) -> dict[str, list[Any]]:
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
        evidence = self._stamp(getattr(raw, "source_time", None))
        if received_at is not None:
            evidence = replace(evidence, received_at=received_at, trading_date=received_at.astimezone(BEIJING).date())
        actual_open = number(getattr(raw, "open_price", None), price=True)
        opening = actual_open if evidence.received_at.astimezone(BEIJING).time() >= time(9, 25) else None
        previous = number(getattr(raw, "pre_close_price", None), price=True)
        last = number(getattr(raw, "last_price", None), price=True)
        pct = (last / previous - 1) * 100 if previous and last else None
        upper, lower = _derived(security, name, ordinary, previous)
        lots = number(getattr(raw, "total_hand", None))
        return Quote(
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

    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        """
        原生读取单只证券快照、涨跌停推算与五档盘口，分别保留采集依据。
        """
        code = symbol(security)

        def collect(budget: Budget) -> Quote:
            day = self.clock.now().astimezone(BEIJING).date()
            name, ordinary, issues = self._quote_name(security, day, budget)
            raw = _one(budget.read(lambda: self._client.quotes.get_snapshots([code])), security)
            result = self._snapshot(security, raw, name, ordinary, issues)
            issues = list(result.problems)
            try:
                page = budget.read(lambda: self._client.quotes.get_depth([code]))
                depth = _one(page.records, security)
                book = self._stamp(getattr(depth, "source_time", None))
                bids, asks = _levels(depth.buy_levels), _levels(depth.sell_levels)
            except (Rejected, EltdxError, TypeError, ValueError, AttributeError, ArithmeticError):
                budget.remaining()
                bids, asks, book = (), (), None
                issues.extend(
                    Problem("read_failed", "五档盘口不可用。", subject=security, field=field)
                    for field in ("bids", "asks")
                )
            return replace(result, bids=bids, asks=asks, book_stamp=book, problems=tuple(issues))

        return self._slot.run(deadline, collect, stop=stop)

    def quote_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        """
        按每批最多 80 股批量读取快照，不读五档；单个缺失逐项返回 Problem，公共失败抛 Rejected。
        """
        securities = tuple(dict.fromkeys(securities))
        for security in securities:
            symbol(security)
        if not securities:
            return {}
        limits = bool(set(fields) & _LIMIT_FIELDS)

        def collect(budget: Budget) -> dict[Security, Quote | Problem]:
            day = self.clock.now().astimezone(BEIJING).date()
            result: dict[Security, Quote | Problem] = {}
            for offset in range(0, len(securities), 80):
                batch = securities[offset : offset + 80]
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
                    result[security] = self._snapshot(security, records[security], name, ordinary, issues, received_at)
            return result

        return self._slot.run(deadline, collect, stop=stop)

    def facts(
        self,
        security: Security,
        deadline: datetime,
        *,
        financial: bool = False,
        stop: StopSignal | None = None,
    ) -> SecurityFacts:
        """
        原生读取单只证券目录名称、分类与停牌位，按需附带单股财务股本及独立采集依据。
        """
        code = symbol(security)

        def collect(budget: Budget) -> SecurityFacts:
            day = self.clock.now().astimezone(BEIJING).date()
            name, ordinary = self._security_info(security, day, budget)
            rows = budget.read(lambda: self._client.quotes.legacy([code]))
            raw = _one(rows, security) if rows else None
            bits = getattr(raw, "trading_status_raw", None)
            evidence = self._stamp(getattr(raw, "source_time", None))
            st = name.upper().startswith(("ST", "*ST", "SST", "S*ST")) if name else None
            result = SecurityFacts(
                security, evidence, name, ordinary, st, bool(bits & 0x20) if bits is not None else None
            )
            if financial:
                page = budget.read(lambda: self._client.corporate.finance_batch([code]))
                finance = _one(page.records, security)
                result = replace(
                    result,
                    circulating_shares=number(finance.circulating_shares, price=True),
                    total_shares=number(finance.total_shares, price=True),
                    finance_stamp=self._stamp(),
                )
            return result

        return self._slot.run(deadline, collect, stop=stop)

    def facts_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        按每批最多 80 股读取股本财务事实，并按需附带证券目录名称；不触发停牌位请求。
        """
        securities = tuple(dict.fromkeys(securities))
        for security in securities:
            symbol(security)
        if not securities:
            return {}
        financial = bool(set(fields) & _FINANCE_FIELDS)
        need_name = "name" in fields

        def collect(budget: Budget) -> dict[Security, SecurityFacts | Problem]:
            day = self.clock.now().astimezone(BEIJING).date()
            result: dict[Security, SecurityFacts | Problem] = {}
            if financial:
                for offset in range(0, len(securities), 80):
                    batch = securities[offset : offset + 80]
                    codes = [symbol(security) for security in batch]
                    page = budget.read(
                        lambda codes=codes: self._client.corporate.finance_batch(codes, on_missing="skip")
                    )
                    records = _indexed(page.records)
                    for security in batch:
                        if security not in records:
                            result[security] = _missing(security)
                            continue
                        raw = records[security]
                        evidence = self._stamp()
                        result[security] = SecurityFacts(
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
            else:
                for security in securities:
                    result[security] = SecurityFacts(security, self._stamp(), None, None, None, None)
            if need_name:
                for security, entry in list(result.items()):
                    if isinstance(entry, SecurityFacts):
                        name, ordinary = self._security_info(security, day, budget)
                        result[security] = replace(
                            entry,
                            stamp=self._stamp(),
                            name=name,
                            ordinary_a_share=ordinary,
                        )
            return result

        return self._slot.run(deadline, collect, stop=stop)

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> History:
        """
        按每页最多 800 根分页读取实际 K 线，空页表示取尽并抛 history_short；保留进行中 K 线首页采集时点。
        """
        code = symbol(security)
        as_of_bj = as_of.astimezone(BEIJING)

        def collect(budget: Budget) -> History:
            rows: list[Bar] = []
            offset = 0
            live_stamp: Stamp | None = None
            target = spec.window
            while len(rows) < target:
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
                received = self._stamp()
                check_identity(page, security)
                if not page.bars:
                    raise Rejected(Problem("history_short", "实际 K 线根数不足。", subject=security))
                for raw in reversed(page.bars):
                    start, end = _interval(raw, spec.period)
                    complete = end <= as_of_bj
                    if complete or (spec.include_in_progress and start <= as_of_bj < end and self.clock.now() < end):
                        if not complete:
                            live_stamp = received
                        rows.append(_bar(raw, start, end, complete))
                        if len(rows) == target:
                            break
                offset += len(page.bars)
            evidence = live_stamp or self._stamp()
            rows.reverse()
            return History(security, spec, evidence, tuple(rows))

        return self._slot.run(deadline, collect, stop=stop)

    def drain(self) -> None:
        """
        等待请求槽内原生读取结束并回收工作线程。
        """
        self._slot.drain()
