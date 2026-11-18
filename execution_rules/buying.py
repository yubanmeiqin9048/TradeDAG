"""
完整候选批次的固定金额分配、稳定排序、含费用合法数量与限价。
"""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from contracts.common import RunContext, Security
from contracts.configuration import BuyingConfiguration, ConfigurationSnapshot
from contracts.errors import ContractViolation
from contracts.execution_rules import BuyingCapacity, BuyingInput, BuyItem, BuyPlan
from contracts.factors import FactorVerdict, ScreeningResult
from contracts.market import ResultStatus
from contracts.terminal import AccountSnapshot

CENT = Decimal("0.01")


def estimated_fee(principal: Decimal, configuration: BuyingConfiguration) -> Decimal:
    """
    元费用向上分取整；佣金含最低收费，过户费按买入本金估计。
    """
    return (
        max(configuration.minimum_commission_yuan, principal * configuration.commission_rate)
        + principal * configuration.transfer_rate
    ).quantize(CENT, rounding=ROUND_CEILING)


class BuyingService:
    """
    只返回来源顺序的解释与计划；执行顺序通过计划 identity 的序号表示。
    """

    def plan_batch(
        self,
        context: RunContext,
        snapshot: ConfigurationSnapshot,
        screening: ScreeningResult,
        inputs: tuple[BuyingInput, ...],
        capacity: BuyingCapacity,
        account: AccountSnapshot,
    ) -> tuple[BuyItem, ...]:
        """
        分配前完整筛选资格，分配后不缩量、不重新均分、不跨池借本金。
        """
        config = snapshot.configuration
        if config is None or config.buying is None:
            raise ContractViolation("请保存完整买入预算及费用依据。")
        buying = config.buying
        items: dict[Security, BuyItem] = {}
        eligible: list[BuyingInput] = []
        order = {security: index for index, security in enumerate(screening.ordered or ())}
        for result, value in zip(screening.candidates, inputs, strict=True):
            reason = value.reason
            if (screening.ordered is not None and result.security not in order) or result.verdict != FactorVerdict.PASS:
                reason = "因子筛选未通过。"
            elif not result.security.confirmed:
                reason = "证券身份未确认。"
            elif result.security in capacity.blocked:
                reason = "全账户已有持仓或未决预占，禁止重复买入。"
            elif (
                screening.ordered is None
                and config.sort != "source"
                and (
                    value.opening is None
                    or value.opening.status != ResultStatus.AVAILABLE
                    or not value.opening.version
                    or not value.opening.opening.usable
                    or not value.opening.preclose.usable
                    or value.opening.percent is None
                    or not value.opening.percent.is_finite()
                )
            ):
                reason = "同版本开盘指标未确认，不能排序。"
            if reason:
                items[result.security] = BuyItem(result.security, reason, opening=value.opening)
            else:
                eligible.append(value)
        if screening.ordered is not None:
            eligible.sort(key=lambda value: order[value.security])
        elif config.sort != "source":
            eligible.sort(
                key=lambda value: (
                    value.opening.percent if value.opening and value.opening.percent is not None else Decimal(0)
                ),
                reverse=config.sort == "open_rise_desc",
            )
        allocation = (
            capacity.remaining_principal / len(eligible)
            if buying.allocation == "equal_cash" and eligible
            else buying.budget_yuan / buying.slots
            if buying.allocation == "slots" and buying.slots
            else Decimal(0)
        ).quantize(CENT, rounding=ROUND_FLOOR)
        cash, principal_left = capacity.cash, capacity.remaining_principal
        slots_left = (buying.slots or 0) - len(capacity.occupied)
        for index, value in enumerate(eligible, 1):
            rules, quote = value.rules, value.quote
            reason = ""
            plan = None
            if rules is None or quote is None or quote.book is None or not quote.book.asks:
                reason = "缺少合法报价或规则。"
            else:
                ask = next((level.price for level in quote.book.asks if level.rank == 1), None)
                if ask is None or not ask.is_finite() or ask <= 0 or rules.quantity_step <= 0:
                    reason = "卖一或数量规则不可用。"
                else:
                    price = min(
                        rules.maximum_price,
                        max(
                            rules.minimum_price,
                            (ask * (1 + buying.buy_slippage_pct / 100)).quantize(CENT, rounding=ROUND_CEILING),
                        ),
                    )
                    low, high = 0, int(allocation / price) // rules.quantity_step
                    while low < high:
                        middle = (low + high + 1) // 2
                        principal = price * middle * rules.quantity_step
                        if principal + estimated_fee(principal, buying) <= allocation:
                            low = middle
                        else:
                            high = middle - 1
                    quantity = low * rules.quantity_step
                    principal = price * quantity
                    fee = estimated_fee(principal, buying)
                    if not rules.minimum_quantity <= quantity <= rules.maximum_quantity:
                        reason = "固定金额扣费后数量不满足最低量或单笔上限，不自动拆单。"
                    elif buying.allocation == "slots" and slots_left <= 0:
                        reason = "股池槽位已占满。"
                    elif principal > principal_left:
                        reason = "股池剩余本金不足，不借其他股池预算。"
                    else:
                        plan = BuyPlan(
                            f"{context.operation_id}:plan:{index:08d}",
                            context,
                            value.security,
                            quantity,
                            price,
                            allocation,
                            principal,
                            fee,
                        )
                        cash -= principal + fee
                        principal_left -= principal
                        slots_left -= 1
                        if cash < 0:
                            reason = "最新可用现金不足，保留固定数量供整批预占复核，不临时缩量或重新均分。"
            items[value.security] = BuyItem(value.security, reason or "已形成固定金额买入计划。", plan, value.opening)
        return tuple(items[result.security] for result in screening.candidates)
