from datetime import date, datetime

from tradedag_sdk import ConfigField, ConfigValue, PluginContext, Problem, Rejected
from tradedag_sdk import Plugin as BasePlugin
from tradedag_sdk.terminal import (
    AccountEvidence,
    ActivityEvidence,
    ExternalOrderRef,
    OrderRequest,
    QueryEvidence,
    SendEvidence,
    SendGate,
    StopSignal,
    TerminalCapability,
)


class _DemoTerminal(TerminalCapability):
    def __init__(self, account_id: str) -> None:
        self._account_id = account_id

    @property
    def account_id(self) -> str:
        return self._account_id

    def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
        del deadline, stop
        raise Rejected(Problem("unsupported", "示例尚未实现账户资产读取"))

    def activity(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ActivityEvidence:
        del start_date, end_date, deadline, stop
        raise Rejected(Problem("unsupported", "示例尚未实现完整账户活动采集"))

    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
        del request, gate
        return SendEvidence("not_sent", None, "开发示例不会发送任何真实委托")

    def query(
        self,
        reference: ExternalOrderRef,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> QueryEvidence:
        del reference, deadline, stop
        return QueryEvidence()

    def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
        del request, gate
        return SendEvidence("not_sent", reference, "开发示例不会发送任何真实撤单")


class Plugin(BasePlugin):
    def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
        super().__init__(config, context)
        self._terminal: _DemoTerminal | None = None

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (ConfigField("account_id", "资金账号", "text", "用于示例核验的资金账号"),)

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        account_id = str(config["account_id"]).strip()
        if not account_id:
            raise ValueError("资金账号不能为空")
        return {"account_id": account_id}

    def start(self) -> None:
        self._terminal = _DemoTerminal(str(self.config["account_id"]))

    def capability(self, capability_id: str) -> object | None:
        if capability_id == "terminal":
            return self._terminal
        return None

    def close(self) -> None:
        self._terminal = None
