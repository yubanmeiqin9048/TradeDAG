"""
将真实 xiadan 查询适配到新账本账户合同；不复用旧 Core 或手填账户余额。
"""

from zoneinfo import ZoneInfo

from contracts.common import Clock, Deadline
from contracts.terminal import EvidenceKind, OrderStatus, Terminal, TerminalCall
from contracts.trading_units import AccountAssets, AccountHolding, AccountUnavailable
from contracts.workbench import ConnectionState


class WorkbenchAccountTerminal:
    """
    包装一个绑定账户终端并持有其生命周期；真实和假窗口使用同一转换。
    """

    def __init__(self, terminal: Terminal, clock: Clock) -> None:
        self.terminal, self.clock = terminal, clock

    def status(self) -> ConnectionState:
        """
        只读最近能力观察，不探测终端。
        """
        capabilities = self.terminal.capabilities()
        return ConnectionState.AVAILABLE if capabilities.state == "available" else ConnectionState.LIMITED

    def close(self, deadline: Deadline) -> bool:
        """
        底层实际退出才允许工作台释放数据库。
        """
        return self.terminal.close(call=TerminalCall(deadline.expires_at)).closed

    def query_account(self, deadline: Deadline) -> AccountAssets:
        """
        读取同次 query.positions，资金、持仓和委托覆盖独立于券商费用字段。
        """
        try:
            day = self.clock.now().astimezone(ZoneInfo("Asia/Shanghai")).date()
            result = self.terminal.query(day, call=TerminalCall(deadline.expires_at))
            required = {EvidenceKind.FUNDS, EvidenceKind.POSITIONS, EvidenceKind.ORDERS}
            coverage = {item.kind for item in result.coverage if item.complete and item.trading_date == day}
            account = result.account
            if account is None or account.available_cash is None or not required <= coverage:
                raise AccountUnavailable("资金、持仓或委托查询不完整，请核对终端后重新查询。")
            if result.account_id != self.terminal.account_id or account.account_id != result.account_id:
                raise AccountUnavailable("终端账户身份不匹配。")
            return AccountAssets(
                account_id=account.account_id,
                trading_date=day,
                started_at=account.started_at,
                completed_at=account.completed_at,
                available_cash=account.available_cash,
                positions=tuple(
                    AccountHolding.model_validate(
                        {
                            "market": item.security.exchange.value,
                            "code": item.security.code,
                            "quantity": item.quantity,
                            "sellable_quantity": item.sellable_quantity,
                        }
                    )
                    for item in result.positions
                ),
                unsettled_orders=any(
                    item.status == OrderStatus.UNKNOWN
                    or (item.status not in {OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED})
                    for item in result.orders
                ),
            )
        except AccountUnavailable:
            raise
        # 外部窗口、SDK 和模型校验错误统一脱敏。
        except Exception:  # noqa: BLE001
            raise AccountUnavailable("账户读取失败或证券不在沪深普通 A 股范围，请核对终端。") from None
