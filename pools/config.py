"""
股池配置的业务边界校验，因子定义通过合同注入。
"""

import re
from decimal import Decimal

from contracts.configuration import FactorConfigurationValidator, PoolConfiguration
from contracts.errors import ContractViolation

SOURCE_IDS = ("auction_long", "morning_star", "auction_alpha", "gold_230", "half_past_ten")


def _require(condition: bool, field: str) -> None:
    if not condition:
        raise ContractViolation(f"{field}：配置值无效，请检查该字段。", fields=(field,))


def _integer(value: int, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _decimal(value: Decimal, minimum: Decimal, maximum: Decimal, *, exclusive: bool = False) -> bool:
    return (
        isinstance(value, Decimal)
        and value.is_finite()
        and (minimum < value <= maximum if exclusive else minimum <= value <= maximum)
    )


def _time(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value) is not None


def _money_precision(value: Decimal) -> bool:
    exponent = value.as_tuple().exponent
    return isinstance(exponent, int) and exponent >= -2


def validate(configuration: PoolConfiguration, factors: FactorConfigurationValidator) -> None:
    """
    校验旧管理字段的相同边界；全部完成后才允许核心激活版本。
    """
    config = configuration
    _require(isinstance(config.name, str) and bool(config.name.strip()) and len(config.name) <= 80, "name")
    _require(_integer(config.processing_order, 1, 9999), "processing_order")
    if config.combinations is None:
        _require(config.source in SOURCE_IDS, "source")
        _require(type(config.polling_enabled) is bool, "polling_enabled")
        _require(_time(config.polling_start), "polling_start")
        _require(_time(config.polling_end) and config.polling_end > config.polling_start, "polling_end")
        _require(_integer(config.polling_interval_seconds, 1, 86400), "polling_interval_seconds")
    _require(config.sort in ("source", "open_rise_asc", "open_rise_desc"), "sort")
    _require(isinstance(config.factors, tuple), "factors")
    seen: set[str] = set()
    for factor in config.factors:
        _require(bool(factor.factor_id) and factor.factor_id not in seen, "factors.factor_id")
        seen.add(factor.factor_id)
        _require(type(factor.enabled) is bool and isinstance(factor.parameters, tuple), "factors")
        keys: set[str] = set()
        for key, value in factor.parameters:
            _require(
                bool(key) and key not in keys and isinstance(value, Decimal) and value.is_finite(), "factors.parameters"
            )
            keys.add(key)
    factors.validate(config.factors)
    buying = config.buying
    if buying is not None:
        _require(
            _decimal(buying.budget_yuan, Decimal(0), Decimal("99999999999999.99"), exclusive=True)
            and _money_precision(buying.budget_yuan),
            "buying.budget_yuan",
        )
        _require(buying.allocation in ("equal_cash", "slots"), "buying.allocation")
        _require(buying.slots is None or _integer(buying.slots, 1, 9999), "buying.slots")
        _require(buying.allocation != "slots" or buying.slots is not None, "buying.slots")
        _require(_decimal(buying.commission_rate, Decimal(0), Decimal(1)), "buying.commission_rate")
        _require(
            _decimal(buying.minimum_commission_yuan, Decimal(0), Decimal("99999999999999.99"))
            and _money_precision(buying.minimum_commission_yuan),
            "buying.minimum_commission_yuan",
        )
        _require(_decimal(buying.transfer_rate, Decimal(0), Decimal(1)), "buying.transfer_rate")
        _require(bool(buying.fee_basis.strip()) and len(buying.fee_basis) <= 200, "buying.fee_basis")
        _require(_decimal(buying.buy_slippage_pct, Decimal(0), Decimal(100)), "buying.buy_slippage_pct")
    selling = config.selling
    if selling is not None:
        for field, value, maximum in (
            ("take_profit_pct", selling.take_profit_pct, 10000),
            ("stop_loss_pct", selling.stop_loss_pct, 100),
        ):
            _require(value is None or _decimal(value, Decimal(0), Decimal(maximum), exclusive=True), f"selling.{field}")
        _require(
            selling.max_holding_days is None or _integer(selling.max_holding_days, 1, 9999), "selling.max_holding_days"
        )
        _require(_decimal(selling.sell_slippage_pct, Decimal(0), Decimal(100)), "selling.sell_slippage_pct")
        _require(
            selling.auction_discount_pct is None
            or (
                _decimal(selling.auction_discount_pct, Decimal(0), Decimal(100)) and selling.auction_discount_pct < 100
            ),
            "selling.auction_discount_pct",
        )
        if selling.timed is not None:
            _require(_integer(selling.timed.trading_days, 0, 9999), "selling.timed.trading_days")
            _require(
                _time(selling.timed.submit_time) and "09:15" <= selling.timed.submit_time < "15:00",
                "selling.timed.submit_time",
            )
