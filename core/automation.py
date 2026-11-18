"""
双侧自动授权的预览、幂等变更与可靠设置，不持有业务执行队列。
"""

from collections.abc import Callable
from dataclasses import replace
from hashlib import sha256

from contracts.common import Clock
from contracts.configuration import ConfigurationSnapshot
from contracts.errors import ContractViolation, RequestConflict, StorageUnavailable
from contracts.management import (
    AutomationChange,
    AutomationPreview,
    AutomationSettings,
    CommandResult,
    TimeRecoveryRequest,
)
from contracts.recovery import AutomaticAuthorization
from contracts.scheduler import SchedulerAudit
from contracts.storage import CommitOutcome, Storage


def authorization_after_save(
    authorization: AutomaticAuthorization, previous: ConfigurationSnapshot, current: ConfigurationSnapshot
) -> AutomaticAuthorization:
    """
    仅撤销实际规则、共享买入参数或卖出参数已变化的范围；配置本身从不授予权限。
    """

    def buying_basis(snapshot: ConfigurationSnapshot, combination_id: str | None) -> tuple | None:
        target = snapshot.for_combination(combination_id) if combination_id is not None else snapshot
        if target is None or (config := target.configuration) is None or config.combinations is not None:
            return None
        return (
            target.source_id,
            target.selection,
            tuple(item for item in target.factors if item.enabled),
            config.sort,
            config.buying,
            config.polling_enabled,
        )

    buy, sell = authorization.buy, authorization.sell
    buy_scopes = tuple(
        item
        for item in buy.scopes
        if item[0] != current.pool_id or buying_basis(previous, item[1]) == buying_basis(current, item[1])
    )
    if buy_scopes != buy.scopes:
        buy = replace(buy, scopes=buy_scopes, enabled=bool(buy_scopes), generation=buy.generation + 1)
    if (previous.configuration and previous.configuration.selling) != (
        current.configuration and current.configuration.selling
    ):
        sell_scopes = tuple(item for item in sell.scopes if item[0] != current.pool_id)
        if sell_scopes != sell.scopes:
            sell = replace(sell, scopes=sell_scopes, enabled=bool(sell_scopes), generation=sell.generation + 1)
    return AutomaticAuthorization(buy, sell)


