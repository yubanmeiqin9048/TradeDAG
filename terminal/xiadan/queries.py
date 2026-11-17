"""
xiadan 表格转换及四类账户覆盖，不关联本地委托或进行业务核算。
"""

import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from contracts.common import Exchange, Security, Side
from contracts.terminal import (
    AccountPosition,
    AccountSnapshot,
    EvidenceKind,
    ExternalOrderReference,
    FillEvidence,
    HistoryCoverage,
    OrderEvidence,
    OrderStatus,
    QueryCoverage,
    QueryRequest,
    QueryResult,
)

SHANGHAI = timezone(timedelta(hours=8))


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
    # 当前 Windows 终端导出使用“交易市场”，旧协议夹具使用“市场”。
    headers = ["市场" if name == "交易市场" else name for name in lines[0].split("\t")]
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
    prefixes = {Exchange.SZ: ("00", "30"), Exchange.SH: ("60", "68"), Exchange.BJ: ("43", "83", "87", "92")}
    if not code.startswith(prefixes[exchange]):
        raise QueryError("终端证券代码与普通股票市场不一致。")
    return Security(exchange, code, True)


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


def reference(row: dict[str, str], account_id: str) -> ExternalOrderReference:
    """
    合同号按原文保留，禁止修剪或数值化。
    """
    contract = row["合同编号"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", contract):
        raise QueryError("终端合同号无效或缺失。")
    return ExternalOrderReference(account_id, row_date(row["委托日期"]), contract)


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


def orders(text: str, account_id: str, day: date) -> tuple[OrderEvidence, ...]:
    """
    转换所有外部原单，未知备注保留未知，不自行计算归属和费用。
    """
    result = []
    required = (
        "证券代码",
        "市场",
        "操作",
        "合同编号",
        "委托日期",
        "委托数量",
        "成交数量",
        "委托价格",
        "备注",
        "撤消数量",
        "成交金额",
    )
    for row in parse_table(text, required):
        ref = reference(row, account_id)
        quantity, filled, cancelled = shares(row["委托数量"]), shares(row["成交数量"]), shares(row["撤消数量"])
        price, amount = number(row["委托价格"]), number(row["成交金额"])
        if ref.order_date != day or quantity <= 0 or price <= 0 or filled + cancelled > quantity:
            raise QueryError("当日原单日期、数量或限价无效。")
        if (filled == 0) != (amount == 0) or any(old.reference == ref for old in result):
            raise QueryError("委托成交金额无效或合同号重复。")
        note = row["备注"]
        status = OrderStatus.UNKNOWN
        if filled == quantity:
            status = OrderStatus.FILLED
        elif cancelled > 0 and cancelled == quantity - filled:
            status = OrderStatus.CANCELLED
        elif "废单" in note or "拒绝" in note:
            status = OrderStatus.REJECTED
        elif filled > 0:
            status = OrderStatus.PARTIALLY_FILLED
        elif note in ("已报", "未成交", "已确认", "已受理"):
            status = OrderStatus.ACCEPTED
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
                status,
                cancelled,
            )
        )
    return tuple(result)


def fills(text: str, account_id: str, day: date) -> tuple[FillEvidence, ...]:
    """
    缺费用保留 None，不能完成依赖实际费用的核算；完整性由查询层降级。
    """
    result = []
    required = ("证券代码", "市场", "操作", "合同编号", "委托日期", "成交日期", "成交编号", "成交数量", "成交金额")
    for row in parse_table(text, required):
        ref = reference(row, account_id)
        fill_day, fill_id = row_date(row["成交日期"]), row["成交编号"]
        quantity, amount = shares(row["成交数量"]), number(row["成交金额"])
        if fill_day != day or ref.order_date > fill_day or not fill_id or fill_id != fill_id.strip():
            raise QueryError("成交日期或身份无效。")
        if quantity <= 0 or amount <= 0:
            raise QueryError("成交股数或金额无效。")
        fee = number(row["手续费"]) if row.get("手续费") else None
        item = FillEvidence(ref, fill_day, fill_id, security(row), direction(row["操作"]), quantity, amount, fee)
        if any((old.reference, old.fill_date, old.fill_id) == (ref, fill_day, fill_id) for old in result):
            raise QueryError("成交表包含重复身份。")
        result.append(item)
    return tuple(result)


def valid_time(start: datetime, end: datetime, now: datetime, day: date, elapsed: float) -> bool:
    """
    年龄及跨度使用五秒闭区间；带时区墙钟和单调耗时均须有效且不跨日。
    """
    return (
        all(value.tzinfo is not None and value.utcoffset() is not None for value in (start, end, now))
        and all(value.astimezone(SHANGHAI).date() == day for value in (start, end, now))
        and timedelta(0) <= end - start <= timedelta(seconds=5)
        and timedelta(0) <= now - start <= timedelta(seconds=5)
        and 0 <= elapsed <= 5
    )


def failed_result(account_id: str, request: QueryRequest, now: datetime, reason: str) -> QueryResult:
    """
    失败保留各类失败覆盖，空集合不代表账户没有记录。
    """
    coverage = tuple(QueryCoverage(kind, request.trading_date, now, now, False, reason) for kind in EvidenceKind)
    account = AccountSnapshot(account_id, request.trading_date, now, now, None, False, reason)
    return QueryResult(account_id, request.trading_date, False, (), (), reason, account, (), coverage, history(request))


def history(request: QueryRequest) -> HistoryCoverage | None:
    """
    当前 Windows 协议不支持历史，不能用当日覆盖充当历史范围。
    """
    if request.history_start is None or request.history_end is None:
        return None
    return HistoryCoverage(
        request.history_start, request.history_end, None, None, False, "当前 xiadan 协议不支持历史范围。"
    )
