"""
xiadan 表格转换及四类账户覆盖，不关联本地委托或进行业务核算。
"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from contracts.common import Exchange, Security, Side
from contracts.terminal import (
    AccountPosition,
    ExternalOrderReference,
    FillEvidence,
    OrderEvidence,
    OrderStatus,
)


class QueryError(ValueError):
    """
    解析失败只携带固定中文说明，不包含账户文本或原始表格。
    """


def parse_table(text: str, required: tuple[str, ...]) -> list[dict[str, str]]:
    """
    校验完整表头和每行列数；有表头的零行表是合法空集合。
    """
    lines = text.strip("\r\n").splitlines()
    if not lines:
        raise QueryError("表格没有表头，不能视为空账户。")
    # 不同终端版本使用“交易市场/市场”“撤消数量/撤单数量”“委托号/合同编号”。
    aliases = {"交易市场": "市场", "撤消数量": "撤单数量", "委托号": "合同编号"}
    headers = [aliases.get(name, name) for name in lines[0].split("\t")]
    trailing = headers[-1] == ""
    if trailing:
        headers.pop()
    if "" in headers or len(set(headers)) != len(headers) or not set(required).issubset(headers):
        raise QueryError("终端表格字段不完整或重复。")
    rows = []
    for line in lines[1:]:
        if not line.strip():
            continue
        values = line.split("\t")
        if trailing and values[-1] == "":
            values.pop()
        if len(values) != len(headers):
            raise QueryError("终端表格行不完整。")
        rows.append(dict(zip(headers, values, strict=True)))
    return rows


def field(row: dict[str, str], *names: str) -> str:
    """
    按终端版本别名读取同一语义列；缺失时拒绝，不补造空值。
    """
    for name in names:
        if name in row and row[name].strip():
            return row[name]
    raise QueryError("终端表格缺少必需字段。")


def number(value: str) -> Decimal:
    """
    金额为元，不把空值或非法数值当零；只接受合法千位分组。
    """
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", value.strip()):
        raise QueryError("终端数量或金额无效。")
    try:
        result = Decimal(value.replace(",", "").strip())
    except InvalidOperation:
        raise QueryError("终端数量或金额无效。") from None
    if not result.is_finite() or result < 0:
        raise QueryError("终端数量或金额无效。")
    return result


def shares(value: str) -> int:
    """
    表格数量单位为股，拒绝非整数及单位文本。
    """
    result = number(value)
    if result != result.to_integral_value():
        raise QueryError("终端股数必须为整数。")
    return int(result)


def security(row: dict[str, str]) -> Security:
    """
    市场必须来自显式表列，不能只靠证券代码猜测交易所。
    """
    exchanges = {
        "深圳": Exchange.SZ,
        "上海": Exchange.SH,
        "北京": Exchange.BJ,
        "SZ": Exchange.SZ,
        "SH": Exchange.SH,
        "BJ": Exchange.BJ,
        "深圳Ａ股": Exchange.SZ,
        "上海Ａ股": Exchange.SH,
        "北京Ａ股": Exchange.BJ,
    }
    code = row["证券代码"]
    exchange = exchanges.get(row["市场"])
    if not re.fullmatch(r"[0-9]{6}", code) or exchange is None:
        raise QueryError("终端证券身份或市场不明确。")
    return Security(exchange, code)


def direction(value: str) -> Side:
    """
    只转换已知普通股票买卖方向。
    """
    if value in ("买入", "证券买入"):
        return Side.BUY
    if value in ("卖出", "证券卖出"):
        return Side.SELL
    raise QueryError("终端操作方向无法确认。")


def row_date(value: str) -> date:
    """
    日期必须明确提供，成交原委托日不能用查询日补写。
    """
    try:
        if not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        raise QueryError("终端日期无效或缺失。") from None


def reference(row: dict[str, str], account_id: str, day: date) -> ExternalOrderReference:
    """
    合同号按原文保留，禁止修剪或数值化。

    当前终端“当日委托”没有原委托日期列，该页本身即当日委托；只有明确给出
    委托日期时才以该日期覆盖，且必须与查询日一致。
    """
    contract = field(row, "合同编号", "委托号")
    if contract != contract.strip() or not re.fullmatch(r"[a-zA-Z0-9_-]+", contract):
        raise QueryError("终端合同号无效或缺失。")
    order_day = row_date(row["委托日期"]) if row.get("委托日期", "").strip() else day
    if order_day != day:
        raise QueryError("终端原单日期与查询日不一致。")
    return ExternalOrderReference(account_id, order_day, contract)


def positions(text: str) -> tuple[AccountPosition, ...]:
    """
    转换完整账户持仓，不按本系统持仓筛选。
    """
    result = []
    for row in parse_table(text, ("证券代码", "市场", "股票余额", "可用余额")):
        item = AccountPosition(security(row), shares(row["股票余额"]), shares(row["可用余额"]))
        if item.sellable_quantity > item.quantity or any(old.security == item.security for old in result):
            raise QueryError("持仓可卖数量无效或证券重复。")
        result.append(item)
    return tuple(result)


def _status(row: dict[str, str], quantity: int, filled: int, cancelled: int) -> OrderStatus:
    """
    以数量和撤单数为主、备注为辅判断状态；未知备注不提升为已受理。
    """
    note = field(row, "备注", "状态") if row.get("备注", "").strip() or row.get("状态", "").strip() else ""
    if filled == quantity:
        return OrderStatus.FILLED
    if cancelled > 0 and cancelled == quantity - filled:
        return OrderStatus.CANCELLED
    if "废单" in note or "拒绝" in note:
        return OrderStatus.REJECTED
    if filled > 0:
        return OrderStatus.PARTIALLY_FILLED
    # 部分撤单后剩余数量仍在场内，不能因为备注含“撤”就当作终结。
    if cancelled > 0 or note in ("已报", "未成交", "已确认", "已受理"):
        return OrderStatus.ACCEPTED
    return OrderStatus.UNKNOWN


def orders(text: str, account_id: str, day: date) -> tuple[OrderEvidence, ...]:
    """
    转换所有外部原单，未知备注保留未知，不自行计算归属和费用。

    :param text: “当日委托”页原始制表符表格。
    :param account_id: 已在窗口核对的完整资金账号。
    :param day: 本次当日表对应的查询日。
    """
    result = []
    required = (
        "证券代码",
        "市场",
        "操作",
        "合同编号",
        "委托数量",
        "成交数量",
        "委托价格",
        "撤单数量",
    )
    for row in parse_table(text, required):
        # 本系统只核对普通股票买卖；融资融券、申购等其它业务不进入本地原单。
        if row["操作"] not in ("买入", "卖出", "证券买入", "证券卖出"):
            continue
        ref = reference(row, account_id, day)
        quantity = shares(row["委托数量"])
        filled = shares(row["成交数量"])
        cancelled = shares(row["撤单数量"]) if row.get("撤单数量", "").strip() else 0
        price = number(row["委托价格"])
        if quantity <= 0 or price <= 0 or filled + cancelled > quantity:
            raise QueryError("当日原单数量或限价无效。")
        amount = number(row["成交金额"]) if row.get("成交金额", "").strip() else None
        if amount is not None and (filled == 0) != (amount == 0):
            raise QueryError("委托成交金额无效。")
        if any(old.reference == ref for old in result):
            raise QueryError("委托表包含重复合同号。")
        result.append(
            OrderEvidence(
                ref,
                security(row),
                direction(row["操作"]),
                quantity,
                price,
                filled,
                amount,
                filled == quantity,
                _status(row, quantity, filled, cancelled),
                cancelled,
            )
        )
    return tuple(result)


def fills(text: str, account_id: str, day: date, orders: tuple[OrderEvidence, ...] = ()) -> tuple[FillEvidence, ...]:
    """
    只提取逐笔成交事实；账本用固定规则计费，不读取券商手续费。

    当前“当日成交”表没有交易市场列，证券身份和方向必须由同一合同号的
    当日报单取得；找不到原单时拒绝，不按六位代码猜测交易所。

    :param text: “当日成交”页原始制表符表格。
    :param orders: 同次“当日委托”解析结果，用于补齐证券身份和方向。
    """
    by_contract = {item.reference.contract_number: item for item in orders}
    result = []
    required = ("证券代码", "操作", "合同编号", "成交编号", "成交数量", "成交金额")
    for row in parse_table(text, required):
        if row["操作"] not in ("买入", "卖出", "证券买入", "证券卖出"):
            continue
        contract = field(row, "合同编号", "委托号")
        if contract != contract.strip() or not re.fullmatch(r"[a-zA-Z0-9_-]+", contract):
            raise QueryError("成交合同号无效或缺失。")
        ref = ExternalOrderReference(account_id, day, contract)
        original = by_contract.get(contract)
        if original is not None:
            security_id, side = original.security, direction(row["操作"])
            if security_id.code != row["证券代码"] or side != original.side:
                raise QueryError("成交与原单证券或方向不一致。")
        elif row.get("市场", "").strip():
            security_id, side = security(row), direction(row["操作"])
        else:
            raise QueryError("成交表缺少可关联原单或明确市场。")
        fill_day = row_date(row["成交日期"]) if row.get("成交日期", "").strip() else day
        fill_id = field(row, "成交编号")
        quantity = shares(row["成交数量"])
        amount = number(row["成交金额"])
        if fill_day != day or fill_id != fill_id.strip() or quantity <= 0 or amount <= 0:
            raise QueryError("成交日期、编号、股数或金额无效。")
        item = FillEvidence(ref, fill_day, fill_id, security_id, side, quantity, amount, None)
        if any((old.reference, old.fill_date, old.fill_id) == (ref, fill_day, fill_id) for old in result):
            raise QueryError("成交表包含重复身份。")
        result.append(item)
    return tuple(result)
