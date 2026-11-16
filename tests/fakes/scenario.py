"""
隔离单股样例：一万元现金、100 股限价 10 元，成交金额 1000 元、费用 2 元。
"""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from contracts.acceptance import AcceptanceDecision, AcceptanceRequest, CapabilityDecision
from contracts.common import Deadline, Exchange, RunContext, Security, Side
from contracts.configuration import ConfigurationSnapshot, FactorConfiguration
from contracts.errors import ContractViolation
from contracts.execution_rules import (
    BuyingCapacity,
    BuyingInput,
    BuyItem,
    BuyPlan,
    HoldingAge,
    SellingCapacity,
    SellPlan,
)
from contracts.factors import CandidateScreening, FactorResult, FactorVerdict, ScreeningResult
from contracts.lifecycle import ExecutionMode
from contracts.market import (
    BookLevel,
    CalendarRequest,
    CalendarResult,
    HistoryRequest,
    HistoryResult,
    InputEvidence,
    Market,
    MarketSnapshot,
    OpeningRequest,
    OpeningResult,
    OrderBook,
    QuoteEvidence,
    QuoteField,
    QuoteRequest,
    QuoteResult,
    QuoteValue,
    ResultStatus,
)
from contracts.market_rules import (
    EventStatus,
    MarketDecision,
    RuleAuthority,
    RuleEvidence,
    RuleInputs,
    RuleRequest,
)
from contracts.pools import BatchStatus, Candidate, CandidateBatch
from contracts.portfolio import Holding, Ledger, Reservation
from contracts.terminal import (
    AccountSnapshot,
    CancelRequest,
    CloseResult,
    EvidenceKind,
    ExternalOrderReference,
    FeatureAvailability,
    FillEvidence,
    LateEvidence,
    OrderEvidence,
    QueryCoverage,
    QueryRequest,
    QueryResult,
    SendEvidence,
    SendStatus,
    SubmitRequest,
    TerminalCall,
    TerminalCapabilities,
    TerminalFeature,
)
from core.application import Application
from core.send_gate import SynchronizedSendGate
from core.workflow import Workflow
from market_rules.service import MarketRulesService
from tests.fakes.storage import MemoryStorage


class ControlledClock:
    """
    可直接控制的北京墙钟与单调时钟，无后台线程。
    """

    def __init__(self) -> None:
        self.current = datetime(2026, 11, 16, 10, tzinfo=timezone(timedelta(hours=8)))
        self.seconds = 100.0

    def now(self) -> datetime:
        """
        返回可控的带时区墙钟。
        """
        return self.current

    def monotonic(self) -> float:
        """
        返回可控的单调秒数。
        """
        return self.seconds


class FixedCandidates:
    """
    固定完整批次，可替换 batch 模拟候选来源输出。
    """

    def __init__(self, batch: CandidateBatch) -> None:
        self.batch = batch

    def acquire(self, snapshot: ConfigurationSnapshot, trading_date: date) -> CandidateBatch:
        """
        返回显式注入的完整批次。
        """
        return self.batch


class FixedMarket:
    """
    固定确认交易日与行情，按当前时钟生成原始证据。
    """

    def __init__(self, clock: ControlledClock) -> None:
        self.clock = clock
        self.price = Decimal(10)

    def is_trading_date(self, trading_date: date) -> bool:
        """
        仅承认隔离样例确认的交易日。
        """
        return trading_date == date(2026, 11, 16)

    def snapshot(self, security: Security, trading_date: date) -> MarketSnapshot:
        """
        返回固定标准行情及当前时钟的原始证据。
        """
        evidence = InputEvidence(
            "offline-market", trading_date, self.clock.now(), self.clock.now(), self.clock.monotonic(), "market-1", True
        )
        return MarketSnapshot(security, trading_date, self.price, Decimal(1), (evidence,), True)

    def quote(self, request: QuoteRequest, deadline: Deadline, *, refresh: bool = False) -> QuoteResult:
        """
        显式生成完整隔离盘口、逐股日期及阶段证据。
        """
        evidence = QuoteEvidence(
            "offline-market",
            request.trading_date,
            self.clock.now(),
            self.clock.now(),
            self.clock.monotonic(),
            "quote-1",
            "1",
            "原生日期",
            "morning",
            True,
        )
        fields = (
            QuoteValue(QuoteField.LAST, self.price, (evidence,), True),
            QuoteValue(QuoteField.TRADING, True, (evidence,), True),
        )
        level = BookLevel(1, self.price, Decimal(10000))
        return QuoteResult(request, fields, OrderBook(1, (level,), (level,), (evidence,), True), ResultStatus.AVAILABLE)

    def opening(self, request: OpeningRequest, deadline: Deadline, *, refresh: bool = False) -> OpeningResult:
        """
        明确同日已形成开盘，不用候选附价。
        """
        quote = self.quote(QuoteRequest(request.security, request.trading_date), deadline)
        evidence = quote.fields[0].evidence
        return OpeningResult(
            request,
            QuoteValue(QuoteField.OPEN, Decimal("10.1"), evidence, True),
            QuoteValue(QuoteField.PRECLOSE, Decimal(10), evidence, True),
            Decimal(1),
            "opening-1",
            ResultStatus.AVAILABLE,
        )

    def history(self, request: HistoryRequest, deadline: Deadline, *, refresh: bool = False) -> HistoryResult:
        """
        固定样例未提供历史需求。
        """
        raise RuntimeError("隔离样例未提供历史。")

    def calendar(self, request: CalendarRequest, deadline: Deadline, *, refresh: bool = False) -> CalendarResult:
        """
        固定样例未提供区间日历。
        """
        raise RuntimeError("隔离样例未提供区间日历。")


