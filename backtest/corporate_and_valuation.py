"""
回测跨日盘前除权除息自动结算、T+1/场内 ETF T+0 批次交收及逐日收盘估值与停牌退市警示核算。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from contracts.backtest import (
    BacktestDividendRecord,
    BacktestHoldingSummary,
    HoldingValuationStatus,
    UnsettledHoldingStatus,
    UnsettledHoldingWarning,
)
from contracts.common import BEIJING, Problem, Rejected, Security, is_etf_security, price_tick
from contracts.data import CorporateAction, HistoricalDailyBar, HistoricalDayFacts
from contracts.execution import Plan
from contracts.ledger import Lot, Position
from market.point_in_time import PointInTimeMarketData
from scheduler.store import identity

from .clock import CLOSE_AUCTION_TIME, PRE_OPEN_SETTLEMENT_TIME

if TYPE_CHECKING:
    from .sandbox import BacktestSandbox

_CENT = Decimal("0.01")
_COST_QUANT = Decimal("0.0001")
_PCT_QUANT = Decimal("0.0001")
_TEN = Decimal(10)
_MIN_HISTORY_DATE = date(1990, 12, 19)
_READ_DEADLINE_BUFFER = timedelta(seconds=30)


@dataclass(frozen=True)
class _CarriedCloseState:
    valuation_price: Decimal
    last_traded_date: date | None
    adjusted_through: date


@dataclass(frozen=True)
class _TerminalSecurityStatus:
    valuation_status: HoldingValuationStatus
    unsettled_status: UnsettledHoldingStatus | None
    reason_template: str | None


def _aggregate_ex_date_actions(
    actions: tuple[CorporateAction, ...],
    trading_date: date,
) -> tuple[Decimal, Decimal] | None:
    cash_per_10 = Decimal(0)
    bonus_per_10 = Decimal(0)
    for action in actions:
        if action.ex_date != trading_date:
            continue
        if action.cash_dividend_per_10 > Decimal(0):
            cash_per_10 += action.cash_dividend_per_10
        if action.bonus_shares_per_10 > Decimal(0):
            bonus_per_10 += action.bonus_shares_per_10
    if cash_per_10 <= Decimal(0) and bonus_per_10 <= Decimal(0):
        return None
    return cash_per_10, bonus_per_10


def _aggregate_actions_between(
    actions: tuple[CorporateAction, ...],
    *,
    after_date: date,
    through_date: date,
) -> tuple[tuple[date, Decimal, Decimal], ...]:
    by_day: dict[date, tuple[Decimal, Decimal]] = {}
    for action in sorted(actions, key=lambda item: item.ex_date):
        if action.ex_date <= after_date:
            continue
        if action.ex_date > through_date:
            break
        cash_add = max(Decimal(0), action.cash_dividend_per_10)
        bonus_add = max(Decimal(0), action.bonus_shares_per_10)
        if cash_add <= Decimal(0) and bonus_add <= Decimal(0):
            continue
        prev = by_day.get(action.ex_date)
        if prev is None:
            by_day[action.ex_date] = (cash_add, bonus_add)
        else:
            by_day[action.ex_date] = (prev[0] + cash_add, prev[1] + bonus_add)
    return tuple((ex_day, vals[0], vals[1]) for ex_day, vals in sorted(by_day.items()))


def _apply_suspended_ex_reference(
    carried_close: Decimal,
    cash_per_10: Decimal,
    bonus_per_10: Decimal,
    tick: Decimal,
) -> Decimal:
    denominator = _TEN + bonus_per_10
    if denominator <= Decimal(0):
        return carried_close
    raw = (carried_close * _TEN - cash_per_10) / denominator
    if raw <= Decimal(0):
        return tick
    return raw.quantize(tick, rounding=ROUND_HALF_UP)


def _resolve_security_display(lots: list[tuple[int, Lot]], cached_name: str | None) -> Security:
    first_sec = lots[0][1].position.security
    named = next((lot.position.security.name for _, lot in reversed(lots) if lot.position.security.name), None)
    return Security(first_sec.market, first_sec.code, named or cached_name)


def settle_pre_open_corporate_actions(
    sandbox: BacktestSandbox,
    trading_date: date,
) -> tuple[BacktestDividendRecord, ...]:
    """
    在回测交易日 `trading_date` 盘前开盘结算阶段（`< 09:15`），对各回测单元隔夜持有的证券结算当日生效的现金分红与送转股。

    现金分红按 `持仓总股数 × 每 10 股派现 / 10` 四舍五入到分计入单元可用现金并生成除权派息流水；
    送股与转增股按全仓向下取整总新增股数分配至各原持仓批次，分批取整差出的整股补入最早批次，
    完整保留各批次原始买入交易日、原始投入成本与可卖属性；需出资认购的配股默认放弃。
    """
    pre_open_at = datetime.combine(trading_date, PRE_OPEN_SETTLEMENT_TIME, BEIJING)
    deadline = pre_open_at + _READ_DEADLINE_BUFFER
    actions_cache: dict[tuple[str, str], tuple[Decimal, Decimal] | None] = {}
    records: list[BacktestDividendRecord] = []

    for unit_id in sandbox._ledger.unit_order:
        st = sandbox._ledger.state(unit_id)
        by_sec: dict[tuple[str, str], list[tuple[int, Lot]]] = defaultdict(list)
        for idx, lot in enumerate(st.lots):
            if lot.remaining_shares > 0 and lot.trading_date < trading_date:
                by_sec[(lot.position.security.market, lot.position.security.code)].append((idx, lot))
        if not by_sec:
            continue

        for sec_key in sorted(by_sec):
            fifo_lots = sorted(by_sec[sec_key], key=lambda pair: (pair[1].trading_date, pair[0]))
            ident = Security("SH" if sec_key[0] == "SH" else "SZ", sec_key[1])
            if sec_key not in actions_cache:
                try:
                    cap_changes = sandbox.pit_market.capital_changes(ident, deadline)
                    actions_cache[sec_key] = _aggregate_ex_date_actions(cap_changes.actions, trading_date)
                except Rejected as exc:
                    if exc.problem.code in ("missing_input", "unsupported"):
                        actions_cache[sec_key] = None
                    else:
                        raise
            effective = actions_cache[sec_key]
            if effective is None:
                continue

            cash_per_10, bonus_per_10 = effective
            base_shares = sum(lot.remaining_shares for _, lot in fifo_lots)
            if base_shares <= 0:
                continue

            cash_payout = (
                (Decimal(base_shares) * cash_per_10 / _TEN).quantize(_CENT, rounding=ROUND_HALF_UP)
                if cash_per_10 > Decimal(0)
                else Decimal("0.00")
            )
            if cash_payout > Decimal(0):
                st.cash += cash_payout

            total_added = 0
            if bonus_per_10 > Decimal(0):
                ratio = bonus_per_10 / _TEN
                total_added = int((Decimal(base_shares) * ratio).to_integral_value(rounding=ROUND_FLOOR))
                if total_added > 0:
                    lot_adds = [
                        int((Decimal(lot.remaining_shares) * ratio).to_integral_value(rounding=ROUND_FLOOR))
                        for _, lot in fifo_lots
                    ]
                    remainder = total_added - sum(lot_adds)
                    lot_adds[0] += remainder
                    for (lot_idx, lot), add_qty in zip(fifo_lots, lot_adds, strict=True):
                        if add_qty > 0:
                            st.lots[lot_idx] = replace(lot, remaining_shares=lot.remaining_shares + add_qty)

            display_sec = _resolve_security_display(fifo_lots, sandbox.pit_market.cached_name(ident))
            record = BacktestDividendRecord(
                dividend_id=f"btdiv-{identity()}",
                unit_id=unit_id,
                security=display_sec,
                ex_date=trading_date,
                base_shares=base_shares,
                cash_dividend_per_10=cash_per_10,
                bonus_shares_per_10=bonus_per_10,
                cash_payout=cash_payout,
                added_shares=total_added,
            )
            sandbox.record_dividend(record)
            records.append(record)

    return tuple(records)


def _proportional_cost(total: Decimal, take: int, shares: int, remaining: int) -> Decimal:
    if remaining == 0:
        return total
    return (total * Decimal(take) / Decimal(shares)).quantize(_CENT, rounding=ROUND_HALF_UP)


def resolve_buy_fill_same_day_sellable(
    plan: Plan,
    pit_market: PointInTimeMarketData,
    filled_at: datetime,
) -> bool:
    """
    判定回测买入成交生成的持仓批次是否支持买入当日卖出（`T+0` 交收）。

    普通 A 股恒为 `False`（次一交易日盘前转为可卖）；场内 ETF 优先依据 `PointInTimeMarketData.facts(security).t_plus_zero`，
    仅在明确为 `True` 时返回 `True`，缺失依据或为 `False` 时保守按 `T+1` 返回 `False`。
    """
    security = plan.position.security
    if not is_etf_security(security):
        return False
    if plan.same_day_sellable:
        return True
    if plan.input_ids:
        return False
    try:
        facts = pit_market.facts(security, filled_at + _READ_DEADLINE_BUFFER)
    except Rejected:
        return False
    return facts.t_plus_zero is True


def consume_sellable_lots_fifo(
    lots: list[Lot],
    security: Security,
    trading_date: date,
    shares_to_sell: int,
) -> list[Lot]:
    """
    按全仓 FIFO 顺序（先消耗历史老仓、再消耗当日可卖场内 ETF 批次）扣减卖出成交股数，按比例结转批次剩余成本与费用。
    """
    eligible_indices = [
        idx
        for idx, _ in sorted(
            (
                (i, lot)
                for i, lot in enumerate(lots)
                if lot.remaining_shares > 0
                and lot.position.security.market == security.market
                and lot.position.security.code == security.code
                and lot.is_sellable_on(trading_date)
            ),
            key=lambda pair: (pair[1].trading_date, pair[0]),
        )
    ]
    available = sum(lots[idx].remaining_shares for idx in eligible_indices)
    if available < shares_to_sell:
        raise Rejected(Problem("insufficient_evidence", "成交日回测单元没有足够可卖批次"))

    updated = list(lots)
    needed = shares_to_sell
    for idx in eligible_indices:
        if needed <= 0:
            break
        lot = updated[idx]
        take = min(needed, lot.remaining_shares)
        left = lot.remaining_shares - take
        amt_taken = _proportional_cost(lot.remaining_amount, take, lot.remaining_shares, left)
        fee_taken = _proportional_cost(lot.remaining_fee, take, lot.remaining_shares, left)
        updated[idx] = replace(
            lot,
            remaining_shares=left,
            remaining_amount=lot.remaining_amount - amt_taken,
            remaining_fee=lot.remaining_fee - fee_taken,
        )
        needed -= take
    return [lot for lot in updated if lot.remaining_shares > 0]


class BacktestValuationTracker:
    """
    跨交易日维护持仓证券最近有效收盘价、停牌期除权参考价结转及期末停牌/退市未了结持仓警示。
    """

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], _CarriedCloseState] = {}

    @staticmethod
    def _latest_daily_bar_before(
        sandbox: BacktestSandbox,
        ident: Security,
        before_day: date,
        real_dl: datetime,
    ) -> HistoricalDailyBar | None:
        end_date = before_day - timedelta(days=1)
        if end_date < _MIN_HISTORY_DATE:
            return None
        for lookback_days in (30, 365):
            start_date = max(_MIN_HISTORY_DATE, end_date - timedelta(days=lookback_days))
            try:
                fetched = sandbox.pit_market.cache.daily_bars_range(ident, start_date, end_date, real_dl)
            except Rejected as exc:
                if exc.problem.code not in ("missing_input", "unsupported", "not_found", "history_short"):
                    raise
                return None
            candidates = sorted(
                (bar for bar in fetched.bars if start_date <= bar.trading_date <= end_date and bar.close > Decimal(0)),
                key=lambda bar: bar.trading_date,
            )
            if candidates:
                return candidates[-1]
            if start_date == _MIN_HISTORY_DATE:
                break
        return None

    def resolve_eod_valuation_price(
        self,
        sandbox: BacktestSandbox,
        unit_id: str,
        security: Security,
        trading_date: date,
    ) -> Decimal:
        """
        计算回测单元持仓在指定交易日 `15:00` 收盘后的盯市估值单价。

        当日存在有效交易收盘价时取当日收盘价；当日停牌或无后续行情时沿用最近一次有效收盘价，
        且若停牌/无行情期间经过除权除息日则按 `(前收盘 × 10 - 每10股派现) / (10 + 每10股送转)` 修正结转价格。
        """
        ident = Security(security.market, security.code)
        sec_key = (ident.market, ident.code)
        tick = price_tick(ident)
        st = sandbox._ledger.state(unit_id)

        existing = self._states.get(sec_key)
        if existing is not None and existing.adjusted_through == trading_date:
            st.last_close_prices[ident] = (
                existing.valuation_price,
                existing.last_traded_date or trading_date,
            )
            return existing.valuation_price

        close_at = datetime.combine(trading_date, CLOSE_AUCTION_TIME, BEIJING)
        if sandbox.prepared.virtual_ceiling is not None and close_at > sandbox.prepared.virtual_ceiling:
            close_at = sandbox.prepared.virtual_ceiling
        deadline = close_at + _READ_DEADLINE_BUFFER
        prev_as_of = sandbox.pit_market.as_of
        try:
            sandbox.pit_market.set_as_of(close_at)
            real_dl = sandbox.pit_market.real_deadline(deadline)
            try:
                quote = sandbox.pit_market.quote(ident, deadline)
            except Rejected as exc:
                if exc.problem.code not in ("missing_input", "unsupported", "not_found", "history_short"):
                    raise
                quote = None
            try:
                actions = sandbox.pit_market.capital_changes(ident, deadline).actions
            except Rejected as exc:
                if exc.problem.code not in ("missing_input", "unsupported", "not_found", "history_short"):
                    raise
                actions = ()
        finally:
            sandbox.pit_market.set_as_of(prev_as_of)

        if quote is not None and quote.last is not None and quote.last.is_finite() and quote.last > Decimal(0):
            close_px = quote.last.quantize(tick, rounding=ROUND_HALF_UP)
            self._states[sec_key] = _CarriedCloseState(
                valuation_price=close_px,
                last_traded_date=trading_date,
                adjusted_through=trading_date,
            )
            st.last_close_prices[ident] = (close_px, trading_date)
            return close_px

        base_state = existing
        if base_state is None:
            unit_prior = st.last_close_prices.get(ident)
            if unit_prior is not None and unit_prior[0] > Decimal(0):
                base_state = _CarriedCloseState(
                    valuation_price=unit_prior[0].quantize(tick, rounding=ROUND_HALF_UP),
                    last_traded_date=unit_prior[1],
                    adjusted_through=unit_prior[1],
                )
            else:
                prior_bar = self._latest_daily_bar_before(sandbox, ident, trading_date, real_dl)
                if prior_bar is not None:
                    base_state = _CarriedCloseState(
                        valuation_price=prior_bar.close.quantize(tick, rounding=ROUND_HALF_UP),
                        last_traded_date=prior_bar.trading_date,
                        adjusted_through=prior_bar.trading_date,
                    )
                elif (
                    quote is not None
                    and quote.previous_close is not None
                    and quote.previous_close.is_finite()
                    and quote.previous_close > Decimal(0)
                ):
                    base_state = _CarriedCloseState(
                        valuation_price=quote.previous_close.quantize(tick, rounding=ROUND_HALF_UP),
                        last_traded_date=None,
                        adjusted_through=trading_date,
                    )
                else:
                    with sandbox._uow.read() as tx:
                        pos = next(
                            (
                                p
                                for p in sandbox._ledger.positions(tx, (unit_id,), as_of=trading_date)
                                if p.position.security.market == ident.market and p.position.security.code == ident.code
                            ),
                            None,
                        )
                    fallback_px = (
                        pos.cost_price.quantize(tick, rounding=ROUND_HALF_UP) if pos is not None else Decimal(0)
                    )
                    earliest_lot_day = min(
                        (
                            lot.trading_date
                            for lot in st.lots
                            if lot.remaining_shares > 0
                            and lot.position.security.market == ident.market
                            and lot.position.security.code == ident.code
                        ),
                        default=None,
                    )
                    base_state = _CarriedCloseState(
                        valuation_price=fallback_px,
                        last_traded_date=earliest_lot_day,
                        adjusted_through=earliest_lot_day or (trading_date - timedelta(days=1)),
                    )

        carried = base_state.valuation_price
        if base_state.adjusted_through < trading_date and actions and carried > Decimal(0):
            for _ex_day, cash_per_10, bonus_per_10 in _aggregate_actions_between(
                actions,
                after_date=base_state.adjusted_through,
                through_date=trading_date,
            ):
                carried = _apply_suspended_ex_reference(carried, cash_per_10, bonus_per_10, tick)

        updated_state = _CarriedCloseState(
            valuation_price=carried,
            last_traded_date=base_state.last_traded_date,
            adjusted_through=trading_date,
        )
        self._states[sec_key] = updated_state
        st.last_close_prices[ident] = (carried, updated_state.last_traded_date or trading_date)
        return carried

    def _classify_terminal_security(
        self,
        sandbox: BacktestSandbox,
        ident: Security,
        first_day: date,
        last_day: date,
        earliest_buy_date: date,
        real_dl: datetime,
        *,
        mark_at: datetime | None = None,
    ) -> _TerminalSecurityStatus:
        intraday_missing = False
        has_trade = False
        try:
            intraday = sandbox.pit_market.cache.intraday_bars(ident, last_day, real_dl)
        except Rejected as exc:
            if exc.problem.code in ("missing_input", "unsupported", "not_found", "history_short"):
                intraday_missing = True
            else:
                raise
        else:
            day_facts_map = sandbox.pit_market.cache.historical_day_facts((ident,), last_day, real_dl)
            df = day_facts_map.get(ident)
            bars_in_window = (
                any(bar.end.astimezone(BEIJING) <= mark_at for bar in intraday.bars)
                if mark_at is not None
                else bool(intraday.bars)
            )
            auction_reached = (
                mark_at is None
                or mark_at.astimezone(BEIJING).time()
                >= datetime.combine(last_day, PRE_OPEN_SETTLEMENT_TIME, BEIJING).replace(hour=9, minute=25).time()
            )
            has_trade = bars_in_window or (
                auction_reached
                and isinstance(df, HistoricalDayFacts)
                and df.opening_auction_price is not None
                and df.opening_auction_price > Decimal(0)
                and df.opening_auction_shares != 0
            )

        if has_trade:
            return _TerminalSecurityStatus(
                valuation_status="normal",
                unsettled_status=None,
                reason_template=None,
            )

        daily_missing = False
        is_delisted = False
        lookup_start = min(first_day, earliest_buy_date)
        try:
            daily_bars = sandbox.pit_market.cache.daily_bars_range(ident, lookup_start, last_day, real_dl)
            is_delisted = daily_bars.delisted
        except Rejected as exc:
            if exc.problem.code in ("missing_input", "unsupported", "not_found", "history_short"):
                daily_missing = True
            else:
                raise

        if is_delisted:
            return _TerminalSecurityStatus(
                valuation_status="delisted",
                unsettled_status="delisted",
                reason_template=f"证券截至期末 {last_day.isoformat()} 已退市且无成交行情，按最后有效价格冻结估值",
            )
        if intraday_missing or daily_missing:
            return _TerminalSecurityStatus(
                valuation_status="no_subsequent_data",
                unsettled_status="no_subsequent_data",
                reason_template=f"证券截至期末 {last_day.isoformat()} 缺少后续历史行情数据无法卖出，按最后有效价格冻结估值",
            )
        return _TerminalSecurityStatus(
            valuation_status="suspended",
            unsettled_status="suspended",
            reason_template=f"证券在期末交易日 {last_day.isoformat()} 处于停牌无成交状态，按最近有效价格估值",
        )

    def inspect_terminal_holdings(
        self,
        sandbox: BacktestSandbox,
    ) -> tuple[
        dict[str, tuple[BacktestHoldingSummary, ...]],
        dict[str, tuple[UnsettledHoldingWarning, ...]],
        tuple[UnsettledHoldingWarning, ...],
    ]:
        """
        在回测或回放结束时汇总各回测单元的期末剩余持仓摘要，并对期末无成交的停牌、退市或无后续历史行情持仓输出警示清单。
        """
        if not sandbox.prepared.trading_days:
            return {}, {}, ()
        first_day = sandbox.prepared.trading_days[0]
        last_day = sandbox.prepared.trading_days[-1]
        close_at = datetime.combine(last_day, CLOSE_AUCTION_TIME, BEIJING)
        if sandbox.prepared.virtual_ceiling is not None and close_at > sandbox.prepared.virtual_ceiling:
            close_at = sandbox.prepared.virtual_ceiling
        prev_as_of = sandbox.pit_market.as_of
        try:
            sandbox.pit_market.set_as_of(close_at)
            real_dl = sandbox.pit_market.real_deadline(close_at + _READ_DEADLINE_BUFFER)
        finally:
            sandbox.pit_market.set_as_of(prev_as_of)

        with sandbox._uow.read() as tx:
            all_positions = sandbox._ledger.positions(tx, (), as_of=last_day)

        by_unit_pos: dict[str, list[Position]] = defaultdict(list)
        for pos in all_positions:
            by_unit_pos[pos.position.unit_id].append(pos)

        status_cache: dict[tuple[str, str], _TerminalSecurityStatus] = {}
        holdings_by_unit: dict[str, tuple[BacktestHoldingSummary, ...]] = {}
        warnings_by_unit: dict[str, tuple[UnsettledHoldingWarning, ...]] = {}
        all_warnings: list[UnsettledHoldingWarning] = []

        for cfg in sandbox.prepared.units:
            uid = cfg.unit_id
            st = sandbox._ledger.state(uid)
            unit_holdings: list[BacktestHoldingSummary] = []
            unit_warnings: list[UnsettledHoldingWarning] = []

            for pos in by_unit_pos.get(uid, ()):
                sec = pos.position.security
                ident = Security(sec.market, sec.code)
                sec_key = (ident.market, ident.code)
                sec_lots = sorted(
                    (
                        (idx, lot)
                        for idx, lot in enumerate(st.lots)
                        if lot.remaining_shares > 0
                        and lot.position.security.market == ident.market
                        and lot.position.security.code == ident.code
                    ),
                    key=lambda pair: (pair[1].trading_date, pair[0]),
                )
                earliest_buy = sec_lots[0][1].trading_date if sec_lots else last_day
                display_sec = (
                    _resolve_security_display(sec_lots, sandbox.pit_market.cached_name(ident))
                    if sec_lots
                    else Security(ident.market, ident.code, sec.name or sandbox.pit_market.cached_name(ident))
                )

                val_price = self.resolve_eod_valuation_price(sandbox, uid, display_sec, last_day)
                carried_state = self._states.get(sec_key)
                last_price_day = carried_state.last_traded_date if carried_state is not None else None

                term_status = status_cache.get(sec_key)
                if term_status is None:
                    term_status = self._classify_terminal_security(
                        sandbox,
                        ident,
                        first_day,
                        last_day,
                        earliest_buy,
                        real_dl,
                        mark_at=close_at,
                    )
                    status_cache[sec_key] = term_status

                mv = (val_price * Decimal(pos.shares)).quantize(_CENT, rounding=ROUND_HALF_UP)
                total_cost = sum(
                    (lot.remaining_amount + lot.remaining_fee for _, lot in sec_lots),
                    Decimal(0),
                )
                unrealized_pnl = (mv - total_cost.quantize(_CENT, rounding=ROUND_HALF_UP)).quantize(
                    _CENT, rounding=ROUND_HALF_UP
                )
                cost_px = pos.cost_price.quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
                ret_pct = (
                    ((val_price / pos.cost_price - Decimal(1)) * Decimal(100)).quantize(
                        _PCT_QUANT, rounding=ROUND_HALF_UP
                    )
                    if pos.cost_price > Decimal(0)
                    else Decimal(0)
                )
                held_cnt = sandbox.pit_market.held_days(earliest_buy, last_day)

                unit_holdings.append(
                    BacktestHoldingSummary(
                        unit_id=uid,
                        security=display_sec,
                        shares=pos.shares,
                        sellable_shares=pos.sellable_shares,
                        cost_price=cost_px,
                        valuation_price=val_price,
                        market_value=mv,
                        unrealized_pnl=unrealized_pnl,
                        return_pct=ret_pct,
                        earliest_buy_date=earliest_buy,
                        held_days=held_cnt,
                        valuation_status=term_status.valuation_status,
                        last_price_date=last_price_day,
                        warning_reason=term_status.reason_template,
                    )
                )

                if term_status.unsettled_status is not None and term_status.reason_template is not None:
                    warning = UnsettledHoldingWarning(
                        unit_id=uid,
                        security=display_sec,
                        shares=pos.shares,
                        status=term_status.unsettled_status,
                        last_valuation_price=val_price,
                        market_value=mv,
                        last_price_date=last_price_day,
                        reason=term_status.reason_template,
                    )
                    unit_warnings.append(warning)
                    all_warnings.append(warning)

            holdings_by_unit[uid] = tuple(unit_holdings)
            warnings_by_unit[uid] = tuple(unit_warnings)

        return holdings_by_unit, warnings_by_unit, tuple(all_warnings)
