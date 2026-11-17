"""
唯一具体实现选择与注入入口；模拟模式必须显式提供隔离系统边界。
"""

import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import httpx

from acceptance.service import AcceptanceService
from app.config import LocalConfiguration
from app.supervisor import Supervisor
from contracts.acceptance import ImplementationIdentity
from contracts.common import Clock, Deadline, Security
from contracts.core import Core
from contracts.errors import ContractViolation
from contracts.lifecycle import ExecutionMode, RuntimeStorage
from contracts.market_rules import RuleInputProvider, RuleInputs
from contracts.terminal import TerminalCall
from core.application import Application
from core.send_gate import SynchronizedSendGate
from core.workflow import Workflow
from execution_rules.buying import BuyingService
from execution_rules.selling import SellingService
from factors.registry import FactorRegistry
from factors.screening import ScreeningService
from market.adapters.baostock import BaoStockAdapter
from market.adapters.base import MomentResolver
from market.adapters.eltdx import EltdxAdapter
from market.service import MarketService
from market_rules.service import MarketRulesService
from pools.adapters.pool_source import PoolSource
from pools.service import PoolService
from portfolio.service import PortfolioService
from terminal.xiadan.adapter import XiadanTerminal
from terminal.xiadan.win32 import WindowControl


class SystemClock:
    """
    生产单调时钟与带时区墙钟；读取不启动后台。
    """

    def now(self) -> datetime:
        """
        返回 UTC 墙钟，由业务边界显式转换北京时间。
        """
        return datetime.now(UTC)

    def monotonic(self) -> float:
        """
        返回用于总截止和年龄检查的单调秒数。
        """
        return time.monotonic()


@dataclass(frozen=True)
class IsolatedTransports:
    """
    模拟装配只能使用显式隔离传输；不依据具体类型推定模式或独立验收。
    """

    pools: httpx.BaseTransport
    eltdx: Any
    baostock: Any
    windows: WindowControl
    moments: MomentResolver | None = None
    rule_inputs: RuleInputProvider | None = None


class PendingRuleInputs:
    """
    尚无当日权威规则依据时返回明确缺口，不伪造无 IPO/权息状态。
    """

    def get(self, security: Security, trading_date: date) -> RuleInputs:
        """
        同证券同日仅有关联身份，输入充分性与独立验收继续阻断发送。
        """
        return RuleInputs(security, trading_date, None, None)


def assemble_modules(
    config: LocalConfiguration,
    storage: RuntimeStorage,
    clock: Clock,
    gate: SynchronizedSendGate,
    supervisor: Supervisor,
    *,
    isolated: IsolatedTransports | None = None,
) -> Core:
    """
    在目录锁和存储版本通过后构造所选模块；取得资源立即登记以支持部分失败清理。

    :param isolated: 模拟模式必须提供；生产模式拒绝隔离传输，不能借模拟证据开放真实发送。
    :return: 尚未恢复及启动的唯一核心。
    """
    if (config.mode == ExecutionMode.SIMULATION) != (isolated is not None):
        raise ContractViolation("模式与系统边界不匹配；模拟必须明确注入隔离传输。")
    registry = FactorRegistry(config.factor_directory)
    source = PoolSource(config.source, clock, transport=isolated.pools if isolated else None)

    def close_source(deadline: Deadline) -> bool:
        source.close()
        return True

    supervisor.acquire("选股来源", close_source)
    if isolated is None:
        from eltdx import TdxClient
        from eltdx.transport import SocketTransport

        # 单槽传输构造不创建 Rust Engine；关闭探测与心跳，首次业务调用才连接。
        transport = SocketTransport(
            hosts=[f"{config.market.host}:{config.market.port}"] if config.market.host is not None else None,
            timeout=config.operation_timeout_seconds,
            heartbeat_interval=None,
        )
        client = TdxClient(transport=transport, probe_hosts=False, heartbeat_interval=None)
    else:
        client = isolated.eltdx
    primary = EltdxAdapter(client, clock, isolated.moments if isolated else None)
    supervisor.acquire("主行情", primary.close)
    supplement = (
        BaoStockAdapter(isolated.baostock, clock, quota=storage)
        if isolated
        else BaoStockAdapter.from_sdk(clock, quota=storage)
    )
    supervisor.acquire("补充行情", supplement.close, start=supplement.start)
    rules = MarketRulesService()
    market = MarketService(primary, supplement, clock, rules, cache_reader=storage, cache_writer=storage)
    terminal = XiadanTerminal(
        config.terminal, clock=clock, windows=isolated.windows if isolated and config.terminal.configured else None
    )
    supervisor.acquire("交易终端", lambda deadline: terminal.close(call=TerminalCall(deadline.expires_at)).closed)
    supervisor.observe_terminal(terminal)
    screening = ScreeningService(
        registry,
        clock,
        calendar_start=date(1990, 12, 19),
        timeout_seconds=config.operation_timeout_seconds,
    )
    acceptance = AcceptanceService(storage, writer=storage)
    workflow = Workflow(
        storage,
        clock,
        source,
        screening,
        market,
        rules,
        BuyingService(),
        PortfolioService(),
        terminal,
        acceptance,
        rule_inputs=(isolated.rule_inputs if isolated and isolated.rule_inputs else PendingRuleInputs()),
        mode=config.mode,
        send_gate=gate,
        selling=SellingService(),
        calendar_recovery=market,
    )
    return Application(
        storage,
        clock,
        workflow,
        pools=PoolService(source, registry),
        timeout_seconds=config.operation_timeout_seconds,
        catalog=registry,
        evidence=acceptance,
        market_cache=storage,
        identities=(
            ImplementationIdentity("eltdx", "3.3.5", isolated is not None),
            ImplementationIdentity("baostock", "0.9.4", isolated is not None),
            ImplementationIdentity("ordinary-a", "ordinary-a-2026-11-16", isolated is not None),
            ImplementationIdentity("xiadan", "2023.03.30.0/contract-1", isolated is not None),
        ),
    )