class AutomationService:
    """
    读取同一存储与当前验收视图；开启绑定完整配置、持仓、暂停和该侧代次。
    """

    def __init__(self, storage: Storage, clock: Clock, readiness: Callable[[], bool]) -> None:
        self._storage, self._clock, self._readiness = storage, clock, readiness
        self.time_recovery: Callable[[TimeRecoveryRequest], CommandResult] | None = None

    def settings(self) -> AutomationSettings:
        """
        返回可靠设置，独立原单跟踪不随自动开关关闭。
        """
        with self._storage.transaction() as transaction:
            return transaction.get_scheduler().settings

    def preview(self, side: str, pool_id: str | None = None, combination_id: str | None = None) -> AutomationPreview:
        """
        不执行外部请求；生产必须有当前真实装配的独立验收。
        """
        if side not in ("buy", "sell") or combination_id is not None and (side != "buy" or not pool_id):
            raise ContractViolation("自动授权 side 必须为 buy 或 sell。")
        with self._storage.transaction() as transaction:
            recovery = transaction.get_recovery()
            scheduler = transaction.get_scheduler()
            ledger = transaction.get_ledger()
            authorization = getattr(recovery.authorization, side)
            snapshots = tuple(sorted(transaction.configurations(), key=lambda item: item.pool_id))
            pools = []
            for item in snapshots:
                if pool_id is not None and item.pool_id != pool_id:
                    continue
                target = item.for_combination(combination_id) if combination_id is not None else item
                if (
                    target is not None
                    and (config := target.configuration)
                    and (side == "sell" or (config.combinations is None and config.polling_enabled))
                ):
                    pools.append(target)
            blockers = []
            if not self._readiness():
                blockers.append("终端或来源当前能力与独立现场验收未通过，不能开启自动交易。")
            if not pools:
                blockers.append("没有适用股池，请先保存配置。")
            if side == "buy" and any(not item.configuration or not item.configuration.buying for item in pools):
                blockers.append("适用股池的买入预算与费用配置未完成。")
            if (
                scheduler.pauses
                or ledger.pauses
                or recovery.unresolved_stocks
                or any(item.status != "passed" for item in recovery.sources)
            ):
                blockers.append("存在时间、账户或恢复暂停，请先完成对应范围核对。")
            token = sha256(
                repr(
                    (
                        side,
                        pool_id,
                        combination_id,
                        pools,
                        authorization,
                        scheduler.settings,
                        scheduler.pauses,
                        ledger.holdings,
                        ledger.pauses,
                        recovery.sources,
                        recovery.unresolved_stocks,
                        tuple(blockers),
                    )
                ).encode("utf-8")
            ).hexdigest()
            enabled = (
                authorization.generation_for(pool_id, combination_id) is not None
                if pool_id is not None
                else any(authorization.generation_for(item.pool_id) is not None for item in pools)
            )
            return AutomationPreview(side, enabled, token, tuple(blockers), tuple(pools), pool_id, combination_id)

    def change(self, request: AutomationChange) -> CommandResult:
        """
        相同请求回原结果，关闭不撤单；关闭再开启分别推进代次。
        """
        if (
            request.side not in ("buy", "sell")
            or not request.request_id
            or request.combination_id is not None
            and (request.side != "buy" or not request.pool_id)
        ):
            raise ContractViolation("自动授权请求身份或方向无效。")
        with self._storage.transaction() as transaction:
            scheduler = transaction.get_scheduler()
            previous = next((item for item in scheduler.audits if item.request.request_id == request.request_id), None)
            if previous:
                if previous.request != request:
                    raise RequestConflict("该请求标识已有不同授权或时间核对依据。")
                return previous.result
            preview = self.preview(request.side, request.pool_id, request.combination_id)
            if request.enabled:
                if request.preview_token != preview.preview_token or sorted(request.confirmed_pool_ids) != sorted(
                    item.pool_id for item in preview.pools
                ):
                    raise RequestConflict("启用预览或作用范围已变化，请重新预览确认。")
                if preview.blockers:
                    raise RequestConflict("；".join(preview.blockers))
            recovery = transaction.get_recovery()
            side = getattr(recovery.authorization, request.side)
            keys = {(item.pool_id, item.combination_id) for item in preview.pools}
            if request.pool_id is not None:
                keys = {(request.pool_id, request.combination_id)}
            elif not request.enabled:
                keys = {(pool_id, combination_id) for pool_id, combination_id, _ in side.scopes}
            scopes = tuple(item for item in side.scopes if item[:2] not in keys)
            generation = side.generation + int(
                request.enabled or scopes != side.scopes or side.enabled and not side.scopes
            )
            if request.enabled:
                scopes += tuple((item.pool_id, item.combination_id, generation) for item in preview.pools)
            changed = replace(
                side,
                enabled=bool(scopes),
                generation=generation,
                scopes=scopes,
            )
            transaction.put_recovery(
                replace(recovery, authorization=replace(recovery.authorization, **{request.side: changed}))
            )
            result = CommandResult(
                "passed",
                "自动授权已开启，仅使用本次代次。"
                if request.enabled
                else "自动授权已关闭，旧排队代次失效；已有委托继续独立跟踪。",
            )
            transaction.put_scheduler(
                replace(scheduler, audits=(*scheduler.audits, SchedulerAudit(request, result, self._clock.now())))
            )
            if transaction.commit() != CommitOutcome.COMMITTED:
                raise StorageUnavailable("自动授权提交失败或无法确认，请查询原记录。")
            return result

    def save_settings(self, settings: AutomationSettings) -> AutomationSettings:
        """
        卖出频率为一至八万六千四百秒闭区间，不改变双侧授权。
        """
        if (
            type(settings.sell_interval_seconds) is not int
            or not 1 <= settings.sell_interval_seconds <= 86400
            or type(settings.order_tracking) is not bool
        ):
            raise ContractViolation("自动卖出间隔须为 [1,86400] 秒整数，跟踪开关须为布尔值。")
        with self._storage.transaction() as transaction:
            transaction.put_scheduler(replace(transaction.get_scheduler(), settings=settings))
            if transaction.commit() != CommitOutcome.COMMITTED:
                raise StorageUnavailable("自动化设置提交失败或无法确认。")
        return settings

    def recover_time(self, request: TimeRecoveryRequest) -> CommandResult:
        """
        委托同一核心时间恢复能力，不开放普通 resume 旁路。
        """
        if self.time_recovery is None:
            raise ContractViolation("时间恢复能力未装配。")
        return self.time_recovery(request)
