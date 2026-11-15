"""
候选、筛选、计划、发送与核算的事务编排；具体算法由注入合同实现。
"""

from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from contracts.acceptance import Acceptance
from contracts.common import Clock, Side
from contracts.core import TaskProgress, TaskStatus
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.execution_rules import BuyingRules
from contracts.factors import FactorVerdict, Screening
from contracts.market import Market
from contracts.market_rules import MarketRules
from contracts.pools import BatchStatus, CandidateBatch, CandidateSource, Pools
from contracts.portfolio import Portfolio
from contracts.storage import CommitOutcome, Storage, Transaction
from contracts.terminal import SendEvidence, SendStatus, SubmitRequest, Terminal
from core.reconciliation import reconcile_ledger

BEIJING = timezone(timedelta(hours=8))


def commit(transaction: Transaction) -> None:
    """
    只有可靠成功才放行后续阶段，提交不确定性不能解释为已安全保存。
    """
    if transaction.commit() != CommitOutcome.COMMITTED:
        raise StorageUnavailable("交易记录提交失败或无法确认，请核对记录；不会自动发送。")


class Workflow:
    """
    显式注入闭环能力，构造不启动工作且不识别具体实现类型。
    """

    def __init__(
        self,
        storage: Storage,
        clock: Clock,
        candidates: CandidateSource,
        screening: Screening,
        market: Market,
        market_rules: MarketRules,
        buying: BuyingRules,
        portfolio: Portfolio,
        terminal: Terminal,
        acceptance: Acceptance,
    ) -> None:
        self._storage = storage
        self._clock = clock
        self._candidates = candidates
        self._screening = screening
        self._market = market
        self._market_rules = market_rules
        self._buying = buying
        self._portfolio = portfolio
        self._terminal = terminal
        self._acceptance = acceptance

    def pull_candidates(self, task: TaskProgress, pools: Pools) -> TaskProgress:
        """
        拉取与交易共用任务身份；请求前及返回后核验日期，批次与任务共同提交。
        """
        context = task.context
        day = context.trading_date
        if not self._market.is_trading_date(day) or self._clock.now().astimezone(BEIJING).date() != day:
            return self._save(
                replace(task, status=TaskStatus.BLOCKED, message="本次日期不是已确认交易日或请求已跨日。")
            )
        with self._storage.transaction() as transaction:
            previous = transaction.get_pool_day(context.pool_id, day)
        if previous is not None and previous.batch is not None and previous.batch.source_id != task.snapshot.source_id:
            received = CandidateBatch(
                str(uuid4()),
                context.pool_id,
                task.snapshot.source_id,
                day,
                self._clock.now(),
                (),
                BatchStatus.CONFLICT,
                "当天完整批次来自其他来源，保留原批次。",
            )
        else:
            received = pools.acquire(task.snapshot, day)
        if (
            not self._market.is_trading_date(day)
            or self._clock.now().astimezone(BEIJING).date() != day
            or received.pool_id != context.pool_id
            or received.source_id != task.snapshot.source_id
            or received.trading_date != day
        ):
            return self._save(
                replace(task, status=TaskStatus.BLOCKED, message="来源返回后日期或批次身份不符，未发布结果。")
            )
        with self._storage.transaction() as transaction:
            record = pools.resolve(transaction.get_pool_day(context.pool_id, day), received)
            latest = record.latest
            task = replace(
                task,
                batch=latest,
                context=replace(context, batch_id=latest.batch_id),
                status=TaskStatus.COMPLETED
                if latest.status == BatchStatus.VALID
                else TaskStatus.WAITING
                if latest.status == BatchStatus.PENDING
                else TaskStatus.BLOCKED,
                message=latest.reason,
            )
            transaction.put_pool_day(record)
            transaction.put_task(task)
            commit(transaction)
        return task

    def execute(self, task: TaskProgress, *, published: bool = False, screening_only: bool = False) -> TaskProgress:
        """
        分阶段可靠保存，外部行情和终端调用期间不持有写事务。
        """
        if screening_only and (
            not self._market.is_trading_date(task.context.trading_date)
            or self._clock.now().astimezone(BEIJING).date() != task.context.trading_date
        ):
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="筛选日期不是本次已确认交易日。"))
        if published:
            with self._storage.transaction() as transaction:
                day = transaction.get_pool_day(task.context.pool_id, task.context.trading_date)
            if day is None or day.batch is None or day.latest.status != BatchStatus.VALID:
                return self._save(
                    replace(task, status=TaskStatus.BLOCKED, message="当天有效完整批次不可用，请先拉取候选。")
                )
            batch = day.batch
        else:
            batch = self._candidates.acquire(task.snapshot, task.context.trading_date)
        if (
            batch.trading_date != task.context.trading_date
            or batch.pool_id != task.context.pool_id
            or batch.source_id != task.snapshot.source_id
            or batch.status != BatchStatus.VALID
        ):
            return self._save(
                replace(task, batch=batch, status=TaskStatus.BLOCKED, message="候选批次身份或有效性不足，不能交易。")
            )
        context = replace(task.context, batch_id=batch.batch_id)
        try:
            screened = self._screening.screen(context, batch, task.snapshot, self._market)
        except ContractViolation:
            return self._save(
                replace(
                    task,
                    context=context,
                    batch=batch,
                    status=TaskStatus.BLOCKED,
                    message="因子配置不可用，请检查定义及显式参数。",
                )
            )
        task = replace(task, context=context, batch=batch, screening=screened)
        enabled = tuple(item for item in task.snapshot.factors if item.enabled)
        if (
            screened.context != context
            or tuple(item.security for item in screened.candidates) != tuple(item.security for item in batch.candidates)
            or any(
                tuple((factor.factor_id, factor.parameters) for factor in item.factors)
                != tuple((factor.factor_id, factor.parameters) for factor in enabled)
                or any(
                    not isinstance(factor.verdict, FactorVerdict)
                    or not factor.comparison
                    or not factor.reason
                    or (
                        factor.value is not None
                        and (not isinstance(factor.value, Decimal) or not factor.value.is_finite())
                    )
                    or (factor.verdict != FactorVerdict.UNCOMPUTABLE and factor.value is None)
                    for factor in item.factors
                )
                or item.verdict
                != (
                    FactorVerdict.REJECT
                    if any(factor.verdict == FactorVerdict.REJECT for factor in item.factors)
                    else FactorVerdict.UNCOMPUTABLE
                    if any(factor.verdict == FactorVerdict.UNCOMPUTABLE for factor in item.factors)
                    else FactorVerdict.PASS
                )
                for item in screened.candidates
            )
        ):
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="筛选轮身份、完整性或三态解释不一致。"))
        if screening_only:
            if self._clock.now().astimezone(BEIJING).date() != context.trading_date or not self._market.is_trading_date(
                context.trading_date
            ):
                return self._save(replace(task, status=TaskStatus.BLOCKED, message="筛选返回后日期已失效。"))
            return self._save(replace(task, status=TaskStatus.COMPLETED, message="完整批次筛选完成。"))
        if not batch.candidates:
            return self._save(replace(task, status=TaskStatus.COMPLETED, message="有效空批次，无候选。"))
        eligible = tuple(item.security for item in screened.candidates if item.verdict == FactorVerdict.PASS)
        if not eligible:
            return self._save(replace(task, status=TaskStatus.COMPLETED, message="没有通过筛选的候选。"))
        security = eligible[0]
        if not security.confirmed:
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="证券身份未确认，不能交易。"))
        ledger = self._storage.get_ledger()
        if any(
            item.pool_id == context.pool_id and item.security == security
            for item in (*ledger.holdings, *ledger.reservations)
        ):
            return self._save(
                replace(task, status=TaskStatus.BLOCKED, message="该股池证券已有份额或未决预占，请先核对。")
            )
        market = self._market.snapshot(security, context.trading_date)
        rules = self._market_rules.evaluate(market)
        account = self._terminal.account(context.trading_date)
        acceptance = self._acceptance.check(self._terminal.account_id, security, context.trading_date)
        now = self._clock.now()
        if (
            now.astimezone(BEIJING).date() != context.trading_date
            or not self._market.is_trading_date(context.trading_date)
            or market.security != security
            or market.trading_date != context.trading_date
            or not market.valid
            or market.ask_price is None
            or not market.ask_price.is_finite()
            or market.ask_price <= 0
            or not market.evidence
            or any(
                not item.valid
                or item.trading_date != context.trading_date
                or item.source_time.utcoffset() is None
                or item.fetched_at.utcoffset() is None
                or not 0 <= (now - item.source_time).total_seconds() <= 5
                or not 0 <= (now - item.fetched_at).total_seconds() <= 5
                or not 0 <= self._clock.monotonic() - item.fetched_monotonic <= 5
                for item in market.evidence
            )
            or account.account_id != self._terminal.account_id
            or account.trading_date != context.trading_date
            or not account.complete
            or account.available_cash is None
            or not account.available_cash.is_finite()
            or account.available_cash < 0
            or account.started_at.utcoffset() is None
            or account.completed_at.utcoffset() is None
            or not 0 <= (account.completed_at - account.started_at).total_seconds() <= 5
            or not 0 <= (now - account.started_at).total_seconds() <= 5
            or rules.security != security
            or rules.trading_date != context.trading_date
            or not rules.allowed
            or not rules.minimum_price.is_finite()
            or not rules.maximum_price.is_finite()
            or not rules.minimum_price <= market.ask_price <= rules.maximum_price
            or acceptance.account_id != self._terminal.account_id
            or acceptance.security != security
            or acceptance.trading_date != context.trading_date
            or not acceptance.allowed
        ):
            return self._save(
                replace(task, status=TaskStatus.BLOCKED, message="日期、行情、账户、规则或验收依据不足。")
            )
        with self._storage.transaction() as transaction:
            current = transaction.get_configuration(context.pool_id)
        if current != task.snapshot or not current.trading_enabled:
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="配置或授权已失效，请使用新请求。"))
        plan = self._buying.plan(context, task.snapshot, screened, market, rules, account)
        if plan is None:
            task = replace(task, context=context, batch=batch, screening=screened, status=TaskStatus.COMPLETED)
            with self._storage.transaction() as transaction:
                transaction.put_task(task)
                commit(transaction)
            return task
        if (
            plan.context != context
            or plan.security != security
            or type(plan.quantity) is not int
            or plan.quantity <= 0
            or not plan.limit_price.is_finite()
            or not rules.minimum_price <= plan.limit_price <= rules.maximum_price
        ):
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="计划身份、数量或价格不满足同轮合同。"))
        order_id = f"{context.operation_id}:buy:1"
        task = replace(
            task,
            context=context,
            batch=batch,
            screening=screened,
            plan=plan,
            order_id=order_id,
            status=TaskStatus.PREPARED,
        )
        with self._storage.transaction() as transaction:
            ledger = self._portfolio.reserve(transaction.get_ledger(), task.snapshot, plan, order_id)
            transaction.put_ledger(ledger)
            transaction.put_task(task)
            commit(transaction)
        task = replace(task, status=TaskStatus.POSSIBLY_SENT)
        with self._storage.transaction() as transaction:
            current = transaction.get_configuration(context.pool_id)
            if current != task.snapshot or not current.trading_enabled:
                task = replace(task, status=TaskStatus.BLOCKED, message="配置或授权已失效，请重新计算。")
            transaction.put_task(task)
            commit(transaction)
        if task.status == TaskStatus.BLOCKED:
            return task
        try:
            evidence = self._terminal.submit(
                SubmitRequest(
                    order_id,
                    self._terminal.account_id,
                    security,
                    Side.BUY,
                    context.trading_date,
                    plan.quantity,
                    plan.limit_price,
                )
            )
        # 终端已可能跨过发送点，任何未分类异常均不能证明安全未发送。
        except Exception:  # noqa: BLE001
            evidence = SendEvidence(SendStatus.UNKNOWN, None, "终端调用未确认结果，保留预占待核对。")
        status = (
            TaskStatus.AWAITING_FILLS
            if evidence.status in (SendStatus.ACCEPTED, SendStatus.ECHO)
            and evidence.reference is not None
            and evidence.reference.account_id == self._terminal.account_id
            and evidence.reference.order_date == context.trading_date
            and bool(evidence.reference.contract_number)
            else TaskStatus.REVIEW_REQUIRED
        )
        task = replace(task, status=status, send_evidence=evidence)
        with self._storage.transaction() as transaction:
            transaction.put_task(task)
            commit(transaction)
        return task

    def _save(self, task: TaskProgress) -> TaskProgress:
        with self._storage.transaction() as transaction:
            transaction.put_task(task)
            commit(transaction)
        return task

    def reconcile(self, task: TaskProgress) -> TaskProgress:
        """
        从原委托日查询逐笔成交，与预占、账本和进度一起提交。
        """
        if task.plan is None or task.order_id is None:
            return task
        result = self._terminal.query(task.context.trading_date)
        with self._storage.transaction() as transaction:
            task, ledger = reconcile_ledger(task, result, transaction.get_ledger(), self._portfolio)
            transaction.put_ledger(ledger)
            transaction.put_task(task)
            commit(transaction)
        return task
