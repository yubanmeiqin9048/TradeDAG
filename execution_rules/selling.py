"""
按本池剩余本金均价判定卖出条件，锁存到期事实并采用显式阶段价格。
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_FLOOR, Decimal

from contracts.common import RunContext, Security
from contracts.configuration import ConfigurationSnapshot
from contracts.execution_rules import HoldingAge, SellingCapacity, SellItem, SellPlan
from contracts.market import QuoteField, QuoteResult
from contracts.market_rules import MarketDecision

BEIJING = timezone(timedelta(hours=8))


class SellingService:
    """
    不取得行情或账户；消费确认的日历、规则和份额，不自行调整数量。
    """

    def due(
        self, snapshot: ConfigurationSnapshot, ages: tuple[HoldingAge, ...], at: datetime
    ) -> tuple[HoldingAge, ...]:
        """
        最长持有含等号；定时达到日数后按北京时刻，超过日数立即到期。
        """
        selling = snapshot.configuration.selling if snapshot.configuration else None
        if selling is None:
            return ages
        return tuple(
            replace(
                age,
                duration_due=age.duration_due
                or selling.max_holding_days is not None
                and age.days is not None
                and age.days >= selling.max_holding_days,
                timed_due=age.timed_due
                or selling.timed is not None
                and age.days is not None
                and (
                    age.days > selling.timed.trading_days
                    or age.days == selling.timed.trading_days
                    and at.astimezone(BEIJING).strftime("%H:%M") >= selling.timed.submit_time
                ),
            )
            for age in ages
        )

    def plan(
        self,
        context: RunContext,
        snapshot: ConfigurationSnapshot,
        security: Security,
        capacity: SellingCapacity,
        ages: tuple[HoldingAge, ...],
        quote: QuoteResult,
        rules: MarketDecision,
    ) -> SellItem:
        """
        同日新 lot 进入均价但不进入可卖分配；多条件只返回一份固定计划。
        """
        selling = snapshot.configuration.selling if snapshot.configuration else None
        if selling is None:
            return SellItem(security, "未配置卖出条件。")
        last = quote.get(QuoteField.LAST).value
        if (
            not isinstance(last, Decimal)
            or not last.is_finite()
            or last <= 0
            or capacity.principal <= 0
            or capacity.quantity <= 0
        ):
            return SellItem(security, "最新成交价或本池剩余本金均价不可用。")
        change = (last * capacity.quantity / capacity.principal - 1) * 100
        triggers = tuple(
            name
            for name, passed in (
                ("duration", selling.max_holding_days is not None and any(age.duration_due for age in ages)),
                ("timed", selling.timed is not None and any(age.timed_due for age in ages)),
                ("take_profit", selling.take_profit_pct is not None and change >= selling.take_profit_pct),
                ("stop_loss", selling.stop_loss_pct is not None and change <= -selling.stop_loss_pct),
            )
            if passed
        )
        if not triggers:
            return SellItem(security, "卖出条件未满足。")
        quantity = sum(item.quantity for item in capacity.allocations)
        if not quantity:
            return SellItem(security, "日历、T+1、账户可卖或本池份额不足。")
        if (
            not rules.data_valid
            or not rules.inputs_sufficient
            or not rules.applicable
            or rules.phase is None
            or not rules.phase.can_send
        ):
            return SellItem(security, rules.reason or "行情或市场规则不足。")
        if rules.phase.pricing == "auction":
            if selling.auction_discount_pct is None:
                return SellItem(security, "集合竞价未配置有效昨收折扣，不能回退连续竞价滑点。")
            base = quote.get(QuoteField.PRECLOSE).value
            discount = selling.auction_discount_pct
        elif rules.phase.pricing == "continuous":
            base = next((item.price for item in quote.book.bids if item.rank == 1), None) if quote.book else None
            discount = selling.sell_slippage_pct
        else:
            return SellItem(security, "当前阶段没有卖出定价依据。")
        if not isinstance(base, Decimal) or not base.is_finite() or base <= 0:
            return SellItem(security, "本阶段卖出定价基准无效。")
        price = min(
            rules.maximum_price,
            max(rules.minimum_price, (base * (1 - discount / 100)).quantize(Decimal("0.01"), rounding=ROUND_FLOOR)),
        )
        return SellItem(
            security,
            "已形成固定份额卖出计划。",
            SellPlan(
                f"{context.operation_id}:sell-plan:{security.exchange}:{security.code}",
                context,
                security,
                quantity,
                price,
                capacity.allocations,
                triggers,
            ),
        )