class FixedScreening:
    """
    通过共享行情合同生成完整解释，可控制总体三态。
    """

    def __init__(self) -> None:
        self.verdict = FactorVerdict.PASS
        self.context_override: str | None = None

    def screen(
        self, context: RunContext, batch: CandidateBatch, snapshot: ConfigurationSnapshot, market: Market
    ) -> ScreeningResult:
        """
        消费统一行情，覆盖所有候选并保留显式因子配置。
        """
        results = []
        for candidate in batch.candidates:
            inputs = market.snapshot(candidate.security, context.trading_date)
            factors = tuple(
                FactorResult(
                    item.factor_id,
                    self.verdict,
                    inputs.opening_rise,
                    item.parameters,
                    "开盘涨幅不超过显式阈值",
                    "离线固定样例",
                    inputs.evidence,
                )
                for item in snapshot.factors
                if item.enabled
            )
            results.append(CandidateScreening(candidate.security, self.verdict, factors))
        if self.context_override is not None:
            context = replace(context, snapshot_id=self.context_override)
        return ScreeningResult(context, tuple(results))


class FixedMarketRules:
    """
    显式允许固定区间内买入，不代表真实市场已验收。
    """

    allowed = True

    def evaluate(self, market: MarketSnapshot) -> MarketDecision:
        """
        返回可控的离线市场准入与价格区间。
        """
        return MarketDecision(market.security, market.trading_date, self.allowed, Decimal(9), Decimal(11))

    def evaluate_trade(self, request: RuleRequest) -> MarketDecision:
        """
        完整入口消费真实规则算法，allowed 为离线故障开关。
        """
        decision = MarketRulesService().evaluate_trade(request)
        return replace(
            decision, allowed=decision.allowed and self.allowed, data_valid=decision.data_valid and self.allowed
        )


class FixedRuleInputs:
    """
    显式离线原生证据替身，绝不在生产装配隐式默认无事件。
    """

    def get(self, security: Security, trading_date: date) -> RuleInputs:
        """
        返回隔离样例已给定的边界及无事件证据。
        """
        evidence = RuleEvidence(security, trading_date, "offline-exchange", "1", "fixture", RuleAuthority.EXCHANGE)
        return RuleInputs(
            security,
            trading_date,
            Decimal(9),
            Decimal(11),
            evidence,
            EventStatus.NONE,
            evidence,
            EventStatus.NONE,
            evidence,
        )


