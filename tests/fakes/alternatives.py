"""
独立实现的候选、筛选、行情和终端替身，验证替换无需修改核心。
"""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from contracts.common import Deadline, RunContext, Security
from contracts.configuration import ConfigurationSnapshot
from contracts.factors import CandidateScreening, FactorResult, FactorVerdict, ScreeningResult
from contracts.market import (
    BookLevel,
    CalendarRequest,
    CalendarResult,
    HistoryRequest,
    HistoryResult,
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
from contracts.pools import CandidateBatch
from contracts.terminal import (
    AccountSnapshot,
    CancelRequest,
    CloseResult,
    EvidenceKind,
    ExternalOrderReference,
    FeatureAvailability,
    LateEvidence,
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


@dataclass
class PublishedCandidates:
    """
    返回预发布的独立批次，模拟另一个候选协议实现。
    """

    batch: CandidateBatch

    def acquire(self, snapshot: ConfigurationSnapshot, trading_date: date) -> CandidateBatch:
        """
        复用预发布的完整批次。
        """
        return self.batch


class ThresholdScreening:
    """
    独立筛选实现消费相同配置与行情合同。
    """

    def screen(
        self, context: RunContext, batch: CandidateBatch, snapshot: ConfigurationSnapshot, market: Market
    ) -> ScreeningResult:
        """
        按显式最大开盘涨幅筛选，保留全部候选及解释。
        """
        candidates = []
        for candidate in batch.candidates:
            inputs = market.snapshot(candidate.security, context.trading_date)
            factors = []
            for configuration in snapshot.factors:
                if not configuration.enabled:
                    continue
                verdict = FactorVerdict.UNCOMPUTABLE
                if inputs.valid and inputs.opening_rise is not None:
                    verdict = (
                        FactorVerdict.PASS
                        if inputs.opening_rise <= dict(configuration.parameters)["maximum"]
                        else FactorVerdict.REJECT
                    )
                factors.append(
                    FactorResult(
                        configuration.factor_id,
                        verdict,
                        inputs.opening_rise,
                        configuration.parameters,
                        "开盘涨幅 ≤ maximum",
                        "独立离线实现",
                        inputs.evidence,
                    )
                )
            verdict = FactorVerdict.PASS
            if any(item.verdict == FactorVerdict.REJECT for item in factors):
                verdict = FactorVerdict.REJECT
            elif any(item.verdict == FactorVerdict.UNCOMPUTABLE for item in factors):
                verdict = FactorVerdict.UNCOMPUTABLE
            candidates.append(CandidateScreening(candidate.security, verdict, tuple(factors)))
        return ScreeningResult(context, tuple(candidates))


@dataclass
class PublishedMarket:
    """
    从另一种已标准化数据集提供行情，不依赖默认行情替身。
    """

    value: MarketSnapshot

    def is_trading_date(self, trading_date: date) -> bool:
        """
        只承认数据集确认的日期。
        """
        return trading_date == self.value.trading_date

    def snapshot(self, security: Security, trading_date: date) -> MarketSnapshot:
        """
        返回已发布标准数据，日期与证券仍由核心核验。
        """
        return replace(self.value, security=security)

    def quote(self, request: QuoteRequest, deadline: Deadline, *, refresh: bool = False) -> QuoteResult:
        """
        独立标准数据集提供完整实时合同，不由核心推导日期和阶段。
        """
        original = self.value.evidence[0]
        evidence = QuoteEvidence(
            original.source_id,
            request.trading_date,
            original.source_time,
            original.fetched_at,
            original.fetched_monotonic,
            original.version,
            "1",
            "原生日期",
            "morning",
            True,
        )
        fields = (
            QuoteValue(QuoteField.LAST, self.value.ask_price, (evidence,), True),
            QuoteValue(QuoteField.TRADING, True, (evidence,), True),
        )
        level = BookLevel(1, self.value.ask_price, Decimal(10000))
        return QuoteResult(request, fields, OrderBook(1, (level,), (level,), (evidence,), True), ResultStatus.AVAILABLE)

    def opening(self, request: OpeningRequest, deadline: Deadline, *, refresh: bool = False) -> OpeningResult:
        """
        独立替身未提供固定开盘，明确拒绝该需求。
        """
        raise RuntimeError("该数据集未提供开盘。")

    def history(self, request: HistoryRequest, deadline: Deadline, *, refresh: bool = False) -> HistoryResult:
        """
        独立替身未提供历史。
        """
        raise RuntimeError("该数据集未提供历史。")

    def calendar(self, request: CalendarRequest, deadline: Deadline, *, refresh: bool = False) -> CalendarResult:
        """
        独立替身未提供区间日历。
        """
        raise RuntimeError("该数据集未提供区间日历。")


class PublishedTerminal:
    """
    独立终端实现使用外部标准事实夹具，不继承默认模拟终端。
    """

    def __init__(self, account: AccountSnapshot, result: QueryResult) -> None:
        self.account_value = account
        self.result = result
        self.sent: list[SubmitRequest] = []

    @property
    def account_id(self) -> str:
        """
        账户来自显式注入的离线资金夹具。
        """
        return self.account_value.account_id

    def account(self, trading_date: date, *, call: TerminalCall | None = None) -> AccountSnapshot:
        """
        返回同一绑定账户的夹具证据。
        """
        return self.account_value

    def submit(self, request: SubmitRequest, *, call: TerminalCall | None = None) -> SendEvidence:
        """
        记录单次模拟发送，仅返回回显，不能据此核算持仓。
        """
        self.sent.append(request)
        return SendEvidence(
            SendStatus.ECHO, ExternalOrderReference(self.account_id, request.order_date, "00001"), "独立离线终端回显"
        )

    def query(self, order_date: date | QueryRequest, *, call: TerminalCall | None = None) -> QueryResult:
        """
        返回原委托日的外部成交夹具。
        """
        day = order_date.trading_date if isinstance(order_date, QueryRequest) else order_date
        coverage = tuple(
            QueryCoverage(kind, day, self.account_value.started_at, self.account_value.completed_at, True)
            for kind in EvidenceKind
        )
        return replace(self.result, account=self.account_value, coverage=coverage)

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
