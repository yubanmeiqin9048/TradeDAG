"""
独立账户采集与完整核对模块：统一承接账户活动连续覆盖、共享在途核对、生命周期、退避、阻断与原单跟踪节奏。
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from sqlite3 import DatabaseError
from threading import Lock
from typing import Literal

from contracts.boundaries import capture_untrusted
from contracts.common import BEIJING, Clock, Problem, Rejected, Security
from contracts.execution import Order, OrderEvidence, Plan
from contracts.ledger import (
    AccountBaseline,
    AccountReconciliation,
    AccountRefreshNeeded,
    AccountResourceIssue,
    AccountSnapshot,
    CashSync,
    ExternalFill,
    ExternalOrderRef,
    ReconciliationCheck,
    ReconciliationChecks,
)
from contracts.runtime import ReadTx, WriteTx
from contracts.workbench import TerminalCheckView, TerminalSessionStatus
from diagnostics import logger
from execution_rules.service import CollectionObservation, ResourceRejectionDemand, WorkbenchExecution
from execution_rules.terminal import ActivityCapture, WorkbenchTerminal
from portfolio.external import external_identity
from portfolio.ledger import WorkbenchLedger
from storage.account import AccountStore
from storage.account_state import resource_revision

from .service import AccountService

type ScopeKey = Literal["all", "cash", "holdings"] | Security


class AccountDifference(Rejected):
    """
    核对得到的差异范围，须按实际差额资产阻断，不按本轮成交证券猜测。
    """

    def __init__(self, scopes: set[ScopeKey], reason: str, *, retryable: bool = False) -> None:
        super().__init__(Problem("blocked", reason))
        self.scopes = scopes
        self.retryable = retryable


@dataclass(frozen=True)
class TrackingCollectionResult:
    """
    单轮原单活动跟踪采集在释放采集锁后返回的结构化结果及待外层处理的完整核对需求。
    """

    orders: tuple[Order, ...]
    needs_full: bool
    rejection_demands: tuple[ResourceRejectionDemand, ...]


_VERIFIED = ReconciliationCheck("verified", None)
_UNVERIFIED = ReconciliationCheck("unverified", "本轮未能核验")
_RETRY_DELAY = timedelta(seconds=5)
_TRACKING_INTERVAL = timedelta(seconds=2)
_MAX_TRACKING_BACKOFF = timedelta(seconds=16)
_TRACKING_READ_FAILURE = "原单跟踪读取失败："
_RESOURCE_REJECTION_REASON = "终端资源不足拒单，等待相关资源核对"


def _failed(reason: str) -> ReconciliationCheck:
    return ReconciliationCheck("failed", reason)


def _activity_sort_key(item: ExternalFill) -> tuple[datetime, str]:
    return item.occurred_at, external_identity(item)


def _issue_key(issue: AccountResourceIssue) -> ScopeKey:
    if issue.scope != "security":
        return issue.scope
    assert issue.security is not None
    return issue.security


def _make_issue(scope: ScopeKey, reason: str) -> AccountResourceIssue:
    if isinstance(scope, Security):
        return AccountResourceIssue("security", scope, reason)
    return AccountResourceIssue(scope, None, reason)


def _blocker_applies(issue: AccountResourceIssue, plan: Plan) -> bool:
    return (
        issue.scope == "all"
        or (issue.scope == "cash" and plan.side == "buy")
        or (issue.scope == "holdings" and plan.side == "sell")
        or (issue.scope == "security" and issue.security == plan.position.security)
    )


def _blocker_is_retryable(issue: AccountResourceIssue, retryable_blockers: dict[ScopeKey, str]) -> bool:
    if issue.reason == _RESOURCE_REJECTION_REASON:
        return True
    return retryable_blockers.get(_issue_key(issue)) == issue.reason


@dataclass
class _FullRound:
    identity: ReconciliationCheck = _UNVERIFIED
    activity: ReconciliationCheck = _UNVERIFIED
    cash: ReconciliationCheck = _UNVERIFIED
    holdings: ReconciliationCheck = _UNVERIFIED
    freezes: ReconciliationCheck = _UNVERIFIED
    snapshot: AccountSnapshot | None = None
    needs_review: bool = False
    activity_error: Rejected | None = None

    def save(
        self, tx: WriteTx, store: AccountStore, checked_at: datetime, *, cash_sync: CashSync | None = None
    ) -> AccountReconciliation:
        checks = ReconciliationChecks(self.identity, self.activity, self.cash, self.holdings, self.freezes)
        complete = all(
            check.state == "verified"
            for check in (self.identity, self.activity, self.cash, self.holdings, self.freezes)
        )
        coverage = store.get_coverage(tx)
        result = AccountReconciliation(
            complete,
            checked_at,
            coverage.covered_through,
            checks,
            self.snapshot,
            cash_sync,
        )
        store.save_reconciliation(tx, result)
        return result


class AccountReadiness:
    """
    进程内单账户连接代次、当日核对就绪状态、在途完整核对共享与可重试阻断范围守卫。

    本对象只读写内存状态和调用方提供的只读或写事务，绝不触发外部终端采集或持采集锁重入，
    供装配期无环注入执行层的发送准入检查，并由账户采集模块推进连接代次与阻断状态。
    """

    def __init__(self, account: AccountService, clock: Clock) -> None:
        self.account = account
        self.store = account.store
        self.uow = account.uow
        self.clock = clock
        self._lock = Lock()
        self._generation_lock = Lock()
        self._generation = 0
        self._completed: tuple[date, int] | None = None
        self._retry_at: datetime | None = None
        self._needs_review: tuple[date, int] | None = None
        self._in_flight: tuple[date, int, Future[AccountReconciliation]] | None = None
        self._retryable_blockers: dict[ScopeKey, str] = {}
        self._connected = False
        self._awaiting_user_connect = False
        self._reconnecting = False
        self._last_generation_result: tuple[int, AccountReconciliation] | None = None
        self._identity_blocked_after_complete = False

    @property
    def generation(self) -> int:
        """
        返回当前终端连接代次；每次重连严格递增，用于拒绝旧连接采集覆盖新连接状态。
        """
        with self._lock:
            return self._generation

    @property
    def is_connected(self) -> bool:
        """
        返回当前终端会话是否已通过账户身份核验并保持连接状态。
        """
        with self._lock:
            return self._connected

    def terminal_switched(self, *, available: bool, was_connected: bool) -> None:
        """
        终端会话切换后推进连接代次并立即阻止新委托；原先已连接时标记待自动重连，否则保持离线等待用户连接。
        """
        with self._generation_lock, self._lock:
            self._generation += 1
            self._retry_at = None
            self._needs_review = None
            self._retryable_blockers.clear()
            self._last_generation_result = None
            self._identity_blocked_after_complete = False
            self._connected = False
            if available and was_connected:
                self._awaiting_user_connect = False
                self._reconnecting = True
            else:
                self._awaiting_user_connect = True
                self._reconnecting = False

    @contextmanager
    def require_current_generation(self, generation: int) -> Generator[None]:
        """
        保护使用终端证据的短写事务，直到提交结束才允许重连推进代次。
        """
        with self._generation_lock:
            if generation != self.generation:
                raise Rejected(Problem("busy", "核对期间已重连，等待当前账户核对"))
            yield

    def is_completed(self, day: date, generation: int) -> bool:
        """
        判断指定连接代次在目标北京时间交易日是否已完成完整核对。

        :param day: 北京时间交易日。
        :param generation: 终端连接代次。
        :return: 已完成返回 True，否则返回 False。
        """
        with self._lock:
            return self._completed == (day, generation)

    def _lifecycle_due_locked(self, now: datetime, *, is_trading_day: Callable[[date], bool]) -> bool:
        if self._awaiting_user_connect:
            return False
        at = now.astimezone(BEIJING)
        day = at.date()
        generation = self._generation
        completed = self._completed
        retry_at = self._retry_at
        if completed == (day, generation) or (retry_at and now < retry_at):
            return False
        if self._needs_review == (day, generation):
            return False
        return completed is None or completed[1] != generation or (at.time() >= time(9) and is_trading_day(day))

    def lifecycle_due(self, now: datetime, *, is_trading_day: Callable[[date], bool]) -> bool:
        """
        判断当前连接在此时点是否需要触发启动或交易日 09:00 完整核对，且同日同代次无在途核对。

        :param now: 当前模拟或系统时钟时刻。
        :param is_trading_day: 判断目标日期是否为交易日的回调。
        :return: 需要唤醒完整核对返回 True，否则返回 False。
        """
        with self._lock:
            coverage = (now.astimezone(BEIJING).date(), self._generation)
            return self._lifecycle_due_locked(now, is_trading_day=is_trading_day) and not (
                self._in_flight is not None and self._in_flight[:2] == coverage
            )

    def begin_reconciliation(
        self,
        now: datetime,
        *,
        reconnect: bool,
        automatic_at: datetime | None,
        is_trading_day: Callable[[date], bool],
    ) -> tuple[int, Future[AccountReconciliation], bool] | None:
        """
        原子推进重连代次、检查生命周期到期条件，并加入或登记同日同代次的在途完整核对槽。

        :param now: 当前时钟时刻。
        :param reconnect: 是否因终端重连发起；为 True 时递增代次并清空退避。
        :param automatic_at: 生命周期自动核对检查时刻；主动核对时为 None。
        :param is_trading_day: 判断目标日期是否为交易日的回调。
        :return: 无需执行自动核对时返回 None，否则返回 (代次, 共享 Future, 是否为本次领导者)。
        """
        with self._generation_lock, self._lock:
            if reconnect:
                self._generation += 1
                self._retry_at = None
                self._needs_review = None
                self._awaiting_user_connect = False
                self._identity_blocked_after_complete = False
                self._connected = False
                self._reconnecting = True
            if automatic_at is not None and not self._lifecycle_due_locked(automatic_at, is_trading_day=is_trading_day):
                return None
            coverage = (now.astimezone(BEIJING).date(), self._generation)
            if self._in_flight is not None and self._in_flight[:2] == coverage:
                return coverage[1], self._in_flight[2], False
            pending: Future[AccountReconciliation] = Future()
            self._in_flight = (*coverage, pending)
            return coverage[1], pending, True

    def fail_reconciliation(self, pending: Future[AccountReconciliation], exc: BaseException) -> None:
        """
        在完整核对异常退出或获取槽超时时清理对应在途登记并向等待方传播异常。

        :param pending: 本次登记的在途 Future。
        :param exc: 需通知所有共享等待方的异常。
        """
        with self._lock:
            if self._in_flight is not None and self._in_flight[2] is pending:
                self._in_flight = None
                self._reconnecting = False
                self._connected = False
                self._awaiting_user_connect = True
            pending.set_exception(exc)

    def complete_reconciliation(
        self,
        generation: int,
        day: date,
        pending: Future[AccountReconciliation],
        result: AccountReconciliation,
        *,
        needs_review: bool,
        retry_at: datetime,
    ) -> None:
        """
        在完整核对结束后原子清理在途登记、按同代次结果推进就绪/复核/退避状态并通知共享等待方。

        :param generation: 本轮核对开始时的连接代次。
        :param day: 本轮核对开始时的北京时间日期。
        :param pending: 本次登记的在途 Future。
        :param result: 已落盘的完整核对结果。
        :param needs_review: 本轮失败是否需人工介入复核而不自动短周期重试。
        :param retry_at: 可自动重试失败时的下一次退避时刻。
        """
        with self._lock:
            if self._in_flight is not None and self._in_flight[2] is pending:
                self._in_flight = None
            if generation == self._generation:
                self._last_generation_result = (generation, result)
                self._reconnecting = False
                if result.checks.identity.state == "verified":
                    self._connected = True
                    self._identity_blocked_after_complete = False
                    self._awaiting_user_connect = False
                else:
                    self._connected = False
                    self._awaiting_user_connect = True
                    needs_review = True
                completed_day = result.checked_at.astimezone(BEIJING).date()
                if result.complete and result.covered_through == completed_day:
                    self._completed = completed_day, generation
                    self._retry_at = self._needs_review = None
                elif needs_review:
                    self._needs_review = day, generation
                else:
                    self._needs_review = None
                    self._retry_at = retry_at
            pending.set_result(result)

    def require_submission(self, tx: ReadTx, plan: Plan) -> None:
        """
        在调用方事务内依据当前连接的同日核对基准与计划相关阻断决定发送准入；
        命中可重试阻断时抛出 AccountRefreshNeeded 交由外层按需核对。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param plan: 待核验准入的固定交易计划。
        """
        self._require_basis(tx)
        relevant = [issue for issue in self.store.list_blockers(tx) if _blocker_applies(issue, plan)]
        if relevant:
            reason = "；".join(sorted({issue.reason for issue in relevant}))
            with self._lock:
                retryable = all(_blocker_is_retryable(issue, self._retryable_blockers) for issue in relevant)
            if retryable:
                raise AccountRefreshNeeded(reason)
            raise Rejected(Problem("read_failed", reason))

    def require_allocation(self, tx: ReadTx, result: AccountReconciliation) -> None:
        """
        在归属确认写事务内检查该次完整核对仍是当前连接、当日保存的最新基准且无阻断。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param result: 归属确认前刚刚取得的完整核对结果。
        """
        if not result.complete or result.snapshot is None:
            checks = result.checks
            reasons = dict.fromkeys(
                check.reason
                for check in (checks.identity, checks.activity, checks.cash, checks.holdings, checks.freezes)
                if check.state == "failed" and check.reason
            )
            reason = "；".join(reasons) or "等待当日完整账户核对"
            raise Rejected(Problem("read_failed", f"归属未确认：{reason}"))
        self._require_basis(tx)
        if not self.account.basis_matches(tx, result.snapshot.account_snapshot_id):
            raise Rejected(Problem("read_failed", "账户核对基准已更新，请重新核对后确认归属"))
        reasons = self.store.list_blocker_reasons(tx)
        if reasons:
            raise Rejected(Problem("read_failed", f"归属未确认：{'；'.join(reasons)}"))

    def _require_basis(self, tx: ReadTx) -> None:
        with self._lock:
            reason = self._basis_wait_reason_locked(self.clock.now())
        if reason:
            coverage = self.store.get_coverage(tx)
            raise Rejected(Problem("read_failed", coverage.reason or reason))

    def basis_wait_reason(self, now: datetime) -> str | None:
        """
        返回当前连接仍需完整核对的原因，供工作台状态显示。

        :param now: 当前模拟或系统时钟时刻。
        :return: 等待原因文本；当前连接当日已完成核对时返回 None。
        """
        with self._lock:
            return self._basis_wait_reason_locked(now)

    def _basis_wait_reason_locked(self, now: datetime) -> str | None:
        if self._completed == (now.astimezone(BEIJING).date(), self._generation):
            return None
        if self._generation and (self._completed is None or self._completed[1] != self._generation):
            return "重连后等待完整账户核对"
        return "等待当日完整账户核对"

    def set_retryable_blockers(self, blockers: dict[ScopeKey, str]) -> None:
        """
        在完整核对提交后替换可重试的阻断；每项同时匹配影响范围及已保存原因。
        """
        with self._lock:
            self._retryable_blockers = blockers

    def update_retryable_blockers(self, blockers: dict[ScopeKey, str], *, retryable: bool) -> None:
        """
        在采集失败写事务提交后更新对应阻断的重试资格。
        """
        with self._lock:
            if retryable:
                self._retryable_blockers.update(blockers)
            elif "all" in blockers:
                self._retryable_blockers.clear()
            else:
                for scope in blockers:
                    self._retryable_blockers.pop(scope, None)

    def discard_retryable_scope(self, scope: ScopeKey) -> None:
        """
        在跟踪读失败阻断清除后移除对应可重试标记。
        """
        with self._lock:
            self._retryable_blockers.pop(scope, None)

    def identity_failed(self) -> None:
        """
        原生操作点核验到错误的账户身份时，立即落盘全局阻断，阻止新委托直到重新完整核对。
        """
        with self.uow.write() as tx:
            self.store.upsert_blocker(tx, _make_issue("all", "终端原账户或日期核验失败，等待完整账户核对"))
        with self._lock:
            self._retryable_blockers.clear()
            self._connected = False
            self._awaiting_user_connect = True
            self._reconnecting = False
            self._identity_blocked_after_complete = True

    def terminal_session_status(
        self,
        now: datetime,
        *,
        available: bool,
        blockers: tuple[str, ...],
    ) -> TerminalSessionStatus:
        """
        汇总当前终端连接代次的人工登录、账户身份与完整核对状态；绝不复用旧连接代次的成功结果。
        """
        if not available:
            return TerminalSessionStatus(
                connection_state="unavailable",
                login=TerminalCheckView(state="unverified", reason="终端插件当前不可用"),
                identity=TerminalCheckView(state="unverified", reason="终端插件当前不可用，尚未核验账户"),
                reconciliation=TerminalCheckView(state="unverified", reason="终端不可用，已阻止新委托且未将账户视为空"),
                orders_blocked=True,
                checked_at=None,
                recovery_action="configure_plugin",
                recovery_hint="请检查终端插件配置与选用状态后重新连接",
            )
        with self._lock:
            generation = self._generation
            reconnecting = self._reconnecting
            last_pair = self._last_generation_result
            identity_blocked_after = self._identity_blocked_after_complete
            basis_reason = self._basis_wait_reason_locked(now)
        if last_pair is None or last_pair[0] != generation:
            if reconnecting:
                return TerminalSessionStatus(
                    connection_state="reconnecting",
                    login=TerminalCheckView(state="pending", reason="正在重新连接终端"),
                    identity=TerminalCheckView(state="pending", reason="等待重新核验绑定账户"),
                    reconciliation=TerminalCheckView(state="pending", reason="等待完成完整账户核对"),
                    orders_blocked=True,
                    checked_at=None,
                    recovery_action=None,
                    recovery_hint="正在自动重连并重新核验账户，核对通过前已阻止新委托",
                )
            return TerminalSessionStatus(
                connection_state="offline",
                login=TerminalCheckView(state="unverified", reason="尚未连接，请确认已手动登录终端"),
                identity=TerminalCheckView(state="unverified", reason="待连接后核验绑定账户"),
                reconciliation=TerminalCheckView(state="unverified", reason="完整核对未完成，已阻止新委托"),
                orders_blocked=True,
                checked_at=None,
                recovery_action="connect",
                recovery_hint="终端当前离线，请确认已手动登录后点击连接",
            )
        result = last_pair[1]
        checks = result.checks
        if identity_blocked_after or checks.identity.state == "failed":
            reason = (
                "终端原账户或日期核验失败，等待重新核验绑定账户"
                if identity_blocked_after and checks.identity.state == "verified"
                else (checks.identity.reason or "终端原账户或日期核验失败，已拒绝连接")
            )
            return TerminalSessionStatus(
                connection_state="blocked",
                login=TerminalCheckView(state="verified"),
                identity=TerminalCheckView(state="failed", reason=reason),
                reconciliation=TerminalCheckView(state="unverified", reason="身份核验未通过，已拒绝连接并阻止新委托"),
                orders_blocked=True,
                checked_at=result.checked_at,
                recovery_action="verify_account",
                recovery_hint="请核对终端当前登录账户与配置账户一致后重新连接",
            )
        if checks.identity.state == "unverified":
            login_reason = (
                checks.activity.reason or checks.identity.reason or "未能连接已登录终端，请确认已手动启动并登录"
            )
            return TerminalSessionStatus(
                connection_state="offline",
                login=TerminalCheckView(state="failed", reason=login_reason),
                identity=TerminalCheckView(state="unverified", reason="终端未登录或不可用，尚未核验账户身份"),
                reconciliation=TerminalCheckView(
                    state="unverified", reason="完整核对未完成，禁止将终端不可用视为空账户"
                ),
                orders_blocked=True,
                checked_at=result.checked_at,
                recovery_action="check_login",
                recovery_hint="请确认终端已手动启动并登录后重新连接",
            )
        failed_reasons = [
            check.reason
            for check in (checks.activity, checks.cash, checks.holdings, checks.freezes)
            if check.state == "failed" and check.reason
        ]
        if not result.complete or blockers or basis_reason is not None:
            combined = "；".join(dict.fromkeys([*failed_reasons, *blockers])) or basis_reason or "等待当日完整账户核对"
            recon_state: Literal["failed", "unverified"] = "failed" if (failed_reasons or blockers) else "unverified"
            return TerminalSessionStatus(
                connection_state="blocked",
                login=TerminalCheckView(state="verified"),
                identity=TerminalCheckView(state="verified"),
                reconciliation=TerminalCheckView(state=recon_state, reason=combined),
                orders_blocked=True,
                checked_at=result.checked_at,
                recovery_action="reconcile",
                recovery_hint="完整核对尚未通过，已阻止新委托；请在排除异常后重新核对",
            )
        return TerminalSessionStatus(
            connection_state="connected",
            login=TerminalCheckView(state="verified"),
            identity=TerminalCheckView(state="verified"),
            reconciliation=TerminalCheckView(state="verified"),
            orders_blocked=False,
            checked_at=result.checked_at,
            recovery_action=None,
            recovery_hint=None,
        )


class AccountCollection:
    """
    同一账户一轮只读一次整表；失败不推进水位，不解除未知原单预占。

    完整核对分为两个阶段：第一阶段逐原单独立提交证据与成交入账，第二阶段在单次短写事务内
    校验连接代次与资源版本后处理人工成交归属、现金同步与基准更新；后段失败不撤销前段已确认原单。
    """

    def __init__(
        self,
        execution: WorkbenchExecution,
        ledger: WorkbenchLedger,
        terminal: WorkbenchTerminal,
        account: AccountService,
        *,
        readiness: AccountReadiness | None = None,
    ) -> None:
        self.execution = execution
        self.ledger = ledger
        self.terminal = terminal
        self.account = account
        self.store = account.store
        self.uow = execution.uow
        self.clock = execution.clock
        self.readiness = readiness or AccountReadiness(account, self.clock)
        self._lock = Lock()
        self._finished: datetime | None = None
        self._tracking_delay = _TRACKING_INTERVAL
        self._manual: tuple[ExternalFill, ...] = ()
        self._observed: datetime | None = None
        with self.uow.write() as tx:
            self.store.mark_restart_pending(tx, "重启后等待连续补采和账户核对")

    def require_submission(self, tx: ReadTx, plan: Plan) -> None:
        """
        使用当前连接的同日核对基准与计划相关的阻断证据决定准入。
        """
        self.readiness.require_submission(tx, plan)

    def require_allocation(self, tx: ReadTx, result: AccountReconciliation) -> None:
        """
        在归属写事务中检查该次完整核对仍是当前连接、当日保存的基准。
        """
        self.readiness.require_allocation(tx, result)

    def basis_wait_reason(self, now: datetime) -> str | None:
        """
        返回当前连接仍需完整核对的原因，供工作台状态显示。
        """
        return self.readiness.basis_wait_reason(now)

    @property
    def is_connected(self) -> bool:
        """
        返回切换前当前终端是否已处于已验证连接状态。
        """
        return self.readiness.is_connected

    def terminal_switched(self, *, available: bool, was_connected: bool) -> None:
        """
        通知账户采集模块终端会话已替换；保留既有原单、预占与账本，按此前连接状态决定是否自动重连。
        """
        self.readiness.terminal_switched(available=available, was_connected=was_connected)

    def terminal_session_status(self) -> TerminalSessionStatus:
        """
        返回当前终端会话的人工登录、账户身份与完整核对细分状态。
        """
        with self.uow.read() as tx:
            blockers = tuple(self.store.list_blocker_reasons(tx))
        return self.readiness.terminal_session_status(
            self.clock.now(),
            available=self.terminal.available,
            blockers=blockers,
        )

    def identity_failed(self) -> None:
        """
        原生操作点核验到错误的账户身份时，阻止新委托直到重新核对。
        """
        self.readiness.identity_failed()

    def block_rejected_resource_in_tx(self, tx: WriteTx, plan: Plan) -> None:
        """
        在拒单落盘事务内写入可按需核对的拒单阻断，保留同范围原有的核对阻断。
        """
        security = plan.position.security
        scope: ScopeKey = "cash" if plan.side == "buy" else security
        self.store.insert_blocker_if_absent(tx, _make_issue(scope, _RESOURCE_REJECTION_REASON))

    def reconnect(self) -> AccountReconciliation:
        """
        重连立即完整核对，旧连接上已经开始的采集不能满足新连接。
        """
        result = self._reconcile(reconnect=True)
        assert result is not None
        return result

    def _is_trading_day(self, day: date) -> bool:
        return self.execution.market.trading_day(day) == "open"

    def lifecycle_due(self, now: datetime) -> bool:
        """
        判断启动或交易日 09:00 的完整核对是否需要唤醒后台任务。
        """
        return self.readiness.lifecycle_due(now, is_trading_day=self._is_trading_day)

    def run_lifecycle(self, now: datetime) -> AccountReconciliation | None:
        """
        执行当前到期的生命周期核对，并复用同日、同连接的在途核对。
        """
        return self._reconcile(automatic_at=now)

    def reconcile(self) -> AccountReconciliation:
        """
        立即完成活动、成交归属和资产核对；同时在途的完整核对共用同一次实测。
        """
        result = self._reconcile()
        assert result is not None
        return result

    def _reconcile(
        self,
        *,
        reconnect: bool = False,
        automatic_at: datetime | None = None,
        deadline: datetime | None = None,
    ) -> AccountReconciliation | None:
        started = self.readiness.begin_reconciliation(
            self.clock.now(),
            reconnect=reconnect,
            automatic_at=automatic_at,
            is_trading_day=self._is_trading_day,
        )
        if started is None:
            return None
        generation, pending, leader = started
        if not leader:
            timeout = None if deadline is None else max(0, (deadline - self.clock.now()).total_seconds())
            try:
                return pending.result(timeout=timeout)
            except TimeoutError as exc:
                raise Rejected(Problem("timeout", "固定计划期限内未等到完整账户核对")) from exc
        budget = None if deadline is None else max(0, (deadline - self.clock.now()).total_seconds())
        acquired = self._lock.acquire() if budget is None else self._lock.acquire(timeout=budget)
        if not acquired:
            error = Rejected(Problem("timeout", "固定计划期限内未取得完整核对槽"))
            self.readiness.fail_reconciliation(pending, error)
            raise error
        try:
            day = self.clock.now().astimezone(BEIJING).date()
            full = _FullRound()
            try:
                _, result, _, _ = self._run(full=full, deadline=deadline, generation=generation)
            except Exception as exc:
                logger.exception("reconciliation.failed")
                self.readiness.fail_reconciliation(pending, exc)
                raise
            assert result is not None
            if self._observed is not None:
                self._finished = self.clock.now()
                self._tracking_delay = _TRACKING_INTERVAL
            self.readiness.complete_reconciliation(
                generation,
                day,
                pending,
                result,
                needs_review=full.needs_review,
                retry_at=self.clock.now() + _RETRY_DELAY,
            )
            logger.info("reconciliation.finished", status="complete" if result.complete else "incomplete")
            return result
        finally:
            self._lock.release()

    def check_resources(self, plan: Plan, deadline: datetime) -> None:
        """
        在计划原期限内执行完整账户核对；共享同在途完整核对，不延长固定计划原期限。

        :param plan: 触发按需核对的固定交易计划。
        :param deadline: 固定计划原始截止时点或拒单补查截止时点。
        """
        generation = self.readiness.generation
        result = self._reconcile(deadline=deadline)
        assert result is not None
        if self.readiness.generation != generation:
            raise Rejected(Problem("busy", "核对期间已重连，等待当前账户核对"))
        if not result.complete:
            checks = result.checks
            reason = next((c.reason for c in (checks.identity, checks.activity, checks.freezes) if c.reason), None)
            if reason and self.clock.now() >= deadline:
                raise Rejected(Problem("timeout", reason))
            with self.uow.read() as tx:
                self.require_submission(tx, plan)

    def resolve_resource_rejection(self, order_id: str, plan: Plan) -> bool:
        """
        在事务与采集锁之外认领并执行一笔终端资源拒单对应的账户核对，按结果回写拒单状态。

        :param order_id: 被拒本地原单稳定身份。
        :param plan: 被拒原单对应的固定计划。
        :return: 实际认领并完成核对（状态置为 checked）返回 True；已被认领或核对超时/失败退回 pending 时返回 False。
        """
        with self.uow.write() as tx:
            if not self.execution.claim_resource_rejection_in_tx(tx, order_id):
                return False
        try:
            self.check_resources(plan, self.clock.now() + timedelta(seconds=5))
        except Rejected as exc:
            state: Literal["pending", "checked"] = (
                "pending" if exc.problem.code in ("read_failed", "timeout", "busy") else "checked"
            )
        else:
            state = "checked"
        with self.uow.write() as tx:
            self.execution.finish_resource_rejection_in_tx(tx, order_id, state)
        return state == "checked"

    def status_evidence(self) -> tuple[datetime | None, str | None]:
        """
        返回保存的活动核对时间和当前限制原因，供宿主展示。
        """
        with self.uow.read() as tx:
            coverage = self.store.get_coverage(tx)
            blockers = self.store.list_blocker_reasons(tx)
        return coverage.checked_at, coverage.reason or "；".join(blockers) or self.basis_wait_reason(self.clock.now())

    def tracking_due(self, now: datetime) -> bool:
        """
        判断账户是否有到期的原单跟踪需求；在途核对结束后再安排下一轮。
        """
        if self._lock.locked():
            return False
        return self._tracking_due(now)

    def _tracking_due(self, now: datetime) -> bool:
        return (self._finished is None or now >= self._finished + self._tracking_delay) and self.execution.tracking_due(
            now, _TRACKING_INTERVAL
        )

    def collect_tracking(self) -> TrackingCollectionResult:
        """
        在采集锁内执行一轮原单活动跟踪并在释放锁后返回结构化结果及待外层执行的核对需求，
        绝不在持锁期间重入完整核对。

        :return: 本轮更新的原单列表、是否需要完整核对以及资源拒单核对需求。
        """
        if not self._lock.acquire(blocking=False):
            return TrackingCollectionResult((), False, ())
        try:
            if not self._tracking_due(self.clock.now()):
                return TrackingCollectionResult((), False, ())
            try:
                results, _, needs_full, rejected_demands = self._run()
            finally:
                self._finished = self.clock.now()
                self._tracking_delay = (
                    min(self._tracking_delay * 2, _MAX_TRACKING_BACKOFF)
                    if self._observed is None
                    else _TRACKING_INTERVAL
                )
        finally:
            self._lock.release()
        return TrackingCollectionResult(results, needs_full, rejected_demands)

    def handle_tracking_follow_up(self, outcome: TrackingCollectionResult) -> None:
        """
        在释放采集锁后按既有时序处理单轮原单跟踪产生的资源拒单核对与完整核对需求。

        :param outcome: collect_tracking 返回的结构化跟踪结果。
        """
        reconciled = False
        for demand in outcome.rejection_demands:
            if self.resolve_resource_rejection(demand.order_id, demand.plan):
                reconciled = True
        if outcome.needs_full and not reconciled:
            self._reconcile()

    def collect(self) -> tuple[Order, ...]:
        """
        合并到期原单的账户活动需求，重叠补采实际遗漏日期；发现外部成交、证据矛盾或资源拒单时先释放采集锁再转完整核对。
        """
        outcome = self.collect_tracking()
        self.handle_tracking_follow_up(outcome)
        return outcome.orders

    def _run(
        self,
        *,
        full: _FullRound | None = None,
        deadline: datetime | None = None,
        generation: int | None = None,
    ) -> tuple[tuple[Order, ...], AccountReconciliation | None, bool, tuple[ResourceRejectionDemand, ...]]:
        self._reset_round()
        outcome = capture_untrusted(
            lambda: self._collect(full=full, deadline=deadline, generation=generation),
            catch_system_exit=False,
        )
        if outcome.failure is None:
            assert outcome.value is not None
            return outcome.value
        exc = outcome.failure
        reason = exc.problem.message if isinstance(exc, Rejected) else "账户活动采集失败或历史能力不可用，等待核对"
        tracking_read_failed = (
            full is None and self._observed is None and (not isinstance(exc, Rejected) or exc.problem.code != "blocked")
        )
        retryable = tracking_read_failed or (
            isinstance(exc, AccountDifference)
            and exc.retryable
            or (
                isinstance(exc, Rejected)
                and not isinstance(exc, AccountDifference)
                and exc.problem.code in ("read_failed", "timeout", "busy")
            )
        )
        scopes: set[ScopeKey] = {"cash", *(fill.security for fill in self._manual)} if self._manual else {"all"}
        if isinstance(exc, AccountDifference):
            scopes = exc.scopes | (scopes if self._manual else set())
        saved_result: AccountReconciliation | None = None
        saved_blockers: dict[ScopeKey, str] = {}
        with self.uow.write() as tx:
            if (
                full is not None
                and not full.activity.reason
                and isinstance(exc, Rejected)
                and exc.problem.code in ("read_failed", "timeout", "busy")
            ):
                full.activity = _failed(reason)
            self.store.record_collection_reason(tx, reason)
            if tracking_read_failed:
                tracking_reason = f"{_TRACKING_READ_FAILURE}{reason}"
                if self.store.insert_blocker_if_absent(tx, _make_issue("all", tracking_reason)):
                    saved_blockers["all"] = tracking_reason
            elif not isinstance(exc, Rejected) or exc.problem.code != "busy":
                if (
                    isinstance(exc, AccountDifference)
                    and full is not None
                    and full.cash.state == "verified"
                    and "cash" not in scopes
                ):
                    self.store.delete_blockers_by_scope(tx, "cash")
                saved_blockers = dict.fromkeys(scopes, reason)
                self.store.upsert_blockers(tx, tuple(_make_issue(scope, reason) for scope in saved_blockers))
            if full is not None:
                full.needs_review = (
                    not self.terminal.available
                    or full.identity.state == "failed"
                    or (isinstance(exc, AccountDifference) and not exc.retryable)
                    or (isinstance(exc, Rejected) and exc.problem.code in ("insufficient_evidence", "unsupported"))
                )
                if all(
                    check.state == "verified"
                    for check in (full.identity, full.activity, full.cash, full.holdings, full.freezes)
                ):
                    full.activity = _failed(reason)
                saved_result = full.save(tx, self.store, self.clock.now())
            elif self._observed is not None:
                self.store.update_checked_at(tx, self._observed)
        if saved_blockers:
            self.readiness.update_retryable_blockers(saved_blockers, retryable=retryable)
        return (), saved_result, False, ()

    def _reset_round(self) -> None:
        self._manual = ()
        self._observed = None

    def _observe_order_step(
        self,
        order_id: str,
        evidence: OrderEvidence,
        expected_revision: int | None,
        *,
        generation: int,
        activity_started: datetime | None = None,
    ) -> CollectionObservation:
        with self.readiness.require_current_generation(generation), self.uow.write() as tx:
            observation = self.execution.observe_collection_in_tx(
                tx,
                order_id,
                evidence,
                expected_revision,
                activity_started=activity_started,
            )
            if observation.rejection_demand is not None:
                self.block_rejected_resource_in_tx(tx, observation.rejection_demand.plan)
        return observation

    def _observe_tracked_orders(
        self,
        known: dict[ExternalOrderRef, Order],
        activity,
        external_orders: set[ExternalOrderRef],
        activity_error,
        today: date,
        tracked: set[str],
        started: datetime,
        revision_before_capture: int | None,
        generation: int,
        rejection_demands: list[ResourceRejectionDemand],
    ) -> tuple[list[Order], bool, int | None]:
        results: list[Order] = []
        contradicted = False
        for reference, order in known.items():
            if activity_error is not None and reference.order_date != today:
                continue
            if order.order_id not in tracked or not self.execution.activity_covers(order.order_id, started):
                continue
            if order.reconciliation != "reconciled" or reference in external_orders:
                observation = self._observe_order_step(
                    order.order_id,
                    self.terminal.order_evidence_from_activity(order, activity),
                    revision_before_capture,
                    generation=generation,
                    activity_started=started,
                )
                revision_before_capture = observation.resource_revision
                results.append(observation.order)
                contradicted = contradicted or observation.conflict
                if observation.rejection_demand is not None:
                    rejection_demands.append(observation.rejection_demand)
        return results, contradicted, revision_before_capture

    def _collect(
        self,
        *,
        full: _FullRound | None,
        deadline: datetime | None = None,
        generation: int | None = None,
    ) -> tuple[tuple[Order, ...], AccountReconciliation | None, bool, tuple[ResourceRejectionDemand, ...]]:
        started = self.clock.now()
        today = started.astimezone(BEIJING).date()
        generation = self.readiness.generation if generation is None else generation
        with self.uow.read() as tx:
            coverage = self.store.get_coverage(tx)
            order_origins = self.execution.order_origins_in_tx(tx, environment="live")
        local = tuple(item.order for item in order_origins)
        origins = {item.order.order_id: item.trading_date for item in order_origins}
        baseline = coverage.baseline_at
        start = coverage.covered_through or today
        unresolved = tuple(o for o in local if o.reconciliation != "reconciled")
        if unresolved:
            start = min(start, *(origins[o.order_id] for o in unresolved))
        rejection_demands: list[ResourceRejectionDemand] = []
        for order in unresolved:
            if order.external_order_id is None and self.execution.activity_covers(order.order_id, started):
                order_ev = self.execution.query_order_evidence_for_collection(order.order_id, deadline=deadline)
                observation = self._observe_order_step(order.order_id, order_ev, None, generation=generation)
                if observation.rejection_demand is not None:
                    rejection_demands.append(observation.rejection_demand)
        if deadline is None:
            months = (today.year - start.year) * 12 + today.month - start.month + 1
            deadline = started + timedelta(seconds=min(120, months * 4 + 8))
        tracked = {o.order_id for o in local if self.execution.activity_covers(o.order_id, started)}
        account = None
        revision_before_capture = None
        evidence = full or _FullRound()
        if full is not None:
            with self.uow.read() as tx:
                revision_before_capture = resource_revision(tx)
            capture, account = self._measure(evidence, start, today, deadline, revision_before_capture)
        else:
            capture = self.terminal.capture_activity(start, today, deadline)
            self._apply_activity_capture(evidence, capture)
        activity_error = evidence.activity_error
        if activity_error is not None:
            if start == today:
                raise activity_error
            if capture.current_error is not None:
                raise capture.current_error
            if capture.current is None:
                raise activity_error
            activity = capture.current
        else:
            assert capture.activity is not None
            activity = capture.activity
        self._observed = activity.observed_at
        external_orders = {o.reference for o in activity.orders}
        with self.uow.read() as tx:
            known = self._known(tx, activity.account_id)
        results, contradicted, revision_before_capture = self._observe_tracked_orders(
            known,
            activity,
            external_orders,
            activity_error,
            today,
            tracked,
            started,
            revision_before_capture,
            generation,
            rejection_demands,
        )
        if activity_error is not None:
            raise activity_error
        with self.uow.read() as tx:
            remaining = self.execution.orders_in_tx(tx, reconciliation="needs_evidence", environment="live")
            unseen = tuple(
                f
                for f in activity.fills
                if f.reference not in known and not self.store.has_seen_activity(tx, external_identity(f))
            )
            revision = resource_revision(tx)
            if revision_before_capture is not None and revision_before_capture != revision:
                raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
        self._manual = unseen
        needs_full = baseline is None or bool(unseen) or contradicted
        if full is None and (needs_full or rejection_demands):
            if unseen and any(o.external_order_id is None for o in remaining):
                raise Rejected(Problem("blocked", "仍有未知本地原单，不能自动归属外部成交"))
            return tuple(results), None, needs_full, tuple(rejection_demands)
        if remaining and (
            baseline is None
            or ((full is not None or unseen or contradicted) and any(o.acceptance == "accepted" for o in remaining))
        ):
            raise Rejected(Problem("read_failed", "原单累计与逐笔尚未核清，等待有效证据"))
        if full is not None and account is None:
            raise Rejected(Problem("read_failed", "未取得资产核对证据"))
        return (
            tuple(results),
            self._commit_collection_round(
                full=full,
                generation=generation,
                today=today,
                start=start,
                activity=activity,
                account=account,
                baseline=baseline,
                revision=revision,
                contradicted=contradicted,
                rejection_demands=rejection_demands,
            ),
            False,
            (),
        )

    def _commit_collection_round(
        self,
        *,
        full: _FullRound | None,
        generation: int,
        today: date,
        start: date,
        activity,
        account: AccountSnapshot | None,
        baseline: datetime | None,
        revision: int,
        contradicted: bool,
        rejection_demands: list[ResourceRejectionDemand],
    ) -> AccountReconciliation | None:
        blockers: dict[ScopeKey, str] = {}
        retryable_blockers: set[ScopeKey] = set()
        result: AccountReconciliation | None = None
        try:
            with self.readiness.require_current_generation(generation), self.uow.write() as tx:
                if resource_revision(tx) != revision:
                    raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
                current = self.execution.orders_in_tx(tx, environment="live")
                known = self._known(tx, activity.account_id)
                manual = [f for f in activity.fills if f.reference not in known]
                fresh = []
                for fill in manual:
                    seen = self.store.get_seen_activity(tx, external_identity(fill))
                    if seen is None:
                        fresh.append(fill)
                    elif seen != fill:
                        raise Rejected(Problem("insufficient_evidence", "历史成交身份出现矛盾事实"))
                if fresh and any(
                    o.external_order_id is None and o.send_state != "not_sent" and o.reconciliation != "reconciled"
                    for o in current
                ):
                    raise Rejected(Problem("blocked", "仍有未知本地原单，不能自动归属外部成交"))
                if full is not None:
                    if account is None or full.freezes != _VERIFIED:
                        raise AccountDifference({"all"}, full.freezes.reason or "冻结证据不可用", retryable=True)
                    if baseline is None:
                        self._require_asset_reads(full)
                    elif fresh:
                        self._require_asset_reads(full, tx=tx, account=account)
                baseline_established = baseline is None
                unassigned_before: Decimal | None = None
                sync_delta: Decimal | None = None
                if baseline is None:
                    if any(o.reconciliation != "reconciled" for o in current):
                        raise Rejected(Problem("blocked", "首次基准须先核清所有未决原单"))
                    if account is None:
                        raise Rejected(Problem("read_failed", "基准缺少账户证据"))
                    self.ledger.establish_external_baseline(tx, account)
                    self.ledger.establish_external_fees(tx, tuple(manual))
                    baseline = activity.observed_at
                else:
                    if fresh and account is None:
                        raise Rejected(Problem("busy", "人工成交归类期间活动变化，等待重新核对"))
                    ordered_fresh = tuple(sorted(fresh, key=_activity_sort_key))
                    for item in ordered_fresh:
                        occurred_at, _ = _activity_sort_key(item)
                        if occurred_at <= baseline:
                            raise AccountDifference(
                                {"cash", item.security},
                                "出现基准覆盖中未记录的旧成交，须核对基准完整性",
                            )
                    if ordered_fresh:
                        assert account is not None
                        assert account.available_cash is not None and account.frozen_cash is not None
                        unassigned_before, sync_delta = self.ledger.stage_external_cash_for_fills(
                            tx, ordered_fresh, account.available_cash + account.frozen_cash
                        )
                        for item in ordered_fresh:
                            self.ledger.apply_external_fill(tx, item)
                if full is not None and account is not None and baseline is not None:
                    blockers, retryable_blockers = self._asset_blockers(tx, full, account)
                    if blockers and (fresh or contradicted):
                        if contradicted:
                            blockers.setdefault("cash", "账户活动与已核清原单矛盾")
                        raise AccountDifference(set(blockers), "；".join(dict.fromkeys(blockers.values())))
                if full is not None and contradicted:
                    raise Rejected(Problem("insufficient_evidence", "账户活动与已核清原单矛盾"))
                checked_at = self.clock.now()
                cash_sync: CashSync | None = None
                verified_full = full
                if full is not None and account is not None:
                    if not baseline_established and full.cash == _VERIFIED:
                        cash_sync = self.ledger.sync_unassigned_cash(
                            tx,
                            account,
                            checked_at,
                            previous_unassigned=unassigned_before,
                            delta_override=sync_delta,
                            record_zero=True,
                        )
                    snapshot = replace(account, resource_revision=resource_revision(tx))
                    verified_full = replace(full, snapshot=snapshot)
                    if not blockers:
                        self.account.save_reconciled_account(tx, snapshot)
                        self.account.save_account_baseline(
                            tx,
                            AccountBaseline(
                                snapshot.account_snapshot_id,
                                snapshot.received_at,
                                checked_at,
                                activity.observed_at,
                                start,
                                today,
                                snapshot.resource_revision,
                            ),
                        )
                self.store.record_seen_activities(tx, tuple((external_identity(fill), fill) for fill in activity.fills))
                completed_today = self.readiness.is_completed(today, generation)
                if (full is not None and not blockers) or (full is None and completed_today):
                    self.store.save_coverage(tx, baseline_at=baseline, covered_through=today, checked_at=checked_at)
                else:
                    self.store.update_checked_at(tx, checked_at)
                if full is not None:
                    if not blockers and rejection_demands:
                        for demand in rejection_demands:
                            self.execution.mark_resource_rejection_checked_in_tx(tx, demand.order_id)
                    self.store.replace_blockers(tx, tuple(_make_issue(key, reason) for key, reason in blockers.items()))
                    if blockers:
                        self.store.update_reason(tx, "；".join(dict.fromkeys(blockers.values())))
                else:
                    self.store.delete_all_blockers_with_reason_prefix(tx, _TRACKING_READ_FAILURE)
                if verified_full is not None:
                    result = verified_full.save(tx, self.store, checked_at, cash_sync=cash_sync)
        except DatabaseError:
            if result is None:
                raise
            with self.uow.read() as tx:
                persisted = self.store.latest_reconciliation(tx)
            if persisted != result:
                raise
        if full is not None:
            self.readiness.set_retryable_blockers({scope: blockers[scope] for scope in retryable_blockers})
        else:
            self.readiness.discard_retryable_scope("all")
        return result

    def _measure(
        self,
        full: _FullRound,
        start: date,
        end: date,
        deadline: datetime,
        revision: int,
    ) -> tuple[ActivityCapture, AccountSnapshot | None]:
        try:
            measured = self.terminal.capture_reconciliation(start, end, deadline, revision)
        except Rejected as exc:
            if exc.problem.code == "blocked":
                full.identity = _failed(exc.problem.message)
            else:
                full.activity = _failed(exc.problem.message)
            raise
        self._apply_activity_capture(full, measured.activity)
        activity_error = full.activity_error
        if measured.account is None:
            account_error = measured.account_error
            if account_error is not None and account_error.problem.code == "blocked":
                full.identity = _failed(account_error.problem.message)
                raise account_error
            reason = account_error.problem.message if account_error is not None else "未取得资产核对证据"
            full.cash = full.holdings = full.freezes = _failed(reason)
        else:
            full.snapshot = measured.account.snapshot
            full.identity = _VERIFIED
            full.cash = _VERIFIED if measured.account.has_cash else _failed("现金证据不可用")
            full.holdings = _VERIFIED if measured.account.has_holdings else _failed("持仓证据不可用")
            full.freezes = _VERIFIED if measured.account.has_freezes else _failed("冻结证据不可用")
        if (
            measured.activity.activity is None
            and measured.activity.current is None
            and measured.activity.current_error is None
            and activity_error is not None
        ):
            raise activity_error
        return measured.activity, full.snapshot

    @staticmethod
    def _apply_activity_capture(full: _FullRound, capture: ActivityCapture) -> None:
        if capture.error is None:
            full.identity = full.activity = _VERIFIED
            return
        full.activity = _failed(capture.error.problem.message)
        if capture.identity_blocked:
            full.identity = _failed(capture.error.problem.message)
            raise capture.error
        full.activity_error = capture.error

    def _require_asset_reads(
        self, full: _FullRound, *, tx: ReadTx | None = None, account: AccountSnapshot | None = None
    ) -> None:
        checks: dict[ScopeKey, ReconciliationCheck] = {"cash": full.cash, "holdings": full.holdings}
        missing = {scope for scope, check in checks.items() if check.state != "verified"}
        if missing:
            if tx is not None and account is not None and full.holdings == _VERIFIED:
                missing.update(self.account.unconfirmed_holdings(tx, account))
            reason = "；".join(check.reason for check in checks.values() if check.reason)
            raise AccountDifference(missing, reason, retryable=True)

    def _known(self, tx: ReadTx, account_id: str) -> dict[ExternalOrderRef, Order]:
        return {
            ExternalOrderRef(account_id, item.trading_date, item.order.external_order_id): item.order
            for item in self.execution.order_origins_in_tx(tx, environment="live")
            if item.order.external_order_id
        }

    def _asset_blockers(
        self, tx: ReadTx, full: _FullRound, account: AccountSnapshot
    ) -> tuple[dict[ScopeKey, str], set[ScopeKey]]:
        holdings_read_ok = full.holdings == _VERIFIED
        _, mismatched_securities = self.ledger.account_totals_match(tx, account)
        shortfall = self.ledger.cash_shortfall(tx, account)
        blockers: dict[ScopeKey, str] = {}
        retryable: set[ScopeKey] = set()
        if full.cash.reason:
            blockers["cash"] = full.cash.reason
            retryable.add("cash")
        elif shortfall is not None:
            measured_total, owned_cash = shortfall
            reason = (
                f"账户实测总现金 {measured_total:.2f} 元少于已归属单元现金合计 {owned_cash:.2f} 元，"
                f"亏空 {owned_cash - measured_total:.2f} 元"
            )
            full.cash = _failed(reason)
            full.needs_review = True
            blockers["cash"] = reason
        if full.holdings.reason:
            blockers["holdings"] = full.holdings.reason
            retryable.add("holdings")
        elif mismatched_securities:
            reason = "账户持仓与成交账本有未解释差额"
            full.holdings = _failed(reason)
            full.needs_review = True
            blockers.update(dict.fromkeys(mismatched_securities, reason))
        if blockers and holdings_read_ok:
            sellable_dropped = self.account.unconfirmed_holdings(tx, account) - mismatched_securities
            if sellable_dropped:
                drop_reason = "证券可卖量已低于当前基准，等待完整账户核对"
                all_retryable = set(blockers) == retryable
                for security in sellable_dropped:
                    blockers[security] = drop_reason
                    if all_retryable:
                        retryable.add(security)
        return blockers, retryable
