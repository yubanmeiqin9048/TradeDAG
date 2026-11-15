"""
独立实现的候选、筛选、行情和终端替身，验证替换无需修改核心。
"""

from dataclasses import dataclass, replace
from datetime import date

from contracts.common import RunContext, Security
from contracts.configuration import ConfigurationSnapshot
from contracts.factors import CandidateScreening, FactorResult, FactorVerdict, ScreeningResult
from contracts.market import Market, MarketSnapshot
from contracts.pools import CandidateBatch
from contracts.terminal import (
    AccountSnapshot,
    CancelRequest,
    CloseResult,
    ExternalOrderReference,
    FeatureAvailability,
    LateEvidence,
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
        return self.result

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
