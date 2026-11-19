"""
绑定账户的统一 xiadan 终端，协议转换与会话串行不涉及本地归属和核算。
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from threading import Condition, Event, Thread

from contracts.common import Clock
from contracts.terminal import (
    AccountSnapshot,
    CancelRequest,
    CloseResult,
    EvidenceKind,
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
from terminal.config import XiadanConfig
from terminal.xiadan import queries
from terminal.xiadan.commands import BeforeSendError, CommandContext, cancel_command, response_evidence, submit_command
from terminal.xiadan.win32 import WindowControl, XiadanWindows


@dataclass
class _Work:
    operation: str
    request_id: str
    context: CommandContext
    result: SendEvidence | QueryResult | CloseResult | None = None
    done: bool = False
    timed_out: bool = False


class SystemClock:
    """
    生产墙钟及单调时钟，不在构造阶段执行外部工作。
    """

    def now(self) -> datetime:
        """
        返回带时区墙钟。
        """
        return datetime.now(UTC)

    def monotonic(self) -> float:
        """
        返回单调秒数。
        """
        return time.monotonic()


class XiadanTerminal:
    """
    一个实例拥有同一账户全部命令、查询和资源；构造不探测外部窗口。
    """

    def __init__(
        self, config: XiadanConfig, *, windows: WindowControl | None = None, clock: Clock | None = None
    ) -> None:
        self._config = config
        self._windows = (
            windows if windows is not None else XiadanWindows(config.path) if config.path is not None else None
        )
        self._clock = clock or SystemClock()
        self._condition = Condition()
        self._stopping = Event()
        self._closed = False
        self._active: _Work | None = None
        self._late: list[LateEvidence] = []
        self._observed_at: float | None = None
        self._query_available: set[TerminalFeature] = set()
        self._query_reasons: dict[TerminalFeature, str] = {}
        self._observation_failed = False
        self._query_observed = False

    @property
    def account_id(self) -> str:
        """
        返回固定绑定账户。
        """
        return self._config.account_id

    def submit(self, request: SubmitRequest, *, call: TerminalCall | None = None) -> SendEvidence:
        """
        单次提交，回显不提升为受理，任何不确定结果都不重试。
        """
        return self._command(request, call)

    def cancel(self, request: CancelRequest, *, call: TerminalCall | None = None) -> SendEvidence:
        """
        单次撤单，不能凭回显宣称余量已经撤销。
        """
        return self._command(request, call)

    def _command(self, request: SubmitRequest | CancelRequest, call: TerminalCall | None) -> SendEvidence:
        call = self._call(call)
        context = CommandContext(call, self._clock, lambda: not self._stopping.is_set())
        operation = "submit" if isinstance(request, SubmitRequest) else "cancel"
        request_id = request.order_id if isinstance(request, SubmitRequest) else request.action_id
        work = _Work(operation, request_id, context)
        result = self._run(work, lambda: self._send(request, context))
        if isinstance(result, SendEvidence):
            return result
        return SendEvidence(
            SendStatus.UNKNOWN if context.expire() else SendStatus.NOT_SENT,
            request.reference if isinstance(request, CancelRequest) and context.dispatched else None,
            "等待超时或会话停止；可能发送的动作须核对，禁止自动重发。",
        )

    def _send(self, request: SubmitRequest | CancelRequest, context: CommandContext) -> SendEvidence:
        day = self._clock.now().astimezone(queries.SHANGHAI).date()
        try:
            context.check()
            if self._windows is None:
                raise BeforeSendError("尚未配置窗口连接，确定未发送。")
            command = (
                submit_command(request, self.account_id, day)
                if isinstance(request, SubmitRequest)
                else cancel_command(request, self.account_id, day)
            )
            identity = self._windows.identity(context)
            if identity.account_id != self.account_id or identity.trading_date != day:
                with self._condition:
                    self._observed_at = None
                    self._query_available.clear()
                    self._observation_failed = True
                raise BeforeSendError("账户身份或日期未确认，尚未发送。")
            with self._condition:
                self._observed_at = self._clock.monotonic()
                self._observation_failed = False
            if isinstance(request, CancelRequest):
                context.check()
                current = queries.orders(self._windows.table("当日委托", context), self.account_id, day)
                matches = [item for item in current if item.reference == request.reference]
                if len(matches) != 1 or (
                    matches[0].security != request.security
                    or matches[0].side != request.side
                    or matches[0].quantity != request.quantity
                    or matches[0].limit_price != request.limit_price
                ):
                    raise BeforeSendError("撤单原单证券、方向、数量或价格不匹配，尚未发送。")
                if self._windows.identity(context) != identity:
                    raise BeforeSendError("撤单前账户身份发生变化，尚未发送。")
            raw = self._windows.send(command, context)
            if not context.dispatched:
                return SendEvidence(SendStatus.UNKNOWN, None, "底层未提供发送点证据，须独立查询核对。")
            return response_evidence(
                raw, self.account_id, day, request.reference if isinstance(request, CancelRequest) else None
            )
        except BeforeSendError:
            return SendEvidence(
                SendStatus.UNKNOWN if context.dispatched else SendStatus.NOT_SENT,
                None,
                "发送点之后未确认结果。" if context.dispatched else "发送点之前已停止，确定未发送。",
            )
        # Windows 和第三方边界异常不可泄漏原文，也不能被猜测为安全未发送。
        except Exception:  # noqa: BLE001
            return SendEvidence(SendStatus.UNKNOWN, None, "底层命令结果未确认，不能自动重发。")

    def query(self, order_date: date | QueryRequest, *, call: TerminalCall | None = None) -> QueryResult:
        """
        查询本次四类外部事实，历史能力独立声明。
        """
        request = order_date if isinstance(order_date, QueryRequest) else QueryRequest(order_date)
        if (request.history_start is None) != (request.history_end is None) or (
            request.history_start is not None
            and request.history_end is not None
            and request.history_start > request.history_end
        ):
            raise ValueError("历史查询必须提供有效的完整起止范围。")
        call = self._call(call)
        context = CommandContext(call, self._clock, lambda: not self._stopping.is_set())
        work = _Work("query", request.request_id, context)
        started = self._clock.monotonic()
        result = self._run(work, lambda: self._query(request, context))
        if isinstance(result, QueryResult):
            if result.account is not None and not queries.valid_time(
                result.account.started_at,
                result.account.completed_at,
                self._clock.now(),
                request.trading_date,
                self._clock.monotonic() - started,
            ):
                return replace(
                    result,
                    complete=False,
                    reason="本次账户证据已过期或跨日。",
                    account=replace(result.account, complete=False, reason="本次账户证据已过期或跨日。"),
                    coverage=tuple(
                        replace(part, complete=False, reason="本次账户证据已过期或跨日。") for part in result.coverage
                    ),
                )
            return result
        return queries.failed_result(self.account_id, request, self._clock.now(), "账户查询等待超时或会话已停止。")

    def account(self, trading_date: date, *, call: TerminalCall | None = None) -> AccountSnapshot:
        """
        从同一次四类查询取得账户准入证据；任一必需部分失败则不可用于交易。
        """
        result = self.query(QueryRequest(trading_date, request_id=call.request_id if call else ""), call=call)
        assert result.account is not None
        return result.account

    def _call(self, call: TerminalCall | None) -> TerminalCall:
        return call or TerminalCall(self._clock.monotonic() + self._config.timeout_seconds)

    def _run(
        self, work: _Work, function: Callable[[], SendEvidence | QueryResult | CloseResult], *, closing: bool = False
    ) -> SendEvidence | QueryResult | CloseResult | None:
        with self._condition:
            while self._active is not None:
                if work.context.remaining() <= 0 or (self._stopping.is_set() and not closing):
                    return None
                self._condition.wait(work.context.remaining())
            if work.context.remaining() <= 0 or (self._stopping.is_set() and not closing):
                return None
            if closing and self._closed:
                return CloseResult(True)
            self._active = work

            def execute() -> None:
                try:
                    work.result = function()
                finally:
                    with self._condition:
                        work.done = True
                        if work.timed_out and isinstance(work.result, (SendEvidence, QueryResult)):
                            self._late.append(LateEvidence(work.operation, work.request_id, work.result))
                        self._active = None
                        self._condition.notify_all()

            Thread(target=execute, name=f"xiadan-{work.operation}", daemon=False).start()
            while not work.done:
                if work.context.remaining() <= 0:
                    work.context.expire()
                    work.timed_out = True
                    return None
                self._condition.wait(work.context.remaining())
            return work.result

    def close(self, *, call: TerminalCall | None = None) -> CloseResult:
        """
        先禁止新工作，底层在途退出后才释放资源；超时明确尚未关闭。
        """
        self._stopping.set()
        with self._condition:
            if self._closed:
                return CloseResult(True)
            self._condition.notify_all()
        context = CommandContext(self._call(call), self._clock, lambda: True)

        def cleanup() -> CloseResult:
            try:
                if self._windows is not None:
                    self._windows.close()
                with self._condition:
                    self._closed = True
                return CloseResult(True)
            # 清理异常必须保留尚未关闭状态，入口继续持有资源。
            except Exception:  # noqa: BLE001
                return CloseResult(False, "终端资源清理失败，尚未关闭。")

        result = self._run(_Work("close", "", context), cleanup, closing=True)
        return result if isinstance(result, CloseResult) else CloseResult(False, "仍有在途工作或清理未退出，尚未关闭。")

    def drain_late_evidence(self) -> tuple[LateEvidence, ...]:
        """
        取走迟到证据供入口可靠保存，不启动任何后续动作。
        """
        with self._condition:
            result = tuple(self._late)
            self._late.clear()
            return result

    def capabilities(self) -> TerminalCapabilities:
        """
        只读会话诊断，不探测窗口；五秒观测有效期不等于终端连接已断开。
        """
        with self._condition:
            query_available = self._query_available.copy()
            query_reasons = self._query_reasons.copy()
            state = (
                "unconfigured"
                if self._windows is None
                else "stopped"
                if self._stopping.is_set()
                else "busy"
                if self._active is not None
                else "unavailable"
                if self._observation_failed
                else "not_queried"
                if self._observed_at is None
                else "stale"
                if not 0 <= self._clock.monotonic() - self._observed_at <= 5
                else "partial"
                if self._query_observed and len(query_available) < len(EvidenceKind)
                else "available"
            )
        message = {
            "unconfigured": "交易终端未启用或未配置路径，请在设置中配置并重启。",
            "stopped": "终端会话已停止，请重新启动程序。",
            "busy": "终端正在处理任务，请等待本次操作完成。",
            "unavailable": "最近一次终端账户或日期校验失败，请检查登录、账户及弹窗后重新查询。",
            "partial": "终端会话可用，但最近一次账户查询有部分证据不完整，请查看单项原因并重新查询。",
            "not_queried": "本次启动后尚未查询终端；可发起只读账户查询确认状态。",
            "stale": "最近终端观测已超过五秒，并不表示连接已断开；请重新查询取得当前证据。",
            "available": "最近终端观测有效；发送与撤单仍按本次账户、日期和市场规则校验。",
        }[state]
        features = tuple(
            FeatureAvailability(
                feature,
                feature != TerminalFeature.HISTORY,
                state in ("available", "partial")
                and (
                    feature in (TerminalFeature.BUY, TerminalFeature.SELL, TerminalFeature.CANCEL)
                    or feature in query_available
                ),
                "历史范围不支持。"
                if feature == TerminalFeature.HISTORY
                else message
                if state not in ("available", "partial")
                else query_reasons.get(feature) or "最近一次查询未取得本项完整证据，请重新查询。"
                if feature not in (TerminalFeature.BUY, TerminalFeature.SELL, TerminalFeature.CANCEL)
                and feature not in query_available
                else "最近观测有效，使用前仍须按本次操作复核。",
            )
            for feature in TerminalFeature
        )
        return TerminalCapabilities("xiadan", "2023.03.30.0/contract-1", self.account_id, features, state, message)

    def _query(self, request: QueryRequest, context: CommandContext) -> QueryResult:
        day = request.trading_date
        start, mono = self._clock.now(), self._clock.monotonic()
        coverage = []
        cash = None
        position_rows, order_rows, fill_rows = (), (), ()
        try:
            context.check()
            if self._windows is None:
                raise queries.QueryError("未配置终端窗口。")
            identity = self._windows.identity(context)
            if identity.account_id != self.account_id or identity.trading_date != day:
                raise queries.QueryError("终端账户身份或查询日期不匹配。")
        # 身份读取包含 Windows/第三方异常，统一脱敏并阻止账户准入。
        except Exception:  # noqa: BLE001
            with self._condition:
                self._observed_at = None
                self._query_available.clear()
                self._observation_failed = True
                self._query_observed = True
            return queries.failed_result(
                self.account_id,
                request,
                start,
                "终端完整账户身份或查询日期未确认，须检查窗口是否提供完整资金账号和交易日期。",
            )
        for kind in EvidenceKind:
            part_start = self._clock.now()
            complete, reason = True, ""
            try:
                context.check()
                if self._windows.identity(context) != identity:
                    raise queries.QueryError("查询期间账户身份或日期发生变化。")
                if kind == EvidenceKind.FUNDS:
                    cash = queries.number(self._windows.balance(context))
                elif kind == EvidenceKind.POSITIONS:
                    position_rows = queries.positions(self._windows.table("资金股票", context))
                elif kind == EvidenceKind.ORDERS:
                    order_rows = queries.orders(self._windows.table("当日委托", context), self.account_id, day)
                else:
                    fill_rows = queries.fills(self._windows.table("当日成交", context), self.account_id, day)
                    if any(item.fee is None for item in fill_rows):
                        complete, reason = False, "成交缺少实际手续费，不能按零核算。"
                if self._windows.identity(context) != identity:
                    raise queries.QueryError("查询期间账户身份或日期发生变化。")
            except queries.QueryError:
                complete, reason = False, "本次表格字段、身份或数值校验失败。"
            # 外部窗口异常统一降级，禁止把失败表格当空集合。
            except Exception:  # noqa: BLE001
                complete, reason = False, "终端查询失败，请检查登录、弹窗和表格。"
            coverage.append(QueryCoverage(kind, day, part_start, self._clock.now(), complete, reason))
        end = self._clock.now()
        if not queries.valid_time(start, end, end, day, self._clock.monotonic() - mono):
            coverage = [
                replace(part, complete=False, reason="账户查询年龄或跨度超过五秒，或发生跨日。") for part in coverage
            ]
        complete = all(part.complete for part in coverage)
        reason = "；".join(part.reason for part in coverage if part.reason)
        account = AccountSnapshot(self.account_id, day, start, end, cash, complete, reason)
        with self._condition:
            self._observed_at = mono
            self._observation_failed = False
            self._query_observed = True
            self._query_available = {TerminalFeature(part.kind.value) for part in coverage if part.complete}
            self._query_reasons = {TerminalFeature(part.kind.value): part.reason for part in coverage if part.reason}
        return QueryResult(
            self.account_id,
            day,
            complete,
            order_rows,
            fill_rows,
            reason,
            account,
            position_rows,
            tuple(coverage),
            queries.history(request),
        )