class FixedBuyingRules:
    """
    只为固定单股样例计算 100 股计划，真实分配算法由后续票迁入。
    """

    snapshot_override: str | None = None

    def plan(
        self,
        context: RunContext,
        snapshot: ConfigurationSnapshot,
        screening: ScreeningResult,
        market: MarketSnapshot,
        rules: MarketDecision,
        account: AccountSnapshot,
    ) -> BuyPlan | None:
        """
        为通过候选计算固定百股计划，无通过候选返回空值。
        """
        if not screening.candidates or screening.candidates[0].verdict != FactorVerdict.PASS:
            return None
        assert market.ask_price is not None
        if self.snapshot_override is not None:
            context = replace(context, snapshot_id=self.snapshot_override)
        return BuyPlan(f"{context.operation_id}:plan:1", context, market.security, 100, market.ask_price)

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
        保留百股独立算例，同时通过新的整批合同提供解释。
        """
        values = []
        for item, value in zip(screening.candidates, inputs, strict=True):
            reason = value.reason
            if item.security in capacity.blocked:
                reason = "全账户已有持仓或预占。"
            plan = None
            if not reason and item.verdict == FactorVerdict.PASS and value.quote and value.quote.book:
                price = value.quote.book.asks[0].price
                assert price is not None
                planned_context = (
                    replace(context, snapshot_id=self.snapshot_override) if self.snapshot_override else context
                )
                plan = BuyPlan(
                    f"{context.operation_id}:plan:1",
                    planned_context,
                    item.security,
                    100,
                    price,
                    Decimal(1005),
                    price * 100,
                    Decimal(5),
                )
            values.append(BuyItem(item.security, reason or "隔离固定计划", plan, value.opening))
        return tuple(values)


class FixedPortfolio:
    """
    独立已知金额样例的预占及含费用核算，返回新账本而不自行提交。
    """

    def public_budgets(self, ledger, snapshots, account):
        """
        百股最小隔离夹具不声明管理预算能力。
        """
        return ()

    def public_positions(self, ledger, account, calendars, today):
        """
        百股最小隔离夹具不声明管理份额能力。
        """
        return ()

    def buying_capacity(
        self, ledger: Ledger, snapshot: ConfigurationSnapshot, account: AccountSnapshot
    ) -> BuyingCapacity:
        """
        固定样例通过合同计算全账户防重与可用现金。
        """
        assert account.available_cash is not None
        blocked = tuple(item.security for item in (*ledger.holdings, *ledger.reservations))
        return BuyingCapacity(account.available_cash, snapshot.budget, blocked, blocked)

    def reserve(self, ledger: Ledger, snapshot: ConfigurationSnapshot, plan: BuyPlan, order_id: str) -> Ledger:
        """
        固定样例预占 1005 元，关联原计划与执行身份。
        """
        reservation = Reservation(order_id, plan.plan_id, snapshot.pool_id, plan.security, Decimal(1005), 100)
        return replace(ledger, reservations=(*ledger.reservations, reservation))

    def selling_capacity(
        self, ledger: Ledger, pool_id: str, security: Security, ages: tuple[HoldingAge, ...], account: AccountSnapshot
    ) -> SellingCapacity:
        """
        百股买入样例未提供卖出账本，不伪造可卖份额。
        """
        raise ContractViolation("该隔离样例未提供卖出账本。")

    def reserve_sell(self, ledger: Ledger, plan: SellPlan, order_id: str) -> Ledger:
        """
        百股买入样例未提供卖出预占。
        """
        raise ContractViolation("该隔离样例未提供卖出预占。")

    def account_fill(self, ledger: Ledger, plan: BuyPlan | SellPlan, order_id: str, fill: FillEvidence) -> Ledger:
        """
        核算固定完整成交的实际成本，不修改核心维护的成交去重记录。
        """
        assert fill.fee is not None
        cost = fill.amount + fill.fee
        previous = next(
            (
                item
                for item in ledger.holdings
                if item.pool_id == plan.context.pool_id and item.security == plan.security
            ),
            None,
        )
        holding = Holding(plan.context.pool_id, plan.security, fill.quantity, cost)
        if previous is not None:
            holding = replace(holding, quantity=previous.quantity + fill.quantity, cost=previous.cost + cost)
        holdings = tuple(item for item in ledger.holdings if item != previous) + (holding,)
        return replace(
            ledger,
            cash=ledger.cash - cost,
            holdings=holdings,
            reservations=tuple(item for item in ledger.reservations if item.order_id != order_id),
        )


class SimulatedTerminal:
    """
    本地标准外部证据替身，sent 仅记录模拟发送，绝不接触账户。
    """

    account_id = "offline-account"

    def __init__(self, clock: ControlledClock) -> None:
        self.clock = clock
        self.sent: list[SubmitRequest] = []
        self.receipt_status = SendStatus.ACCEPTED
        self.account_complete = True
        self.raise_after_send = False
        self.reference_account = self.account_id
        self.result = QueryResult(self.account_id, clock.now().date(), True, (), ())

    def account(self, trading_date: date, *, call: TerminalCall | None = None) -> AccountSnapshot:
        """
        返回隔离账户的新鲜资金证据。
        """
        return AccountSnapshot(
            self.account_id, trading_date, self.clock.now(), self.clock.now(), Decimal(10000), self.account_complete
        )

    def submit(self, request: SubmitRequest, *, call: TerminalCall | None = None) -> SendEvidence:
        """
        记录模拟发送，可注入发送点之后的异常。
        """
        self.sent.append(request)
        if self.raise_after_send:
            raise TimeoutError("模拟已跨发送点后超时")
        reference = ExternalOrderReference(self.reference_account, request.order_date, f"{len(self.sent):05d}")
        return SendEvidence(self.receipt_status, reference, "离线模拟证据")

    def query(self, order_date: date | QueryRequest, *, call: TerminalCall | None = None) -> QueryResult:
        """
        返回可控的原委托日外部证据。
        """
        result = self.result
        day = order_date.trading_date if isinstance(order_date, QueryRequest) else order_date
        coverage = tuple(
            QueryCoverage(kind, day, self.clock.now(), self.clock.now(), self.account_complete) for kind in EvidenceKind
        )
        return replace(result, order_date=day, account=self.account(day), coverage=coverage)

    def cancel(self, request: CancelRequest, *, call: TerminalCall | None = None) -> SendEvidence:
        """
        最小离线替身不模拟撤单，明确返回未发送。
        """
        return SendEvidence(SendStatus.NOT_SENT, request.reference, "该离线替身未启用撤单。")

    def capabilities(self) -> TerminalCapabilities:
        """
        显式声明隔离替身支持的最小能力，不代表真实终端验收。
        """
        return TerminalCapabilities(
            "offline-fixture",
            "1",
            self.account_id,
            tuple(
                FeatureAvailability(
                    feature,
                    feature not in (TerminalFeature.CANCEL, TerminalFeature.HISTORY),
                    feature not in (TerminalFeature.CANCEL, TerminalFeature.HISTORY),
                )
                for feature in TerminalFeature
            ),
        )

    def close(self, *, call: TerminalCall | None = None) -> CloseResult:
        """
        无外部资源的替身关闭立即完成。
        """
        return CloseResult(True)

    def drain_late_evidence(self) -> tuple[LateEvidence, ...]:
        """
        同步固定替身没有迟到工作。
        """
        return ()

    def publish_fill(self) -> None:
        """
        发布固定百股成交和 2 元实际费用，作为独立核算样例。
        """
        request = self.sent[0]
        reference = ExternalOrderReference(self.account_id, request.order_date, "00001")
        order = OrderEvidence(reference, request.security, Side.BUY, 100, Decimal(10), 100, Decimal(1000), True)
        fill = FillEvidence(
            reference, request.order_date, "fill-1", request.security, Side.BUY, 100, Decimal(1000), Decimal(2)
        )
        self.result = QueryResult(self.account_id, request.order_date, True, (order,), (fill,))


class SimulatedAcceptance:
    """
    显式隔离样例准入，不能作为生产或实机验收结果。
    """

    allowed = True

    def check(self, account_id: str, security: Security, trading_date: date) -> AcceptanceDecision:
        """
        返回仅限隔离样例的可控准入。
        """
        return AcceptanceDecision(account_id, security, trading_date, self.allowed, "仅离线样例")

    def evaluate(self, request: AcceptanceRequest) -> AcceptanceDecision:
        """
        仅显式模拟装配放行，保留完整验收需求；绝不宣称生产通过。
        """
        checks = tuple(
            CapabilityDecision(
                item,
                item.supported,
                item.current_available,
                self.allowed and item.implementation.simulated,
                "offline-evidence",
            )
            for item in request.requirements
        )
        allowed = all(item.accepted and item.supported and item.current_available for item in checks)
        return AcceptanceDecision(
            request.account_id,
            request.security,
            request.trading_date,
            allowed,
            "仅离线样例",
            False,
            checks,
            request.rules,
            request.action,
        )


class Scenario:
    """
    显式装配可逐项替换的能力，无依赖 SDK、数据库或调度库。
    """

    def __init__(self) -> None:
        self.clock = ControlledClock()
        self.security = Security(Exchange.SZ, "000001", True)
        self.snapshot = ConfigurationSnapshot(
            "snapshot-1",
            1,
            "pool-1",
            "source-1",
            Decimal(10000),
            (FactorConfiguration("opening", True, (("maximum", Decimal(2)),)),),
            1,
            True,
        )
        batch = CandidateBatch(
            "batch-1",
            "pool-1",
            "source-1",
            self.clock.now().date(),
            self.clock.now(),
            (Candidate(self.security, 0),),
            BatchStatus.VALID,
        )
        self.candidates = FixedCandidates(batch)
        self.market = FixedMarket(self.clock)
        self.screening = FixedScreening()
        self.rules = FixedMarketRules()
        self.rule_inputs = FixedRuleInputs()
        self.send_gate = SynchronizedSendGate()
        self.buying = FixedBuyingRules()
        self.portfolio = FixedPortfolio()
        self.terminal = SimulatedTerminal(self.clock)
        self.acceptance = SimulatedAcceptance()
        self.storage = MemoryStorage(self.snapshot, Ledger(Decimal(10000)))

    def application(self) -> Application:
        """
        显式注入当前替身创建核心，不启动线程或业务工作。
        """
        workflow = Workflow(
            self.storage,
            self.clock,
            self.candidates,
            self.screening,
            self.market,
            self.rules,
            self.buying,
            self.portfolio,
            self.terminal,
            self.acceptance,
            rule_inputs=self.rule_inputs,
            mode=ExecutionMode.SIMULATION,
            send_gate=self.send_gate,
        )
        return Application(self.storage, self.clock, workflow)
