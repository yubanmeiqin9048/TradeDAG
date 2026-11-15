"""
日线单位及记录完整性验证，非法主记录须整条丢弃后独立补充。
"""

from decimal import Decimal, InvalidOperation

from contracts.market import DailyBar, DailyField, FieldValue

PRICE_FIELDS = (DailyField.OPEN, DailyField.HIGH, DailyField.LOW, DailyField.CLOSE, DailyField.PRECLOSE)


def decimal_value(value: object) -> Decimal | None:
    """
    解析有限十进制值；缺失保留 None，非有限及格式错误抛出 ValueError。
    """
    if value is None or value == "":
        return None
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("行情数值格式非法") from None
    if not result.is_finite():
        raise ValueError("行情数值不是有限值")
    return result


def validate_bar(bar: DailyBar) -> bool:
    """
    校验数量、价格及 OHLC 内部约束；缺字段允许后补，非法字段不能拼接。
    """
    for item in bar.fields:
        value = item.value
        if value is None:
            continue
        if item.field in (DailyField.TRADING, DailyField.IS_ST):
            if not isinstance(value, bool):
                return False
        elif (
            not isinstance(value, Decimal)
            or not value.is_finite()
            or item.field in PRICE_FIELDS
            and value <= 0
            or item.field in (DailyField.VOLUME, DailyField.AMOUNT)
            and value < 0
        ):
            return False
    prices = [bar.get(field).value for field in PRICE_FIELDS[:4]]
    if all(isinstance(value, Decimal) for value in prices):
        opening, high, low, close = prices
        assert isinstance(opening, Decimal) and isinstance(high, Decimal)
        assert isinstance(low, Decimal) and isinstance(close, Decimal)
        if not low <= min(opening, close) <= max(opening, close) <= high:
            return False
    if bar.get(DailyField.TRADING).value is False:
        for field in (DailyField.VOLUME, DailyField.AMOUNT):
            if bar.get(field).value not in (None, Decimal(0)):
                return False
    return True


def equivalent(left: FieldValue, right: FieldValue) -> bool:
    """
    只接受精确相等或来源声明的量化舍入，不设任意容差。
    """
    if left.value == right.value:
        return True
    if not isinstance(left.value, Decimal) or not isinstance(right.value, Decimal):
        return False
    for coarse, fine in ((left, right), (right, left)):
        if not coarse.evidence:
            continue
        evidence = coarse.evidence[0]
        if evidence.quantum is not None and evidence.rounding is not None:
            assert isinstance(coarse.value, Decimal) and isinstance(fine.value, Decimal)
            if fine.value.quantize(evidence.quantum, rounding=evidence.rounding) == coarse.value:
                return True
    return False
